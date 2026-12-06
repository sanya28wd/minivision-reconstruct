"""Fresh original YOLOv8n/ByteTrack baseline on explicitly permitted complete image sequences."""

from __future__ import annotations

import hashlib
import json
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np
import torch
from numpy.typing import NDArray
from PIL import Image
from scipy.optimize import linear_sum_assignment
from shapely.geometry import box as polygon_box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from minivision_reconstruct.domain.models import RawDetection, TrackRecord
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.evidence.phase_one import PhaseOnePlan, validate_ua_split
from minivision_reconstruct.evidence.phase_zero import Record, write_json
from minivision_reconstruct.perception.benchmark import TruthBox, frame_matches
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.fragments import record_box
from minivision_reconstruct.perception.tracking_configuration import (
    load_tracker_configuration,
)
from minivision_reconstruct.perception.ua_detrac_evaluation import BoundingBox, _iou


@dataclass(frozen=True)
class FrameEvidence:
    targets: tuple[TruthBox, ...]
    predictions: tuple[TrackRecord, ...]


class Counts(Record):
    frames_scored: int
    reference_boxes: int
    predicted_boxes: int
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float | None
    recall: float | None
    f1: float | None


class IdentityCounts(Record):
    id_true_positives: int
    id_false_positives: int
    id_false_negatives: int
    idf1: float | None
    identity_switches_last_matched: int


def source_truth(
    path: Path, expected_name: str, image_count: int
) -> tuple[dict[int, tuple[TruthBox, ...]], BaseGeometry]:
    root: ET.Element = ET.parse(path).getroot()
    if root.attrib["name"] != expected_name:
        raise ValueError("Reference sequence/source mismatch.")
    rectangles: list[BaseGeometry] = []
    for row in root.findall("./ignored_region/box"):
        x, y, w, h = (float(row.attrib[k]) for k in ("left", "top", "width", "height"))
        rectangles.append(polygon_box(x, y, x + w, y + h))
    truth: dict[int, tuple[TruthBox, ...]] = {}
    for frame in root.findall("./frame"):
        number: int = int(frame.attrib["num"]) - 1
        if number < 0 or number >= image_count or number in truth:
            raise ValueError("Invalid/duplicate annotation source frame.")
        targets: list[TruthBox] = []
        for target in frame.findall("./target_list/target"):
            target_box: ET.Element | None = target.find("box")
            if target_box is None:
                raise ValueError("Official target is missing its box.")
            x, y, w, h = (
                float(target_box.attrib[k]) for k in ("left", "top", "width", "height")
            )
            targets.append(
                TruthBox(
                    source_frame=number,
                    identity=target.attrib["id"],
                    class_name="car",
                    bbox=(x, y, x + w, y + h),
                )
            )
        if len({row.identity for row in targets}) != len(targets):
            raise ValueError("Duplicate identity in reference frame.")
        truth[number] = tuple(targets)
    return truth, unary_union(rectangles)


def evaluate_boxes(frames: tuple[FrameEvidence, ...], threshold: float) -> Counts:
    true_positives: int = sum(
        len(frame_matches(row.targets, row.predictions, threshold)) for row in frames
    )
    references: int = sum(len(row.targets) for row in frames)
    predictions: int = sum(len(row.predictions) for row in frames)
    return Counts(
        frames_scored=len(frames),
        reference_boxes=references,
        predicted_boxes=predictions,
        true_positives=true_positives,
        false_positives=predictions - true_positives,
        false_negatives=references - true_positives,
        precision=true_positives / predictions if predictions else None,
        recall=true_positives / references if references else None,
        f1=2 * true_positives / (predictions + references)
        if predictions + references
        else None,
    )


def evaluate_identities(
    frames: tuple[FrameEvidence, ...], threshold: float
) -> IdentityCounts:
    """Global ID assignment over qualifying same-frame overlaps; sequence namespaces are evaluated separately."""
    reference_ids: list[str] = sorted(
        {target.identity for row in frames for target in row.targets}
    )
    prediction_ids: list[int] = sorted(
        {prediction.track_id for row in frames for prediction in row.predictions}
    )
    reference_index: dict[str, int] = {
        identity: index for index, identity in enumerate(reference_ids)
    }
    prediction_index: dict[int, int] = {
        identity: index for index, identity in enumerate(prediction_ids)
    }
    potential: NDArray[np.int64] = np.zeros(
        (len(reference_ids), len(prediction_ids)), dtype=np.int64
    )
    previous: dict[str, int] = {}
    switches: int = 0
    for row in frames:
        for target in row.targets:
            for prediction in row.predictions:
                if (
                    _iou(
                        BoundingBox(*target.bbox), BoundingBox(*record_box(prediction))
                    )
                    >= threshold
                ):
                    potential[
                        reference_index[target.identity],
                        prediction_index[prediction.track_id],
                    ] += 1
        for a, b, _overlap in frame_matches(row.targets, row.predictions, threshold):
            reference: str = row.targets[a].identity
            identity: int = row.predictions[b].track_id
            if reference in previous and previous[reference] != identity:
                switches += 1
            previous[reference] = identity
    idtp: int = 0
    if potential.size:
        a, b = linear_sum_assignment(-potential)
        idtp = int(potential[a, b].sum())
    references: int = sum(len(row.targets) for row in frames)
    predictions: int = sum(len(row.predictions) for row in frames)
    return IdentityCounts(
        id_true_positives=idtp,
        id_false_positives=predictions - idtp,
        id_false_negatives=references - idtp,
        idf1=2 * idtp / (references + predictions)
        if references + predictions
        else None,
        identity_switches_last_matched=switches,
    )


