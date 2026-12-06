"""Identity-aware development benchmarks with source-bound annotations and optimal frame assignment.

The annotation JSON names the source SHA-256, annotator, split, every completely labelled
source frame, and boxes with stable identity/class labels. Predictions on unlabelled frames
are excluded. Synthetic results remain explicitly synthetic; held-out registry entries are refused.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.optimize import linear_sum_assignment

from minivision_reconstruct.domain.models import TrackRecord
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.review_workflow import load_track_records
from minivision_reconstruct.perception.ua_detrac_evaluation import BoundingBox, _iou
from minivision_reconstruct.reconstruction.models import require_identifier, require_child
from minivision_reconstruct.reconstruction.storage import verify_hash


class TruthBox(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    source_frame: int = Field(ge=0)
    identity: str = Field(min_length=1)
    class_name: Literal["person", "bicycle", "car", "motorcycle", "bus", "truck"]
    bbox: tuple[float, float, float, float]

    @model_validator(mode="after")
    def ordered_box(self) -> Self:
        if self.bbox[2] <= self.bbox[0] or self.bbox[3] <= self.bbox[1] or min(self.bbox) < 0:
            raise ValueError("Ground-truth boxes must have positive area and nonnegative source coordinates.")
        return self


class TrackingTruth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    format: Literal["minivision.tracking-truth/1"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    split: Literal["development", "synthetic"]
    annotator: str = Field(min_length=1)
    labelled_frames: tuple[int, ...]
    boxes: tuple[TruthBox, ...]

    @model_validator(mode="after")
    def independent_labels(self) -> Self:
        if not self.annotator.strip() or not self.labelled_frames or len(set(self.labelled_frames)) != len(self.labelled_frames) or min(self.labelled_frames) < 0:
            raise ValueError("Provide an annotator and unique, completely labelled source frames.")
        keys = {(b.source_frame, b.identity) for b in self.boxes}
        if len(keys) != len(self.boxes) or any(b.source_frame not in self.labelled_frames for b in self.boxes):
            raise ValueError("Each identity can have one box per labelled source frame.")
        return self


def frame_matches(truth: tuple[TruthBox, ...], predictions: tuple[TrackRecord, ...], threshold: float) -> tuple[tuple[int, int, float], ...]:
    if not truth or not predictions:
        return ()
    overlaps = np.asarray([[_iou(BoundingBox(*t.bbox), BoundingBox(float(p.bbox_x1), float(p.bbox_y1), float(p.bbox_x2), float(p.bbox_y2))) if t.class_name == p.class_name else 0.0 for p in predictions] for t in truth])
    # A large invalid-edge penalty maximizes valid match count before total overlap.
    cost = np.where(overlaps >= threshold, 1.0 - overlaps, len(truth) + len(predictions) + 1.0)
    rows, columns = linear_sum_assignment(cost)
    return tuple((int(a), int(b), float(overlaps[a, b])) for a, b in zip(rows, columns, strict=True) if overlaps[a, b] >= threshold)


def tracking_metrics(truth: TrackingTruth, records: tuple[TrackRecord, ...], threshold: float) -> dict[str, object]:
    if not 0 < threshold <= 1:
        raise ValueError("IoU threshold must be in (0,1].")
    gt: dict[int, list[TruthBox]] = defaultdict(list)
    predicted: dict[int, list[TrackRecord]] = defaultdict(list)
    for box in truth.boxes:
        gt[box.source_frame].append(box)
    for record in records:
        if record.state in {"observed", "recovered", "manual"}:
            if None in (record.bbox_x1,record.bbox_y1,record.bbox_x2,record.bbox_y2):
                raise ValueError("An available prediction has no bounding box.")
            predicted[record.frame_number].append(record)
    last_id: dict[str, int] = {}
    was_matched: dict[str, bool] = {}
    seen: set[str] = set()
    matched = false_positive = missed = switches = fragments = 0
    transitions: list[dict[str, object]] = []
    for frame in sorted(truth.labelled_frames):
        targets, estimates = tuple(gt[frame]), tuple(predicted[frame])
        pairs = frame_matches(targets, estimates, threshold)
        matched += len(pairs)
        false_positive += len(estimates) - len(pairs)
        missed += len(targets) - len(pairs)
        paired = {a for a, _, _ in pairs}
        for a, b, overlap in pairs:
            identity, track = targets[a].identity, estimates[b].track_id
            changed = identity in last_id and last_id[identity] != track
            fragmented = identity in seen and not was_matched.get(identity, False)
            switches += int(changed)
            fragments += int(fragmented)
            if changed or fragmented:
                transitions.append({"source_frame":frame,"identity":identity,"previous_track":last_id.get(identity),"track_id":track,"identity_switch":changed,"fragmentation":fragmented,"iou":overlap})
            last_id[identity] = track
            was_matched[identity] = True
            seen.add(identity)
        for index, box in enumerate(targets):
            if index not in paired:
                was_matched[box.identity] = False
    return {"frames":len(truth.labelled_frames),"ground_truth_boxes":len(truth.boxes),"true_positives":matched,"false_positives":false_positive,"false_negatives":missed,"precision":matched / (matched + false_positive) if matched + false_positive else None,"recall":matched / (matched + missed) if matched + missed else None,"identity_switches":switches,"fragmentations":fragments,"identity_transitions":transitions}


def validate_development_source(registry: Path, source_hash: str, split: str) -> None:
    with registry.open(newline="") as stream:
        registrations = [row for row in csv.DictReader(stream) if row["sha256"] == source_hash]
    if any(row["development_allowed"].lower() != "true" for row in registrations):
        raise ValueError("This footage is sealed for held-out evaluation; development benchmarking is refused.")
    if split == "development" and not registrations:
        raise ValueError("Development footage must be registered with development_allowed=true.")


def benchmark_tracking(cases_root: Path, case_id: str, run_ids: tuple[str, ...], annotations: Path, registry: Path, threshold: float, output: Path) -> Path:
    require_identifier(case_id, "case")
    truth = TrackingTruth.model_validate_json(annotations.read_bytes())
    validate_development_source(registry, truth.source_video_sha256, truth.split)
    evidence = json.loads((cases_root / case_id / "metadata/evidence_manifest.json").read_bytes())
    verify_hash(require_child(cases_root / evidence["preserved_relative_path"],cases_root / case_id),truth.source_video_sha256)
    if evidence["preserved_sha256"] != truth.source_video_sha256 or max(truth.labelled_frames) >= evidence["decoded_frame_count"]:
        raise ValueError("Annotations do not match the original source video and its frame range.")
    reports: list[dict[str, object]] = []
    for run_id in run_ids:
        require_identifier(run_id, "tracking run")
        folder = cases_root / case_id / "analysis/tracks" / run_id
        manifest = json.loads((folder / "run_manifest.json").read_bytes())
        if manifest["case_id"] != case_id or manifest["run_id"] != run_id or manifest["evidence_sha256"] != truth.source_video_sha256:
            raise ValueError("The tracking manifest does not match the selected source, case and run.")
        verify_hash(folder / "tracks.jsonl", manifest["tracks_sha256"])
        records = load_track_records(folder / "tracks.jsonl", case_id, run_id)
        configuration = {"detector":{key:value for key,value in manifest["detector_configuration"].items() if key != "weights_path"},"tracker":manifest["tracker_configuration"],"weight_sha256":manifest["detector"]["weight_sha256"]}
        if "fragment_config_sha256" in manifest:
            verify_hash(folder / "fragment_config.json", manifest["fragment_config_sha256"])
            verify_hash(folder / "fragment_links.json", manifest["fragment_links_sha256"])
            configuration["fragment_config_sha256"] = manifest["fragment_config_sha256"]
        if "guided_tracking" in manifest:
            guided = manifest["guided_tracking"]
            for filename, key in (("guided_plan.json", "plan_sha256"), ("frame_inputs.jsonl", "frame_inputs_sha256"), ("guidance.json", "guidance_sha256")):
                verify_hash(folder / filename, guided[key])
            configuration["guided_tracking"] = guided
        fingerprint = hashlib.sha256(json.dumps(configuration,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        reports.append({"run_id":run_id,"configuration_fingerprint":fingerprint,"tracking_manifest_sha256":sha256_file(folder / "run_manifest.json"),"manifest":manifest,"metrics":tracking_metrics(truth,records,threshold)})
    if not reports:
        raise ValueError("Select at least one tracking run to benchmark.")
    result = {"format":"minivision.tracking-benchmark/1","case_id":case_id,"source_video_sha256":truth.source_video_sha256,"annotation_sha256":sha256_file(annotations),"annotator":truth.annotator,"split":truth.split,"registry_sha256":sha256_file(registry),"iou_threshold":threshold,"method":"Maximum-cardinality then maximum-IoU Hungarian matching per labelled frame; observed, recovered and manual predictions only","runs":reports}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as stream:
        stream.write(json.dumps(result,sort_keys=True,indent=2,allow_nan=False) + "\n")
    return output
