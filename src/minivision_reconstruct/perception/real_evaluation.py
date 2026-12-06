"""Reproducible, development-only impact-window comparisons; sealed footage is never opened.

The released impact region is not a per-vehicle box annotation. Diagnostics using
that region are explicitly distinct from detection recall and track continuity,
which are reported only after source-bound impact labels are human verified.
"""

from collections import defaultdict
from dataclasses import asdict, replace
from datetime import UTC, datetime
import csv
import json
from pathlib import Path
import shutil
import sys
from time import perf_counter
from typing import Literal, cast

import cv2
from pydantic import Field

from minivision_reconstruct.domain.models import FrameRate, RawDetection, TrackRecord
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.image_space import ImageIncidentConfig, propose_image_incidents
from minivision_reconstruct.incident.impact_labels import ImpactLabel, _iou, label_path, track_continuity
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.fragments import (
    FragmentConfig,
    apply_fragment_links,
    endpoint_appearance,
    propose_fragment_links,
    record_box,
)
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration
from minivision_reconstruct.reconstruction.models import Artifact, Observation, require_child
from minivision_reconstruct.reconstruction.storage import read_record, verify_hash
from minivision_reconstruct.video.reader import iter_frames


class DevelopmentClip(Artifact):
    clip_id: str
    relative_path: str
    collision_type: str
    impact_frame: int = Field(ge=0)
    impact_box: tuple[float, float, float, float]


class DevelopmentPlan(Artifact):
    selection: Path
    data_root: Path
    registry: Path
    baseline_detector: Path
    candidate_detector: Path
    tracker: Path
    fragments: Path
    incident: Path
    labels: Path
    output: Path
    before_seconds: float = Field(gt=0)
    after_seconds: float = Field(gt=0)


class WindowRun(Artifact):
    format: Literal["minivision.development-window/1"]
    clip_id: str
    variant: str
    source_video_sha256: str
    source_fps: float
    source_dimensions: tuple[int, int]
    first_frame: int
    last_frame: int
    detector_config_sha256: str
    tracker_config_sha256: str
    weights_sha256: str
    tracking_seconds: float
    frame_count: int
    visible_observations: int
    unique_track_ids: int
    impact_region_detection_count: int
    impact_region_track_ids: tuple[int, ...]
    diagnostic_ids_present_before_and_after_impact: tuple[int, ...]
    verified_label_sha256: str | None
    verified_track_continuity: dict[str, dict[str, object]] | None
    event_count: int
    collision_candidates_near_labelled_impact: int
    near_miss_candidates_near_labelled_impact: int
    nearest_candidate_time_error_seconds: float | None
    unmatched_proposals: int
    false_alarms_per_clip: None
    limitations: tuple[str, ...]


def development_clips(selection: Path) -> tuple[DevelopmentClip, ...]:
    """Filter selection metadata before resolving any footage path; refuse an empty development selection."""
    with selection.open(newline="", encoding="utf-8") as stream:
        rows = [row for row in csv.DictReader(stream) if row["split"] == "real_dev"]
    if not rows or len({row["local_video_id"] for row in rows}) != len(rows):
        raise ValueError("A development evaluation requires unique real_dev clips.")
    return tuple(
        DevelopmentClip(
            clip_id=row["local_video_id"],
            relative_path=row["rgb_path"],
            collision_type=row["type"],
            impact_frame=int(row["accident_frame"]),
            impact_box=(float(row["x1"]), float(row["y1"]), float(row["x2"]), float(row["y2"])),
        )
        for row in rows
    )


def track_observations(records: tuple[TrackRecord, ...]) -> tuple[Observation, ...]:
    return tuple(
        Observation(
            source_frame=record.frame_number,
            source_time=record.timestamp_seconds,
            track_id=record.track_id,
            class_name=cast(Literal["person", "bicycle", "car", "motorcycle", "bus", "truck"], record.class_name),
            position=None,
            bbox=None if record.bbox_x1 is None else record_box(record),
            state=record.state,
            provenance="automatic",
            detection_confidence=record.confidence,
        )
        for record in records
    )