def scored_predictions(
    records: tuple[TrackRecord, ...],
    targets: tuple[TruthBox, ...],
    ignored: BaseGeometry,
    threshold: float,
) -> tuple[TrackRecord, ...]:
    kept: list[TrackRecord] = []
    for record in records:
        if record.state not in {"observed", "recovered"} or record.class_name not in {
            "car",
            "bus",
            "truck",
        }:
            continue
        bounds = record_box(record)
        area: float = (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])
        if area <= 0:
            raise ValueError("Prediction has non-positive area.")
        overlaps: bool = any(
            _iou(BoundingBox(*bounds), BoundingBox(*target.bbox)) >= threshold
            for target in targets
        )
        if (
            not overlaps
            and polygon_box(*bounds).intersection(ignored).area / area >= 0.5
        ):
            continue
        kept.append(replace(record, class_name="car", class_id=2))
    return tuple(kept)


def detection_records(
    detections: tuple[RawDetection, ...], name: str, frame: int, confidence: float
) -> tuple[TrackRecord, ...]:
    return tuple(
        TrackRecord(
            name,
            "raw-detector",
            frame,
            frame / 25.0,
            index + 1,
            2,
            "car",
            row.confidence,
            row.x1,
            row.y1,
            row.x2,
            row.y2,
            "observed",
            1,
            0,
            "1.0",
        )
        for index, row in enumerate(detections)
        if row.label in {"car", "bus", "truck"} and row.confidence >= confidence
    )


