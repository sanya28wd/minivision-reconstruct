"""Source-bound incident overlays shared by interactive replay and exported diagrams."""

from pathlib import Path

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident import review
from minivision_reconstruct.incident.models import EventConfidence, EventStatus, IncidentEventType, IncidentManifest
from minivision_reconstruct.movement.models import MovementManifest
from minivision_reconstruct.reconstruction.models import Artifact, Point, ReconstructionError, SourceFrame, require_child
from minivision_reconstruct.reconstruction.storage import read_record, read_records, verify_hash


class ReplayIncident(Artifact):
    """Effective reviewer state; this overlay never establishes an approved finding."""

    event_id: str
    event_type: IncidentEventType
    track_ids: tuple[int, ...]
    start_frame: int
    peak_frame: int
    end_frame: int
    location: Point
    status: EventStatus
    confidence: EventConfidence


class ReplayIncidents(Artifact):
    incident_run: str | None
    events: tuple[ReplayIncident, ...]


def replay_incidents(run: Path) -> ReplayIncidents:
    """Load the newest matching, hash-bound run and apply its effective reviewer decisions."""
    case: Path = run.parents[2]
    candidates: list[tuple[Path, IncidentManifest]] = []
    reconstruction_hash: str = sha256_file(run / "manifest.json")
    for folder in sorted((case / "analysis/incident").glob("incident-*")):
        incident: Path = require_child(folder, case)
        manifest: IncidentManifest = read_record(incident / "manifest.json", IncidentManifest)
        if manifest.case_id != case.name:
            raise ReconstructionError(f"Incident run '{incident}' belongs to case '{manifest.case_id}', expected '{case.name}'.")
        movement: Path = require_child(case / "analysis/movement" / manifest.movement_run, case)
        movement_manifest: MovementManifest = read_record(movement / "manifest.json", MovementManifest)
        if movement_manifest.reconstruction_run != run.name:
            continue
        verify_hash(movement / "manifest.json", manifest.source_movement_manifest_sha256)
        if movement_manifest.source_reconstruction_manifest_sha256 != reconstruction_hash:
            raise ReconstructionError(f"Incident run '{incident}' references a different reconstruction manifest.")
        candidates.append((incident, manifest))
    if not candidates:
        return ReplayIncidents(incident_run=None, events=())
    selected: Path = max(candidates, key=lambda item: item[1].created_at)[0]
    frames: tuple[SourceFrame, ...] = read_records(run / "source_frames.jsonl", SourceFrame)
    effective = review.effective_view(selected, review.review_revisions(selected)[-1])
    events: list[ReplayIncident] = []
    for item in effective.events:
        if item.status == "REJECTED_BY_REVIEWER":
            continue
        event = item.proposal
        peak: int = min(frames, key=lambda frame: abs(frame.source_time - item.peak_time)).source_frame
        events.append(ReplayIncident(
            event_id=event.event_id, event_type=event.event_type, track_ids=event.track_ids,
            start_frame=min(event.start_frame, peak), peak_frame=peak, end_frame=max(event.end_frame, peak),
            location=item.location, status=item.status, confidence=event.confidence,
        ))
    return ReplayIncidents(incident_run=selected.name, events=tuple(events))
