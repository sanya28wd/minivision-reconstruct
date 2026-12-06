"""Export label-blind detection context for a video accident model across the component file boundary."""

import math
from pathlib import Path
from typing import Literal

from pydantic import Field

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.models import IncidentEvent
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector
from minivision_reconstruct.reconstruction.models import (
    Artifact,
    ReconstructionManifest,
    SourceFrame,
)
from minivision_reconstruct.reconstruction.storage import read_record, write_record


class TrackSample(Artifact):
    source_frame: int
    source_time: float
    track_id: int
    class_name: str
    bbox: tuple[float, float, float, float]
    state: str
    provenance: str
    confidence: float | None


class CandidateContext(Artifact):
    proposal_id: str
    proposal_type: str
    track_ids: tuple[int, ...]
    peak_source_frame: int
    peak_source_time: float
    suggested_window_seconds: tuple[float, float]


class TemporalPacket(Artifact):
    format: Literal["minivision.temporal-accident-input/1"]
    case_id: str
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reconstruction_manifest_sha256: str
    observations_sha256: str
    tracking_run: str
    source_width: int
    source_height: int
    duration_seconds: float
    source_frames: tuple[SourceFrame, ...]
    candidate_context: tuple[CandidateContext, ...]
    track_samples: tuple[TrackSample, ...]
    limitations: tuple[str, ...]


def select_temporal_candidates(
    events: tuple[IncidentEvent, ...],
    maximum_suggestions: int,
    minimum_separation_seconds: float,
) -> tuple[IncidentEvent, ...]:
    """Keep contact hypotheses ahead of proximity alerts, then spread the remaining attention across time."""
    if (
        maximum_suggestions < 1
        or not math.isfinite(minimum_separation_seconds)
        or minimum_separation_seconds <= 0
    ):
        raise ValueError(
            "Temporal attention requires a positive suggestion limit and finite positive time separation."
        )
    priority = {"high": 0, "medium": 1, "low": 2}
    ranked = sorted(
        events,
        key=lambda event: (
            event.event_type == "near_miss_candidate",
            priority[event.confidence],
            -sum(signal.kind == "consequence" for signal in event.signals),
            event.peak_time,
        ),
    )
    selected: list[IncidentEvent] = []
    for event in ranked:
        if event.event_type != "near_miss_candidate" or all(
            abs(event.peak_time - previous.peak_time) >= minimum_separation_seconds
            for previous in selected
        ):
            selected.append(event)
        if len(selected) == maximum_suggestions:
            break
    return tuple(selected)


def export_temporal_packet(
    cases_root: Path,
    run: Path,
    scene_revision: str,
    marker_revision: str,
    events: tuple[IncidentEvent, ...],
    registry: Path,
    output: Path,
) -> Path:
    """Rank up to six detector hypotheses without reference labels; the model still examines the full original clip."""
    declared = read_record(run / "manifest.json", ReconstructionManifest)
    validate_development_source(registry, declared.source_video_sha256, "development")
    media = ReplayMediaConnector(cases_root, run, scene_revision, marker_revision, 0)
    bundle = media.bundle
    manifest = bundle.manifest
    ranked = select_temporal_candidates(events, 6, 1.5)
    if any(event.case_id != manifest.case_id for event in ranked):
        raise ValueError(
            "Temporal model candidates must belong to the selected source case."
        )
    contexts = tuple(
        CandidateContext(
            proposal_id=event.event_id,
            proposal_type=event.event_type,
            track_ids=event.track_ids,
            peak_source_frame=event.peak_frame,
            peak_source_time=event.peak_time,
            suggested_window_seconds=(
                max(0.0, event.peak_time - 1.5),
                min(manifest.duration_seconds, event.peak_time + 1.5),
            ),
        )
        for event in ranked
    )
    frames = {
        min(
            bundle.source_frames, key=lambda frame: abs(frame.source_time - time)
        ).source_frame
        for event in ranked
        for time in (
            max(0.0, event.peak_time - 1.5),
            event.peak_time,
            min(manifest.duration_seconds, event.peak_time + 1.5),
        )
    }
    tracks = {identity for event in ranked for identity in event.track_ids}
    samples = tuple(
        TrackSample(
            source_frame=row.source_frame,
            source_time=row.source_time,
            track_id=row.track_id,
            class_name=row.class_name,
            bbox=row.bbox,
            state=row.state,
            provenance=row.provenance,
            confidence=row.detection_confidence,
        )
        for row in bundle.observations
        if row.source_frame in frames
        and row.track_id in tracks
        and row.bbox is not None
        and row.state in {"observed", "recovered", "manual"}
    )
    packet = TemporalPacket(
        format="minivision.temporal-accident-input/1",
        case_id=manifest.case_id,
        source_video_sha256=manifest.source_video_sha256,
        reconstruction_manifest_sha256=sha256_file(run / "manifest.json"),
        observations_sha256=sha256_file(run / "observations.jsonl"),
        tracking_run=manifest.tracking_run,
        source_width=manifest.source_width,
        source_height=manifest.source_height,
        duration_seconds=manifest.duration_seconds,
        source_frames=bundle.source_frames,
        candidate_context=contexts,
        track_samples=samples,
        limitations=(
            "Tracker hypotheses are unreviewed and may have switched identities or missed vehicles.",
            "Suggested windows are not collision labels. Inspect the whole original video, including events outside the windows.",
            "Bounding boxes are source pixels, not measured distances. No speed or acceleration may be inferred.",
            "Return uncertain when contact or participant identity cannot be established; never treat missing detections as no incident.",
        ),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    write_record(output, packet)
    return output