def run_phase_one_baseline(
    repo: Path, plan_path: Path, output: Path, detector_config: Path | None = None, tracker_config: Path | None = None
) -> Path:
    if output.exists():
        raise FileExistsError(output)
    plan: PhaseOnePlan = PhaseOnePlan.model_validate_json(plan_path.read_bytes())
    validate_ua_split(repo, plan)
    if set(plan.validation_sequences) & set(plan.reserved_sequences):
        raise ValueError("Validation overlaps reserved sequences.")
    torch.set_num_threads(plan.baseline_threads)
    cv2.setNumThreads(1)
    config_path: Path = detector_config or repo / "configs/yolov8n_tracking.json"
    tracker_path: Path = tracker_config or repo / "configs/bytetrack_week3_frozen.json"
    configuration = load_detector_configuration(config_path)
    if (
        configuration.weights_path != (repo / plan.baseline_weights).resolve()
        or configuration.device != plan.baseline_device
        or configuration.confidence_threshold != plan.baseline_confidence
        or configuration.inference_image_size != plan.baseline_image_size
    ):
        raise ValueError(
            "Phase 1 baseline specification differs from the selected original detector configuration."
        )
    detector: YoloDetector = YoloDetector(configuration)
    output.mkdir(parents=True, exist_ok=False)
    results: list[dict[str, object]] = []
    detector_frames: list[FrameEvidence] = []
    tracker_frames: list[FrameEvidence] = []
    all_hashes: dict[str, str] = {
        str(path): sha256_file(path)
        for path in (
            plan_path,
            config_path,
            tracker_path,
            repo / plan.ua_manifest,
            repo / "pyproject.toml",
            repo / "uv.lock",
            repo / "scripts/phase_one_baseline.py",
            *sorted((repo / "src/minivision_reconstruct").rglob("*.py")),
            configuration.weights_path,
        )
    }
    for name in (*plan.validation_sequences, *plan.development_sequences):
        if name in plan.reserved_sequences:
            raise ValueError(f"Sealed sequence content access refused: {name}")
        directory: Path = repo / plan.ua_images / name
        images: tuple[Path, ...] = tuple(sorted(directory.glob("*.jpg")))
        if not images or tuple(
            int(path.stem.removeprefix("img")) - 1 for path in images
        ) != tuple(range(len(images))):
            raise ValueError(
                f"{name}: incomplete/non-contiguous source-image sequence."
            )
        annotation: Path = repo / plan.ua_annotations / (name + ".xml")
        hashes: dict[str, str] = {
            str(path): sha256_file(path) for path in (*images, annotation)
        }
        all_hashes.update(hashes)
        truth, ignored = source_truth(annotation, name, len(images))
        tracker: ByteTrackConnector = ByteTrackConnector(
            load_tracker_configuration(tracker_path)
        )
        raw_frames: list[FrameEvidence] = []
        associated_frames: list[FrameEvidence] = []
        prediction_seconds: float = 0.0
        tracking_seconds: float = 0.0
        started: float = time.perf_counter()
        with (output / (name + ".predictions.jsonl")).open("x") as stream:
            for number, path in enumerate(images):
                with Image.open(path) as source:
                    image: NDArray[np.uint8] = np.asarray(
                        cv2.cvtColor(
                            np.asarray(source.convert("RGB")), cv2.COLOR_RGB2BGR
                        ),
                        dtype=np.uint8,
                    )
                detections, seconds = detector.detect(image, "phase1-" + name, number)
                prediction_seconds += seconds
                tracking_started: float = time.perf_counter()
                records: tuple[TrackRecord, ...] = tracker.update(
                    detections,
                    "phase1-" + name,
                    "baseline-yolov8n-bytetrack",
                    number,
                    number / 25.0,
                    image,
                )
                tracking_seconds += time.perf_counter() - tracking_started
                if number in truth:
                    targets: tuple[TruthBox, ...] = truth[number]
                    raw_frames.append(
                        FrameEvidence(
                            targets,
                            scored_predictions(
                                detection_records(
                                    detections, name, number, plan.scoring_confidence
                                ),
                                targets,
                                ignored,
                                plan.matching_iou,
                            ),
                        )
                    )
                    associated_frames.append(
                        FrameEvidence(
                            targets,
                            scored_predictions(
                                records, targets, ignored, plan.matching_iou
                            ),
                        )
                    )
                stream.write(
                    json.dumps(
                        {
                            "sequence": name,
                            "source_frame": number,
                            "source_time": number / 25.0,
                            "timestamp_basis": "dataset_image_frame_rate_25fps",
                            "detections": [row.__dict__ for row in detections],
                            "tracks": [row.__dict__ for row in records],
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )
                if number % 250 == 0:
                    stream.flush()
                    print(
                        json.dumps(
                            {
                                "sequence": name,
                                "frame": number,
                                "total_frames": len(images),
                            }
                        ),
                        flush=True,
                    )
        detector_frames.extend(raw_frames)
        tracker_frames.extend(associated_frames)
        result: dict[str, object] = {
            "sequence": name,
            "frames_inferred": len(images),
            "frames_without_reference": len(images) - len(truth),
            "annotation_sha256": sha256_file(annotation),
            "source_fingerprint": hashlib.sha256(
                json.dumps(hashes, sort_keys=True).encode()
            ).hexdigest(),
            "raw_detection": evaluate_boxes(
                tuple(raw_frames), plan.matching_iou
            ).model_dump(mode="json"),
            "associated_boxes": evaluate_boxes(
                tuple(associated_frames), plan.matching_iou
            ).model_dump(mode="json"),
            "identity": evaluate_identities(
                tuple(associated_frames), plan.matching_iou
            ).model_dump(mode="json"),
            "predict_seconds": prediction_seconds,
            "tracking_seconds": tracking_seconds,
            "wall_seconds": time.perf_counter() - started,
        }
        results.append(result)
        for source_path, digest in hashes.items():
            if sha256_file(Path(source_path)) != digest:
                raise ValueError(
                    f"Baseline source changed during inference: {source_path}"
                )
    ids: tuple[IdentityCounts, ...] = tuple(
        IdentityCounts.model_validate(row["identity"]) for row in results
    )
    idtp: int = sum(row.id_true_positives for row in ids)
    idfp: int = sum(row.id_false_positives for row in ids)
    idfn: int = sum(row.id_false_negatives for row in ids)
    aggregate_identity: IdentityCounts = IdentityCounts(
        id_true_positives=idtp,
        id_false_positives=idfp,
        id_false_negatives=idfn,
        idf1=2 * idtp / (2 * idtp + idfp + idfn) if 2 * idtp + idfp + idfn else None,
        identity_switches_last_matched=sum(
            row.identity_switches_last_matched for row in ids
        ),
    )
    write_json(
        output / "results.json",
        {
            "format": "minivision.phase-one-baseline/1",
            "plan_sha256": sha256_file(plan_path),
            "detector": detector.provenance.__dict__,
            "sequences": results,
            "aggregate": {
                "raw_detection": evaluate_boxes(
                    tuple(detector_frames), plan.matching_iou
                ).model_dump(mode="json"),
                "associated_boxes": evaluate_boxes(
                    tuple(tracker_frames), plan.matching_iou
                ).model_dump(mode="json"),
                "identity": aggregate_identity.model_dump(mode="json"),
            },
            "scope": [
                "Complete explicitly permitted tuning sequences, not held-out evaluation.",
                "Official vehicle box/identity labels do not provide collision/no-contact truth.",
                "Raw detection uses confidence 0.25; tracking consumes confidence 0.10 with frozen ByteTrack thresholds.",
                "Cars/vans/buses/other vehicle references are scored as aggregate vehicle; non-vehicle capability is unassessed.",
                "Custom declared ignore-region policy; not an official leaderboard submission.",
                "No interpolated/lost observations are scored.",
                "No actor-contact identity, real false-alarm/hour, metric geometry or legal-fault claim.",
            ],
        },
    )
    for source_path, digest in all_hashes.items():
        if sha256_file(Path(source_path)) != digest:
            raise ValueError(f"Baseline input changed: {source_path}")
    write_json(output / "input-hashes.json", all_hashes)
    return output