def _run_window(
    video: Path, clip: DevelopmentClip, detector: YoloDetector, plan: DevelopmentPlan, variant: str, rate: FrameRate
) -> tuple[tuple[TrackRecord, ...], tuple[RawDetection, ...], float, int, int, int]:
    tracker = ByteTrackConnector(load_tracker_configuration(plan.tracker))
    first = max(0, clip.impact_frame - round(plan.before_seconds * rate.decimal))
    last = clip.impact_frame + round(plan.after_seconds * rate.decimal)
    records: list[TrackRecord] = []
    impact_detections: tuple[RawDetection, ...] = ()
    started = perf_counter()
    count = 0
    final_frame = first - 1
    for frame in iter_frames(video, rate):
        if frame.number < first:
            continue
        if frame.number > last:
            break
        detections, _ = detector.detect(frame.image, clip.clip_id, frame.number)
        if frame.number == clip.impact_frame:
            impact_detections = detections
        associated = tracker.update(detections, "dev-" + clip.clip_id, variant, count, frame.timestamp_seconds, frame.image)
        records.extend(replace(record, frame_number=frame.number) for record in associated)
        count += 1
        final_frame = frame.number
    if count == 0 or final_frame < clip.impact_frame:
        raise ValueError(
            f"Development video {clip.clip_id} ended before its labelled impact frame {clip.impact_frame}."
        )
    return tuple(records), impact_detections, perf_counter() - started, first, final_frame, count


