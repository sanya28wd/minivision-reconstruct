"""Score event proposals against independently annotated complete clips, including negative clips."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.optimize import linear_sum_assignment

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.models import IncidentEvent
from minivision_reconstruct.incident.review import load_incident_run
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.models import require_identifier, require_child
from minivision_reconstruct.reconstruction.storage import verify_hash, load_bundle


class AnnotatedEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    event_id: str
    event_type: Literal["collision_candidate", "near_miss_candidate", "single_vehicle_candidate"]
    frame_window: tuple[int, int]

    @model_validator(mode="after")
    def ordered_window(self) -> Self:
        if self.frame_window[0] < 0 or self.frame_window[1] < self.frame_window[0]:
            raise ValueError("An event requires an ordered, nonnegative source-frame window.")
        return self


class EventTruth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    format: Literal["minivision.event-truth/1"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    split: Literal["development", "synthetic"]
    annotator: str = Field(min_length=1)
    complete_clip_labelled: Literal[True]
    events: tuple[AnnotatedEvent, ...]


def proposal_metrics(truth: EventTruth, events: tuple[IncidentEvent, ...]) -> dict[str, object]:
    pairs: tuple[tuple[int, int], ...] = ()
    if truth.events and events:
        eligible = np.asarray([[target.event_type == event.event_type and target.frame_window[0] <= event.peak_frame <= target.frame_window[1] for event in events] for target in truth.events])
        distances = np.asarray([[abs(sum(target.frame_window) / 2 - event.peak_frame) / (1 + target.frame_window[1] - target.frame_window[0]) for event in events] for target in truth.events])
        cost = np.where(eligible, distances, len(truth.events) + len(events) + 1)
        rows, columns = linear_sum_assignment(cost)
        pairs = tuple((int(a),int(b)) for a,b in zip(rows,columns,strict=True) if eligible[a,b])
    matched = len(pairs)
    return {"ground_truth_events":len(truth.events),"predicted_events":len(events),"matched_events":matched,"false_positives":len(events)-matched,"false_negatives":len(truth.events)-matched,"precision":matched / len(events) if events else None,"recall":matched / len(truth.events) if truth.events else None,"false_alarms_per_clip":len(events)-matched,"negative_clip":not truth.events,"matches":[{"event_id":truth.events[a].event_id,"proposal_id":events[b].event_id,"peak_frame":events[b].peak_frame} for a,b in pairs]}


def benchmark_proposals(cases_root: Path, case_id: str, run_id: str, annotations: Path, registry: Path, output: Path) -> Path:
    require_identifier(case_id,"case")
    require_identifier(run_id,"incident run")
    truth = EventTruth.model_validate_json(annotations.read_bytes())
    validate_development_source(registry,truth.source_video_sha256,truth.split)
    evidence = json.loads((cases_root / case_id / "metadata/evidence_manifest.json").read_bytes())
    verify_hash(require_child(cases_root / evidence["preserved_relative_path"],cases_root / case_id),truth.source_video_sha256)
    if evidence["preserved_sha256"] != truth.source_video_sha256 or any(event.frame_window[1] >= evidence["decoded_frame_count"] for event in truth.events):
        raise ValueError("Event annotations do not match the original source and frame range.")
    folder = cases_root / case_id / "analysis/incident" / run_id
    run = load_incident_run(folder)
    if run.manifest.case_id != case_id or run.manifest.run_id != run_id:
        raise ValueError("The incident manifest does not belong to the selected case and run.")
    movement_path = cases_root / case_id / "analysis/movement" / run.manifest.movement_run / "manifest.json"
    verify_hash(movement_path,run.manifest.source_movement_manifest_sha256)
    movement = json.loads(movement_path.read_bytes())
    reconstruction = cases_root / case_id / "analysis/reconstruction" / movement["reconstruction_run"]
    verify_hash(reconstruction / "manifest.json",movement["source_reconstruction_manifest_sha256"])
    if load_bundle(reconstruction,"initial","initial").manifest.source_video_sha256 != truth.source_video_sha256:
        raise ValueError("The event benchmark reconstruction belongs to another source video.")
    result = {"format":"minivision.event-benchmark/1","case_id":case_id,"incident_run":run_id,"configuration_fingerprint":run.manifest.config_sha256,"source_video_sha256":truth.source_video_sha256,"annotation_sha256":sha256_file(annotations),"split":truth.split,"annotator":truth.annotator,"incident_manifest_sha256":sha256_file(folder / "manifest.json"),"metrics":proposal_metrics(truth,run.events)}
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open("x") as stream:
        stream.write(json.dumps(result,sort_keys=True,indent=2,allow_nan=False) + "\n")
    return output
