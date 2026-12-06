"""Source-verified image-space incident analysis for scenes without measured metric scale."""

from datetime import UTC, datetime
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import TypeAdapter

from minivision_reconstruct.domain.models import EvidenceManifest
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.image_space import ImageIncidentConfig, propose_image_incidents
from minivision_reconstruct.incident.models import (
    ContributionAssessment,
    IncidentError,
    IncidentManifest,
    IncidentEvent,
    NOT_A_VIOLATION_FINDING,
    UnresolvedFact,
)
from minivision_reconstruct.movement.models import MovementManifest, SmoothedPoint
from minivision_reconstruct.movement.pipeline import _write_jsonl
from minivision_reconstruct.reconstruction.models import ArtifactHash, require_child, require_identifier
from minivision_reconstruct.reconstruction.storage import (
    load_bundle,
    read_record,
    read_records,
    verify_hash,
    write_record,
)


def analyze_image_incident(cases_root: Path, case_id: str, movement_run: str, config_path: Path, run_id: str) -> Path:
    """Use source boxes directly, retain auditable movement provenance, and abstain from contributor assignment.

    Raw candidate locations are normalized source-image coordinates. Proximity thresholds use
    contemporaneous vehicle box heights, never arbitrary relative road-plane units.
    Single-vehicle impacts, collision subtype, PET and road-rule actions are unassessed.
    """
    for identifier in (case_id, movement_run, run_id):
        require_identifier(identifier, "image incident identifier")
    root = cases_root.resolve()
    case = require_child(root / case_id, root)
    movement_path = require_child(case / "analysis/movement" / movement_run, case)
    movement_hash = sha256_file(movement_path / "manifest.json")
    movement = read_record(movement_path / "manifest.json", MovementManifest)
    if movement.calibration_mode != "non_metric" or movement.unit != "relative_units":
        raise IncidentError(
            "Use metric incident analysis for measured road-plane inputs; this workflow is explicitly non-metric."
        )
    if movement.case_id != case_id or movement.run_id != movement_run:
        raise IncidentError("Image incident inputs do not match the selected case and movement run.")
    for artifact in movement.artifacts:
        verify_hash(require_child(movement_path / artifact.filename, movement_path), artifact.sha256)
    reconstruction = require_child(case / "analysis/reconstruction" / movement.reconstruction_run, case)
    verify_hash(reconstruction / "manifest.json", movement.source_reconstruction_manifest_sha256)
    bundle = load_bundle(reconstruction, "initial", "initial")
    evidence = TypeAdapter(EvidenceManifest).validate_json((case / "metadata/evidence_manifest.json").read_bytes())
    source = require_child(root / evidence.preserved_relative_path, case)
    verify_hash(source, evidence.preserved_sha256)
    if (
        bundle.manifest.source_video_sha256 != evidence.preserved_sha256
        or evidence.width is None
        or evidence.height is None
    ):
        raise IncidentError("Image incident analysis requires matching source evidence and known source dimensions.")
    config = read_record(config_path, ImageIncidentConfig)
    config_hash = sha256_file(config_path)
    image_events = propose_image_incidents(bundle.observations, case_id, (evidence.width, evidence.height), config)
    projected = {
        (point.track_id, point.source_frame): point
        for point in read_records(movement_path / "smoothed.jsonl", SmoothedPoint)
    }
    projected_events: list[IncidentEvent] = []
    for event in image_events:
        first = projected.get((event.track_ids[0], event.peak_frame))
        second = projected.get((event.track_ids[1], event.peak_frame))
        if (
            first is None
            or second is None
            or first.raw_position is None
            or second.raw_position is None
            or first.position_uncertainty is None
            or second.position_uncertainty is None
        ):
            continue
        location = (
            (first.raw_position[0] + second.raw_position[0]) / 2,
            (first.raw_position[1] + second.raw_position[1]) / 2,
        )
        uncertainty = math.hypot(first.position_uncertainty, second.position_uncertainty) / 2
        projected_events.append(event.model_copy(update={"location": location, "location_uncertainty": uncertainty}))
    events = tuple(projected_events)
    assessments = tuple(
        ContributionAssessment(
            assessment_id=event.event_id + "-assessment",
            case_id=case_id,
            event_id=event.event_id,
            involved_track_ids=event.track_ids,
            contributing_track_ids=(),
            outcome="UNDETERMINED",
            lookback_window=event.time_window,
            observed_actions=(),
            supporting_evidence=(),
            counterevidence=(),
            applicable_road_context_refs=(),
            unresolved_facts=(
                UnresolvedFact(
                    kind="non_metric_calibration",
                    track_ids=event.track_ids,
                    time_window=event.time_window,
                    description="Image-plane proximity is perspective-dependent and does not establish calibrated road geometry or contributing actions.",
                    decisive=True,
                ),
            ),
            rule_source=None,
            disclaimer=NOT_A_VIOLATION_FINDING,
            confidence="low",
            provenance="inferred",
            status="PROPOSED_BY_SYSTEM",
            created_by=config.config_id,
        )
        for event in events
    )
    directory = case / "analysis/incident"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / run_id
    if destination.exists():
        raise IncidentError(f"Incident run '{destination}' already exists; select a new run ID.")
    with TemporaryDirectory(prefix=".image-incident-", dir=directory) as temporary:
        staged = Path(temporary)
        (staged / "conflicts.jsonl").touch(exist_ok=False)
        _write_jsonl(staged / "events.jsonl", events)
        _write_jsonl(staged / "assessments.jsonl", assessments)
        (staged / "image_proposals.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "location_basis": "normalized_source_image",
                    "proposals": [event.model_dump(mode="json") for event in image_events],
                },
                indent=2,
            )
            + "\n"
        )
        (staged / "config.json").write_bytes(config_path.read_bytes())
        manifest = IncidentManifest(
            schema_version="1.0",
            case_id=case_id,
            run_id=run_id,
            movement_run=movement_run,
            source_movement_manifest_sha256=movement_hash,
            config_id=config.config_id,
            config_sha256=config_hash,
            pipeline_version="0.1.0+image-incident-3",
            unit="relative_units",
            conflict_count=0,
            event_count=len(events),
            assessment_count=len(assessments),
            created_at=datetime.now(UTC).isoformat(),
            limitations=(
                "Proximity thresholds use mean source-image box heights; reviewed event locations use the existing relative road-plane projection, never metres.",
                "Raw normalized source-image proposals are retained separately in image_proposals.json; candidates without available projected positions are not placed on the road-plane timeline.",
                "No speed, acceleration, metric separation or time-to-collision is calculated.",
                "Image-plane path angles depend on perspective; collision type and single-vehicle impacts remain unassessed.",
                "PET and contributing actions are unassessed; every contribution outcome remains UNDETERMINED.",
                "Proximity and two independent observed consequence kinds are required for collision proposals; image box overlap alone is insufficient.",
                "All outputs remain system proposals requiring source-footage review.",
            ),
            artifacts=tuple(
                ArtifactHash(filename=path.name, sha256=sha256_file(path)) for path in sorted(staged.iterdir())
            ),
        )
        verify_hash(source, evidence.preserved_sha256)
        verify_hash(movement_path / "manifest.json", movement_hash)
        verify_hash(config_path, config_hash)
        write_record(staged / "manifest.json", manifest)
        staged.rename(destination)
    return destination