def _score_window(
    clip: DevelopmentClip,
    variant: str,
    records: tuple[TrackRecord, ...],
    detections: tuple[RawDetection, ...],
    dimensions: tuple[int, int],
    fps: float,
    source_hash: str,
    elapsed: float,
    window: tuple[int, int, int],
    config_path: Path,
    detector: YoloDetector,
    plan: DevelopmentPlan,
    output: Path,
) -> WindowRun:
    impact_box = (
        clip.impact_box[0] * dimensions[0],
        clip.impact_box[1] * dimensions[1],
        clip.impact_box[2] * dimensions[0],
        clip.impact_box[3] * dimensions[1],
    )
    visible = tuple(record for record in records if record.state in {"observed", "recovered"})
    at_impact = tuple(
        record
        for record in visible
        if record.frame_number == clip.impact_frame and _iou(record_box(record), impact_box) > 0
    )
    tracks: dict[int, dict[int, tuple[float, float, float, float]]] = defaultdict(dict)
    for record in visible:
        tracks[record.track_id][record.frame_number] = record_box(record)
    through = tuple(
        sorted(
            record.track_id
            for record in at_impact
            if clip.impact_frame - 1 in tracks[record.track_id] and clip.impact_frame + 1 in tracks[record.track_id]
        )
    )
    annotation = label_path(plan.labels, clip.clip_id)
    continuity: dict[str, dict[str, object]] | None = None
    annotation_hash: str | None = None
    if annotation.exists():
        label = ImpactLabel.model_validate_json(annotation.read_bytes())
        if label.status == "verified":
            if (
                label.source_video_sha256 != source_hash
                or label.split != "real_dev"
                or label.clip_id != clip.clip_id
                or label.impact_frame != clip.impact_frame
            ):
                raise ValueError(f"Verified impact labels do not match development footage: {annotation}")
            continuity = track_continuity(label, dict(tracks), 0.3)
            annotation_hash = sha256_file(annotation)
    image_config = read_record(plan.incident, ImageIncidentConfig)
    events = propose_image_incidents(track_observations(records), "dev-" + clip.clip_id, dimensions, image_config)
    impact_time = clip.impact_frame / fps
    matched = tuple(
        event
        for event in events
        if abs(event.peak_time - impact_time) <= 0.5
        and clip.impact_box[0] <= event.location[0] <= clip.impact_box[2]
        and clip.impact_box[1] <= event.location[1] <= clip.impact_box[3]
    )
    output.mkdir(parents=True, exist_ok=False)
    (output / "tracks.jsonl").write_text(
        "".join(json.dumps(asdict(record), sort_keys=True) + "\n" for record in records)
    )
    (output / "events.jsonl").write_text("".join(event.model_dump_json() + "\n" for event in events))
    result = WindowRun(
        format="minivision.development-window/1",
        clip_id=clip.clip_id,
        variant=variant,
        source_video_sha256=source_hash,
        source_fps=fps,
        source_dimensions=dimensions,
        first_frame=window[0],
        last_frame=window[1],
        detector_config_sha256=sha256_file(config_path),
        tracker_config_sha256=sha256_file(plan.tracker),
        weights_sha256=detector.provenance.weight_sha256,
        tracking_seconds=elapsed,
        frame_count=window[2],
        visible_observations=len(visible),
        unique_track_ids=len(tracks),
        impact_region_detection_count=sum(
            detection.label in {"person", "bicycle", "car", "motorcycle", "bus", "truck"}
            and _iou((detection.x1, detection.y1, detection.x2, detection.y2), impact_box) > 0
            for detection in detections
        ),
        impact_region_track_ids=tuple(sorted(record.track_id for record in at_impact)),
        diagnostic_ids_present_before_and_after_impact=through,
        verified_label_sha256=annotation_hash,
        verified_track_continuity=continuity,
        event_count=len(events),
        collision_candidates_near_labelled_impact=sum(event.event_type == "collision_candidate" for event in matched),
        near_miss_candidates_near_labelled_impact=sum(event.event_type == "near_miss_candidate" for event in matched),
        nearest_candidate_time_error_seconds=min(
            (abs(event.peak_time - impact_time) for event in matched), default=None
        ),
        unmatched_proposals=len(events) - len(matched),
        false_alarms_per_clip=None,
        limitations=(
            "Development-only impact windows; these are not full-clip or held-out results.",
            "Impact-region detection counts are diagnostics, not vehicle detection precision/recall.",
            "Identity continuity remains unmeasured until source-bound impact labels are human verified.",
            "The benchmark labels one primary event, not every event or negative interval; unmatched proposals are not established false alarms.",
            "Image-space collision subtype and single-vehicle impacts are unassessed; missing candidates are not No Incident.",
        ),
    )
    (output / "metrics.json").write_text(result.model_dump_json(indent=2) + "\n")
    return result


def run_development_comparison(plan: DevelopmentPlan) -> Path:
    """Compare unchanged 640px baseline, 1280px detector and conservative appearance linking on all real_dev clips."""
    clips = development_clips(plan.selection)
    if plan.output.exists():
        raise ValueError(f"Evaluation output '{plan.output}' already exists; select a new immutable output directory.")
    plan.output.mkdir(parents=True)
    files = (
        plan.selection,
        plan.registry,
        plan.baseline_detector,
        plan.candidate_detector,
        plan.tracker,
        plan.fragments,
        plan.incident,
    )
    hashes = {str(path): sha256_file(path) for path in files}
    repository = Path(__file__).resolve().parents[3]
    code_paths = tuple(
        repository / path
        for path in (
            "src/minivision_reconstruct/perception/real_evaluation.py",
            "src/minivision_reconstruct/perception/fragments.py",
            "src/minivision_reconstruct/perception/detector.py",
            "src/minivision_reconstruct/perception/bytetrack.py",
            "src/minivision_reconstruct/perception/track_states.py",
            "src/minivision_reconstruct/perception/configuration.py",
            "src/minivision_reconstruct/perception/tracking_configuration.py",
            "src/minivision_reconstruct/incident/image_space.py",
            "src/minivision_reconstruct/incident/impact_labels.py",
            "src/minivision_reconstruct/video/reader.py",
        )
    )
    code_hashes = {str(path.relative_to(repository)): sha256_file(path) for path in code_paths}
    for path in (*files, *code_paths):
        relative = path.resolve().relative_to(repository)
        destination = plan.output / "inputs" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
    (plan.output / "plan.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "command": [sys.executable, *sys.argv],
                "plan": plan.model_dump(mode="json"),
                "input_sha256": hashes,
                "code_sha256": code_hashes,
                "started_at": datetime.now(UTC).isoformat(),
                "heldout_access": "No real_test video is opened or decoded.",
            },
            indent=2,
        )
        + "\n"
    )
    baseline = YoloDetector(load_detector_configuration(plan.baseline_detector))
    candidate = YoloDetector(load_detector_configuration(plan.candidate_detector))
    fragment_config = read_record(plan.fragments, FragmentConfig)
    reports: list[WindowRun] = []
    for index, clip in enumerate(clips, 1):
        print(f"[{index}/{len(clips)}] Processing development clip {clip.clip_id}", flush=True)
        video = require_child(plan.data_root.resolve() / clip.relative_path, plan.data_root.resolve())
        source_hash = sha256_file(video)
        validate_development_source(plan.registry, source_hash, "development")
        capture = cv2.VideoCapture(str(video))
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        dimensions = (int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        capture.release()
        if fps <= 0 or min(dimensions) <= 0:
            raise ValueError(f"Development clip '{clip.clip_id}' has invalid FPS/dimensions.")
        rate = FrameRate(round(fps * 1000000), 1000000)
        for variant, detector, config_path in (
            ("baseline-640", baseline, plan.baseline_detector),
            ("larger-1280", candidate, plan.candidate_detector),
        ):
            records, detections, elapsed, first, last, count = _run_window(video, clip, detector, plan, variant, rate)
            reports.append(
                _score_window(
                    clip,
                    variant,
                    records,
                    detections,
                    dimensions,
                    fps,
                    source_hash,
                    elapsed,
                    (first, last, count),
                    config_path,
                    detector,
                    plan,
                    plan.output / "clips" / clip.clip_id / variant,
                )
            )
            if variant == "larger-1280":
                started = perf_counter()
                links = propose_fragment_links(records, endpoint_appearance(video, records, rate), fragment_config)
                linked = apply_fragment_links(
                    records, links, "larger-1280-linked", fragment_config.interpolation_max_gap_frames
                )
                folder = plan.output / "clips" / clip.clip_id / "larger-1280-linked"
                reports.append(
                    _score_window(
                        clip,
                        "larger-1280-linked",
                        linked,
                        detections,
                        dimensions,
                        fps,
                        source_hash,
                        elapsed + perf_counter() - started,
                        (first, last, count),
                        config_path,
                        detector,
                        plan,
                        folder,
                    )
                )
                (folder / "fragment_links.json").write_text(
                    json.dumps(
                        {
                            "schema_version": "1.0",
                            "config_sha256": hashes[str(plan.fragments)],
                            "links": [link.model_dump(mode="json") for link in links],
                        },
                        indent=2,
                    )
                    + "\n"
                )
        verify_hash(video, source_hash)
        print(
            f"[{index}/{len(clips)}] {clip.clip_id}: measured baseline, larger input and fragment linking", flush=True
        )
        (plan.output / "results.json").write_text(
            json.dumps(
                {
                    "format": "minivision.development-comparison/1",
                    "complete": index == len(clips),
                    "processed_clips": index,
                    "runs": [report.model_dump(mode="json") for report in reports],
                },
                indent=2,
            )
            + "\n"
        )
    for path in files:
        verify_hash(path, hashes[str(path)])
    for path in code_paths:
        verify_hash(path, code_hashes[str(path.relative_to(repository))])
    (plan.output / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "complete": True,
                "clip_count": len(clips),
                "artifacts": {
                    path.relative_to(plan.output).as_posix(): sha256_file(path)
                    for path in sorted(plan.output.rglob("*"))
                    if path.is_file()
                },
            },
            indent=2,
        )
        + "\n"
    )
    return plan.output
