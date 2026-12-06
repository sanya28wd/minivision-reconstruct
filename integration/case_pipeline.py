"""Run published reconstruction workflows in their own environment using JSON on stdin/stdout.

All filesystem roots and configurations are server-owned environment settings. Requests contain
only case/run identifiers and reviewed values. No application package is imported here.
"""

from __future__ import annotations

import argparse
import json
import math
import hashlib
import os
import sys
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, Field

from integration.tools_worker.bundle_export import export_bundle
from integration.job_receipts import OperationJournal, implementation_fingerprint
from minivision_reconstruct import auto_calibration
from minivision_reconstruct.camera_profiles import ProfileGeometry, create_profile, find_profile, fingerprint_from_frames, save_profile
from minivision_reconstruct.perception.contact_identity import ContactParameters
from minivision_reconstruct.perception.crash_alert import load_crash_alert_configuration, run_crash_alert
from minivision_reconstruct.perception.crash_window import run_crash_window
from minivision_reconstruct.calibration import (
    build_calibration,
    parse_correspondence_rows,
    parse_road_feature,
    save_assessed_calibration,
)
from minivision_reconstruct.domain.models import EvidenceManifest, FrameRate
from minivision_reconstruct.evidence.case_store import ingest_case
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident import review as incident_review
from minivision_reconstruct.incident.models import ReviewDecision
from minivision_reconstruct.incident.pipeline import analyze_incident
from minivision_reconstruct.incident.image_pipeline import analyze_image_incident
from minivision_reconstruct.ocr.pipeline import extract_case_ocr, load_ocr_run
from minivision_reconstruct.movement.pipeline import analyze_movement
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.review_workflow import (
    export_reviewed_revision,
    load_track_records,
    open_review_context,
)
from minivision_reconstruct.perception.tracking_configuration import (
    load_tracker_configuration,
)
from minivision_reconstruct.perception.tracking_workflow import run_tracking_case
from minivision_reconstruct.reconstruction.models import require_identifier
from minivision_reconstruct.reconstruction.pipeline import (
    prepare_reconstruction,
    reviewed_track_input,
)
from minivision_reconstruct.reconstruction.quality_models import CalibrationReview
from minivision_reconstruct.reconstruction.storage import load_bundle, verify_hash
from minivision_reconstruct.video.reader import read_frame_at


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    case_id: str = Field(pattern=r"^case-[a-f0-9]{32}$")
    operation_id: UUID
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    tracking_run: str | None
    calibration_revision: str | None
    parameters: dict[str, Any]


@dataclass(frozen=True)
class Settings:
    cases: Path
    evidence: Path
    exports: Path
    repository: Path
    detector: Path
    tracker: Path
    movement: Path
    incident: Path
    image_incident: Path
    ocr: Path
    ffmpeg: str
    ffprobe: str
    crash_window_detector: Path | None = None   # P03-06 crash-window setting (optional; operation refused without it)
    crash_window_tracker: Path | None = None
    crash_window_contact: Path | None = None    # P03-06a contact-pass parameters (configs/contact_identity.json); None = off
    camera_profiles: Path | None = None         # P05-01 profile store (optional)
    crash_alert: Path | None = None             # P04-08 crash-alert configuration (configs/crash_alert_p04_08.json); None = off


def settings_from_env() -> Settings:
    names = (
        "INCIDENTDESK_CASES_ROOT",
        "INCIDENT_EVIDENCE_DIR",
        "INCIDENTDESK_EVIDENCE_EXPORTS_ROOT",
    )
    paths = tuple(Path(os.environ[name]) for name in names)
    for path in paths:
        if (
            not path.is_absolute()
            or not path.is_dir()
            or any(p.is_symlink() for p in (path, *path.parents))
        ):
            raise ValueError(
                f"Configure an existing absolute directory without links: {path}"
            )
    root = Path(__file__).resolve().parents[1]
    return Settings(
        paths[0],
        paths[1],
        paths[2],
        root,
        Path(os.environ["INCIDENTDESK_DETECTOR_CONFIG"]),
        Path(os.environ["INCIDENTDESK_TRACKER_CONFIG"]),
        Path(os.environ["INCIDENTDESK_MOVEMENT_CONFIG"]),
        Path(os.environ["INCIDENTDESK_INCIDENT_CONFIG"]),
        Path(os.environ["INCIDENTDESK_IMAGE_INCIDENT_CONFIG"]),
        Path(os.environ["INCIDENTDESK_OCR_CONFIG"]),
        os.environ["RECONSTRUCTION_FFMPEG"],
        os.environ["RECONSTRUCTION_FFPROBE"],
        _optional_path("INCIDENTDESK_CRASH_WINDOW_DETECTOR_CONFIG"),
        _optional_path("INCIDENTDESK_CRASH_WINDOW_TRACKER_CONFIG"),
        _optional_path("INCIDENTDESK_CRASH_WINDOW_CONTACT_CONFIG"),
        _optional_path("INCIDENTDESK_CAMERA_PROFILES_ROOT"),
        _optional_path("INCIDENTDESK_CRASH_ALERT_CONFIG"),
    )


def _optional_path(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value) if value else None


def load_evidence(
    request: Request, settings: Settings
) -> tuple[Path, EvidenceManifest]:
    case = settings.cases / request.case_id
    if (
        not case.resolve(strict=True).is_relative_to(settings.cases.resolve())
        or case.is_symlink()
    ):
        raise ValueError("Case directory is outside the configured root.")
    evidence = EvidenceManifest(
        **json.loads((case / "metadata/evidence_manifest.json").read_text())
    )
    if (
        evidence.case_id != request.case_id
        or evidence.preserved_sha256 != request.sha256
    ):
        raise ValueError("Case evidence does not match the original uploaded video.")
    return case, evidence


def track(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Ingest the hash-bound upload and run real all-frame detector/ByteTrack inference."""
    source = settings.evidence / "objects" / request.sha256[:2] / request.sha256
    if source.is_symlink() or sha256_file(source) != request.sha256:
        raise ValueError("Original upload is missing or its hash changed.")
    case = settings.cases / request.case_id
    if not case.exists():
        with TemporaryDirectory(prefix=".ingest-", dir=settings.cases) as temporary:
            staged_root = Path(temporary)
            ingest_case(source, staged_root, request.case_id, settings.ffprobe)
            (staged_root / request.case_id).rename(case)
    _, evidence = load_evidence(request, settings)
    detector = load_detector_configuration(settings.detector)
    tracker = load_tracker_configuration(settings.tracker)
    run_id = "tracks-" + request.operation_id.hex
    existing = case / "analysis/tracks" / run_id / "run_manifest.json"
    if existing.exists():
        manifest = json.loads(existing.read_bytes())
        if manifest["evidence_sha256"] != request.sha256 or manifest["case_id"] != request.case_id or manifest["run_id"] != run_id:
            raise ValueError("The existing tracking output belongs to different inputs.")
        verify_hash(existing.parent / "tracks.jsonl", manifest["tracks_sha256"])
        verify_hash(existing.parent / "tracking.avi", manifest["tracking_video_sha256"])
        return {"tracking_run":run_id, "track_count":manifest["total_tracks"], "frame_count":manifest["total_frames"], "width":evidence.width, "height":evidence.height, "duration_seconds":evidence.duration_seconds}
    result = run_tracking_case(
        settings.cases, request.case_id, run_id, detector, tracker
    )
    return {
        "tracking_run": run_id,
        "track_count": result.total_tracks,
        "frame_count": result.total_frames,
        "width": evidence.width,
        "height": evidence.height,
        "duration_seconds": evidence.duration_seconds,
    }


def calibrate(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Validate reviewer-entered road correspondences and save an immutable calibration."""
    case, evidence = load_evidence(request, settings)
    parameters = request.parameters
    frame_number = int(parameters["frame"])
    if not 0 <= frame_number < evidence.decoded_frame_count:
        raise ValueError("Choose a source frame inside the uploaded clip.")
    rate = (
        None
        if evidence.frame_rate_numerator is None
        or evidence.frame_rate_denominator is None
        else FrameRate(evidence.frame_rate_numerator, evidence.frame_rate_denominator)
    )
    frame = read_frame_at(
        settings.cases / evidence.preserved_relative_path, rate, frame_number
    )
    features = tuple(
        parse_road_feature(row["feature_id"], row["name"], row["kind"], row["points"])
        for row in parameters["features"]
    )
    document = build_calibration(
        evidence.case_id,
        evidence.preserved_sha256,
        frame.image.shape[1],
        frame.image.shape[0],
        parameters["mode"],
        parameters["world_unit"],
        parse_correspondence_rows(parameters["control_text"], "control"),
        parse_correspondence_rows(parameters["validation_text"], "validation"),
        float(parameters["validation_tolerance"]),
        features,
    )
    if not document.validation_passed:
        raise ValueError(
            f"Held-out calibration error {document.validation_max_error:g} exceeds tolerance {document.validation_tolerance:g} {document.world_unit}."
        )
    quality_review = CalibrationReview(
        schema_version="1.0", calibration_sha256="0" * 64,
        source_video_sha256=evidence.preserved_sha256, scale_basis=parameters["scale_basis"],
        reference=parameters["measurement_reference"].strip(), reviewer=parameters["reviewer"].strip(),
        fixed_camera=parameters.get("fixed_camera") == "yes", planar_road=parameters.get("planar_road") == "yes",
        geometry_reviewed=parameters.get("geometry_reviewed") == "yes", lens_review=parameters["lens_review"],
        operation_id=str(request.operation_id),
    )
    saved = save_assessed_calibration(case, document, frame.image, quality_review, "revision-job-" + request.operation_id.hex)
    stored = json.loads((saved / "calibration.json").read_bytes())
    assessed = json.loads((saved / "quality_review.json").read_bytes())
    return {"calibration_revision":saved.name, "calibration":stored, "calibration_review":assessed}


def crash_contact(request: Request, evidence: Any) -> tuple[float, str] | None:
    """Optional known crash time for build: parameters crash_time_seconds + crash_time_source (officer | alert_model)."""
    fields = request.parameters or {}
    if "crash_time_seconds" not in fields:
        return None
    try:
        time = float(fields["crash_time_seconds"])
    except (TypeError, ValueError):
        raise ValueError("Give the crash time (crash_time_seconds) as a number of seconds.") from None
    if not math.isfinite(time) or fields.get("crash_time_source") not in ("officer", "alert_model"):
        raise ValueError("State the crash time in seconds and where it comes from: officer or alert_model.")
    if evidence.duration_seconds is not None and not 0 <= time <= evidence.duration_seconds:
        raise ValueError("The crash time lies outside the uploaded clip.")
    return time, fields["crash_time_source"]


def build(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Rebuild every dependent artifact from current reviewed tracks and calibration, then export proposals."""
    case, evidence = load_evidence(request, settings)
    if request.tracking_run is None or request.calibration_revision is None:
        raise ValueError("Review tracks and save a valid calibration before building.")
    for identifier in (request.tracking_run, request.calibration_revision):
        if not identifier.replace("-", "").isalnum():
            raise ValueError("Invalid selected revision identifier.")
    context = open_review_context(settings.cases, request.case_id, request.tracking_run)
    records = load_track_records(
        context.source_records_path, context.case_id, context.source_run_id
    )
    if not records:
        raise ValueError(
            "No road-user tracks are available. Add or correct tracks before reconstruction."
        )
    event_hash = sha256_file(context.event_log_path) if context.event_log_path.exists() else hashlib.sha256(b"").hexdigest()
    input_state = {"events":event_hash,"tracks":context.source_records_sha256}
    previous = journal.read("reviewed-input")
    if previous is not None and previous != input_state:
        raise ValueError("Track corrections changed during this job. Start a new build with the current inputs.")
    journal.save("reviewed-input", input_state)
    matches = []
    for path in sorted(context.event_log_path.parent.glob("revision-*/manifest.json")):
        candidate = json.loads(path.read_bytes())
        if candidate["source_tracks_sha256"] == context.source_records_sha256 and candidate["review_events_sha256"] == event_hash:
            verify_hash(path.parent / "tracks.jsonl", candidate["reviewed_tracks_sha256"])
            verify_hash(path.parent / "reviewed.avi", candidate["reviewed_video_sha256"])
            matches.append(path.parent)
    reviewed = matches[-1] if matches else export_reviewed_revision(context, records)
    tracks = reviewed_track_input(
        settings.cases, request.case_id, request.tracking_run, reviewed.name
    )
    suffix = request.operation_id.hex
    reconstruction = case / "analysis/reconstruction" / ("reconstruction-" + suffix)
    calibration_path = case / "analysis/calibration" / request.calibration_revision / "calibration.json"
    if reconstruction.exists():
        bundle = load_bundle(reconstruction, "initial", "initial")
        if bundle.manifest.source_tracks_sha256 != tracks.sha256 or bundle.manifest.source_calibration_sha256 != sha256_file(calibration_path):
            raise ValueError("The saved reconstruction does not match this job's selected inputs.")
    else:
        prepare_reconstruction(settings.cases, request.case_id, tracks, calibration_path, reconstruction.name, settings.ffmpeg)
    movement = case / "analysis/movement" / ("movement-" + suffix)
    if movement.exists():
        verify_run(movement, {"source_reconstruction_manifest_sha256":sha256_file(reconstruction / "manifest.json")})
    else:
        analyze_movement(settings.cases, request.case_id, reconstruction.name, settings.movement, movement.name, crash_contact(request, evidence))
    incident = case / "analysis/incident" / ("incident-" + suffix)
    if incident.exists():
        verify_run(incident, {"source_movement_manifest_sha256":sha256_file(movement / "manifest.json")})
    else:
        calibration_data = json.loads(calibration_path.read_bytes())
        if calibration_data["mode"] == "metric":
            analyze_incident(settings.cases, request.case_id, movement.name, settings.incident, incident.name)
        else:
            analyze_image_incident(settings.cases, request.case_id, movement.name, settings.image_incident, incident.name)
    ocr_run = "ocr-" + sha256_file(settings.ocr)[:16]
    ocr_path = case / "analysis/ocr" / ocr_run
    if not ocr_path.exists():
        extract_case_ocr(settings.cases, request.case_id, ocr_run, settings.ocr, "fixed-camera-1")
    ocr_manifest, _, ocr_context = load_ocr_run(ocr_path, evidence.preserved_sha256)
    if ocr_manifest.config_sha256 != sha256_file(settings.ocr):
        raise ValueError("The saved OCR run does not match the selected configuration.")
    exported = export_case_bundle(settings, case, evidence, reconstruction, incident, "initial", "initial", "initial", request.operation_id, ocr_run)
    return {
        "reconstruction_run": reconstruction.name,
        "track_count": len({item.record.track_id for item in tracks.records}),
        "movement_run": movement.name,
        "incident_run": incident.name,
        "bundle": exported["bundle"],
        "review_revision": "initial",
        "scene_revision": "initial",
        "marker_revision": "initial",
        "review_decisions": [],
        "quality": json.loads((reconstruction / "quality.json").read_bytes()),
        "ocr": {"run_id": ocr_run, "manifest_sha256": sha256_file(ocr_path / "manifest.json"), "source_video_sha256": evidence.preserved_sha256, "view_id": ocr_manifest.view_id, "context": [item.model_dump(mode="json") for item in ocr_context]},
        "events": [
            json.loads(line)
            for line in (incident / "events.jsonl").read_text().splitlines()
            if line
        ],
        "assessments": [
            json.loads(line)
            for line in (incident / "assessments.jsonl").read_text().splitlines()
            if line
        ],
        "coordinate_unit": json.loads((reconstruction / "scene.json").read_text())[
            "display_unit"
        ],
        "source_frames": [],
    }


def export_case_bundle(
    settings: Settings,
    case: Path,
    evidence: EvidenceManifest,
    reconstruction: Path,
    incident: Path,
    revision: str,
    scene_revision: str,
    marker_revision: str,
    operation_id: UUID,
    ocr_run: str | None,
) -> dict[str, Any]:
    """Reuse the integration packager for one selected producer revision without rewriting artifacts."""
    relative = (reconstruction / "manifest.json").relative_to(settings.cases).as_posix()
    source = {
        "view_id": "fixed-camera-1",
        "original_video_sha256": evidence.preserved_sha256,
        "reconstruction_manifest": relative,
        "video_metadata": json.loads(
            (case / "metadata/video_metadata.json").read_text()
        ),
        "transformations": [
            {
                "operation": "producer reconstruction replay",
                "mapping": relative.replace("manifest.json", "replay_frames.jsonl"),
            }
        ],
    }
    template = {
        "contract_version": "1.0",
        "producer": "minivision-reconstruct",
        "case_id": case.name,
        "config_identifiers": [
            sha256_file(path)
            for path in (
                settings.detector,
                settings.tracker,
                settings.movement,
                settings.incident,
                settings.image_incident,
            )
        ],
        "model_identifiers": [
            load_detector_configuration(settings.detector).model_name
        ],
        "sources": [source],
    }
    return export_bundle(
        settings.exports,
        case,
        reconstruction,
        incident,
        evidence,
        {
            "export_id": str(uuid5(operation_id, "evidence-bundle")),
            "export_template": template,
            "source_view_id": "fixed-camera-1",
            "review_revision": revision,
            "scene_revision": scene_revision,
            "marker_revision": marker_revision,
            "ocr_run": ocr_run,
        },
    )


def review(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Record a producer-native decision and re-export its immutable review overlay."""
    case, evidence = load_evidence(request, settings)
    fields = request.parameters
    for field in ("reconstruction_run", "incident_run", "review_revision"):
        require_identifier(fields[field], field)
    run = case / "analysis/reconstruction" / fields["reconstruction_run"]
    incident = case / "analysis/incident" / fields["incident_run"]
    saved_decision = journal.read("review-decision")
    if saved_decision is None:
        decision = ReviewDecision(
            target_kind=fields["target_kind"], target_id=fields["target_id"], action=fields["decision"], note=fields["reason"],
            modified_peak_time=fields["modified_peak_time"], modified_location=None, modified_outcome=fields["modified_outcome"],
            modified_contributing_track_ids=fields["modified_contributing_track_ids"], reviewer=fields["reviewer"], decided_at=datetime.now(UTC).isoformat(),
        )
        journal.save("review-decision", decision.model_dump(mode="json"))
    else:
        decision = ReviewDecision.model_validate(saved_decision)
    decisions = incident_review.with_decision(incident_review.load_review(incident, fields["review_revision"]).decisions, decision)
    candidates = [name for name in incident_review.review_revisions(incident) if incident_review.load_review(incident, name).decisions == decisions]
    if candidates:
        revision = candidates[-1]
    else:
        current = incident_review.review_revisions(incident)[-1]
        if current != fields["review_revision"]:
            raise ValueError("Producer review changed. Reload current evidence before saving a new decision.")
        revision = incident_review.save_review_revision(incident, decisions, fields["reviewer"]).name
    exported = export_case_bundle(settings, case, evidence, run, incident, revision, fields["scene_revision"], fields["marker_revision"], request.operation_id, fields.get("ocr_run"))
    return {
        "bundle": exported["bundle"],
        "review_revision": revision,
        "review_decisions": [item.model_dump(mode="json") for item in decisions],
    }


def crash_window(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Track only the seconds around a known crash with the crash-window detector and report identity across impact.

    parameters: crash_time_seconds (source time), crash_time_source ("officer" | "alert_model"), optional
    before_seconds / after_seconds (default 5 / 5). The ordinary tracking run is not changed.
    """
    if settings.crash_window_detector is None or settings.crash_window_tracker is None:
        raise ValueError("Crash-window tracking is not configured on this server.")
    case, evidence = load_evidence(request, settings)
    fields = request.parameters
    try:
        crash_time = float(fields["crash_time_seconds"])
        before, after = float(fields.get("before_seconds", 5.0)), float(fields.get("after_seconds", 5.0))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Give the crash time (crash_time_seconds) and optional window lengths as numbers of seconds.") from None
    if not all(math.isfinite(v) for v in (crash_time, before, after)):
        raise ValueError("Give the crash time (crash_time_seconds) and optional window lengths as numbers of seconds.")
    if fields.get("crash_time_source") not in ("officer", "alert_model"):
        raise ValueError("State where the crash time comes from: officer or alert_model.")
    if not (0 < before <= 30 and 0 < after <= 30):
        raise ValueError("The crash window must extend 0-30 s on each side.")
    if evidence.duration_seconds is not None and not 0 <= crash_time <= evidence.duration_seconds:
        raise ValueError("The crash time lies outside the uploaded clip.")
    run_id = "crash-window-" + request.operation_id.hex
    run = case / "analysis/tracks" / run_id
    detector_cfg, tracker_cfg = load_detector_configuration(settings.crash_window_detector), load_tracker_configuration(settings.crash_window_tracker)
    contact = ContactParameters(**json.loads(settings.crash_window_contact.read_bytes())) if settings.crash_window_contact else None
    if (run / "run_manifest.json").exists():
        manifest = json.loads((run / "run_manifest.json").read_bytes())
        if manifest["evidence_sha256"] != request.sha256 or manifest["crash_time_seconds"] != crash_time or manifest["kind"] != "crash_window" \
                or manifest["window_seconds"] != [crash_time - before, crash_time + after]:
            raise ValueError("The existing crash-window output belongs to different inputs.")
        if manifest["tracker_configuration"] != json.loads(json.dumps(asdict(tracker_cfg))) \
                or manifest["detector_configuration"]["weights_path"] != str(detector_cfg.weights_path) \
                or manifest["contact_parameters"] != (asdict(contact) if contact else None):
            raise ValueError("The existing crash-window output was made with a different server configuration. Start a new operation.")
        verify_hash(run / "tracks.jsonl", manifest["tracks_sha256"])
        verify_hash(run / "identity.json", manifest["identity_sha256"])
        counts = manifest["identity_counts"]
    else:
        result = run_crash_window(settings.cases, request.case_id, run_id, crash_time, before, after, detector_cfg, tracker_cfg, contact)
        counts = result.identity_counts
    identity = json.loads((run / "identity.json").read_bytes())
    return {"crash_window_run": run_id, "crash_time_seconds": crash_time, "crash_time_source": fields["crash_time_source"],
            "identity_counts": counts, "uncertain_identities": sorted(int(k) for k, v in identity["tracks"].items() if v["state"] in ("uncertain", "estimated"))}


def crash_alert(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Run the adopted P04-08 crash-alert model on the whole clip and return its collision_candidate proposals.

    No parameters. Proposals are for officer review only: never findings, never fault, never a confirmed crash.
    No proposal means the model found nothing to propose in the covered seconds, not that no crash happened.
    """
    if settings.crash_alert is None:
        raise ValueError("The crash-alert model is not configured on this server.")
    case, _evidence = load_evidence(request, settings)
    cfg = load_crash_alert_configuration(settings.crash_alert, settings.repository)
    run_id = "crash-alert-" + request.operation_id.hex
    run = case / "analysis/crash_alert" / run_id
    if (run / "run_manifest.json").exists():
        manifest = json.loads((run / "run_manifest.json").read_bytes())
        if manifest["evidence_sha256"] != request.sha256 or manifest["kind"] != "crash_alert":
            raise ValueError("The existing crash-alert output belongs to different inputs.")
        if manifest["configuration_sha256"] != cfg.sha256:
            raise ValueError("The existing crash-alert output was made with a different server configuration. Start a new operation.")
        for name in ("windows", "candidates", "proposals"):
            verify_hash(run / f"{name}.json{'l' if name == 'windows' else ''}", manifest[f"{name}_sha256"])
    else:
        run_crash_alert(settings.cases, request.case_id, run_id, cfg)
        manifest = json.loads((run / "run_manifest.json").read_bytes())
    proposals = json.loads((run / "proposals.json").read_bytes())["proposals"]
    return {"crash_alert_run": run_id, "producer": manifest["producer"], "covered_seconds": manifest["covered_seconds"],
            "windows": manifest["windows"], "stage1_candidates": manifest["stage1_candidates"],
            "proposals": [{k: p[k] for k in ("proposal_id", "event_type", "review_status", "source_time_seconds", "source_frame", "hot_box",
                                              "verifier_probability")} for p in proposals]}


def profile_calibration(settings: Settings, profile: Any, size: tuple[Any, Any]) -> dict[str, Any] | None:
    """Points of the reviewed manual calibration a profile was saved from, to pre-fill a reviewer's form (never applied).

    Found by its SHA-256 in the profile's source cases; None when the file is gone, changed, unreviewed or another size.
    """
    geometry = profile.geometry
    if geometry.source != "manual_calibration" or not geometry.calibration_sha256 or profile.review_state != "reviewed":
        return None
    for case_id in profile.source_cases:
        if not str(case_id).replace("-", "").isalnum():
            continue
        for path in sorted((settings.cases / str(case_id) / "analysis/calibration").glob("*/calibration.json")):
            if sha256_file(path) != geometry.calibration_sha256 or not (path.parent / "quality_review.json").exists():
                continue
            document = json.loads(path.read_bytes())
            if None not in size and (document["image_width"], document["image_height"]) != tuple(size):
                return None
            return {
                "source_case": str(case_id),
                "calibration_sha256": geometry.calibration_sha256,
                "mode": document["mode"],
                "world_unit": document["world_unit"],
                "validation_tolerance": document["validation_tolerance"],
                "control_points": document["control_points"],
                "validation_points": document["validation_points"],
                "features": [{key: feature[key] for key in ("feature_id", "name", "kind", "image_points")} for feature in document["features"]],
            }
    return None


def camera_profile(request: Request, settings: Settings, journal: OperationJournal) -> dict[str, Any]:
    """Look up a known camera profile for this upload, or save one from the case's reviewed calibration.

    parameters: action "lookup" | "save" | "auto_calibrate"; for save and auto_calibrate: camera_label, reviewer. A matched
    profile is offered, never applied: the reviewer confirms it like any calibration. auto_calibrate runs the validated
    P05-02b method on a long recording (at least 15 minutes) and saves its relative geometry as an unreviewed profile.
    """
    if settings.camera_profiles is None:
        raise ValueError("Camera profiles are not configured on this server.")
    case, evidence = load_evidence(request, settings)
    rate = None if evidence.frame_rate_numerator is None or evidence.frame_rate_denominator is None else FrameRate(evidence.frame_rate_numerator, evidence.frame_rate_denominator)
    video = settings.cases / evidence.preserved_relative_path
    count = evidence.decoded_frame_count
    frames = [read_frame_at(video, rate, int(k * (count - 1) / 24)).image for k in range(25)] if count > 1 else [read_frame_at(video, rate, 0).image]
    action = request.parameters.get("action")
    if action == "lookup":
        found, checks = find_profile(settings.camera_profiles, fingerprint_from_frames(frames))
        return {"profile": None if found is None else {"profile_id": found.profile_id, "revision": found.revision, "camera_label": found.camera_label,
                                                       "geometry": asdict(found.geometry), "review_state": found.review_state,
                                                       "calibration": profile_calibration(settings, found, (evidence.width, evidence.height))},
                "checks": checks, "applied": False}
    if action == "save":
        if request.calibration_revision is None:
            raise ValueError("Save a reviewed calibration before creating a camera profile from this case.")
        require_identifier(request.calibration_revision, "calibration revision")
        revision = case / "analysis/calibration" / request.calibration_revision
        document = json.loads((revision / "calibration.json").read_bytes())
        reviewed = (revision / "quality_review.json").exists()
        geometry = ProfileGeometry(source="manual_calibration", metric_claims_permitted=bool(document["metric_claims_permitted"]) and reviewed,
                                   calibration_sha256=sha256_file(revision / "calibration.json"),
                                   status_label="reviewed manual calibration" if reviewed else "manual calibration (not reviewed)")
        profile = create_profile(str(request.parameters["camera_label"]).strip()[:80] or "camera", frames, geometry, source_case=request.case_id)
        profile = replace(profile, review_state="reviewed" if reviewed else "unreviewed", notes=(f"created by {str(request.parameters.get('reviewer', '')).strip()[:80]}",))
        existing = settings.camera_profiles / profile.profile_id
        if existing.exists():
            return {"profile_id": profile.profile_id, "created": False, "reason": "a profile for this exact view already exists"}
        save_profile(settings.camera_profiles, profile)
        return {"profile_id": profile.profile_id, "revision": 1, "created": True, "review_state": profile.review_state}
    if action == "auto_calibrate":
        return auto_calibrate(request, settings, case, evidence, frames)
    raise ValueError("Choose a camera-profile action: lookup or save (or auto_calibrate for a recording of 15 minutes or more).")


AUTO_CALIBRATION_WEIGHTS_SHA256 = "f59b3d833e2ff32e194b5bb8e08d211dc7c5bdf144b90d2c8412c47ccfc83b36"   # the P05-02b validated YOLOv8n


def auto_calibrate(request: Request, settings: Settings, case: Path, evidence: EvidenceManifest, frames: list[Any]) -> dict[str, Any]:
    """P05-02b automatic relative calibration of a fixed camera from a long recording; offered as a profile, never applied."""
    assert settings.camera_profiles is not None
    if evidence.duration_seconds is None or evidence.duration_seconds < auto_calibration.SAMPLE_SECONDS:
        raise ValueError("Automatic calibration needs at least 15 minutes of recording from the fixed camera; "
                         "it was validated only on 15-minute highway recordings.")
    weights = settings.repository / "models/yolov8n.pt"
    if not weights.is_file() or sha256_file(weights) != AUTO_CALIBRATION_WEIGHTS_SHA256:
        raise ValueError("Automatic calibration is not configured on this server: the validated detector weights are missing.")
    folder = case / "analysis/auto-calibration" / ("auto-" + request.operation_id.hex)
    saved = folder / "result.json"
    if saved.exists():
        return dict(json.loads(saved.read_bytes()))
    extract_dir = folder / "extract"
    if extract_dir.exists():            # an interrupted earlier attempt of this same operation
        import shutil
        shutil.rmtree(extract_dir)
    folder.mkdir(parents=True, exist_ok=True)
    meta = auto_calibration.extract(settings.cases / evidence.preserved_relative_path, weights, extract_dir)
    found = auto_calibration.calibrate_extract(extract_dir)
    summary = {"status": found["status"], "relative_only": True, "metric_claims_permitted": False, "applied": False,
               "sampled_seconds": auto_calibration.SAMPLE_SECONDS, "frames_processed": meta["frames_processed"], "tracks": found["tracks"],
               "track_segments": found.get("track_segments"), "method": "P05-02b (Brno 16/18; intersections not validated)"}
    response: dict[str, Any] = {"auto_calibration": summary, "applied": False, "created": False}
    if found["status"] == "calibrated":
        summary.update({k: found[k] for k in ("vp1", "vp2", "focal_px", "principal_point", "vp2_source")})
        geometry = ProfileGeometry(source="auto_relative", metric_claims_permitted=False, vp1=tuple(found["vp1"]), vp2=tuple(found["vp2"]),
                                   focal_px=found["focal_px"], principal_point=tuple(found["principal_point"]),
                                   status_label=auto_calibration.STATUS_LABEL)
        label = str(request.parameters.get("camera_label", "")).strip()[:80] or "camera"
        profile = create_profile(label, frames, geometry, source_case=request.case_id)
        profile = replace(profile, review_state="unreviewed",
                          notes=(f"automatic calibration requested by {str(request.parameters.get('reviewer', '')).strip()[:80]}",))
        if (settings.camera_profiles / profile.profile_id).exists():
            response.update({"profile_id": profile.profile_id, "reason": "a profile for this exact view already exists"})
        else:
            save_profile(settings.camera_profiles, profile)
            response.update({"profile_id": profile.profile_id, "revision": 1, "created": True, "review_state": "unreviewed"})
    saved.write_text(json.dumps(response, indent=1))
    return response


def verify_run(path: Path, expected: dict[str, str]) -> None:
    manifest = json.loads((path / "manifest.json").read_bytes())
    if any(manifest[name] != value for name, value in expected.items()):
        raise ValueError(f"Saved run inputs do not match this operation: {path.name}.")
    for artifact in manifest["artifacts"]:
        child = path / artifact["filename"]
        if child.is_symlink() or not child.resolve(strict=True).is_relative_to(path.resolve()):
            raise ValueError("Saved run contains an unsafe artifact path.")
        verify_hash(child, artifact["sha256"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("track", "calibrate", "build", "review", "crash_window", "camera_profile", "crash_alert"))
    arguments = parser.parse_args()
    request = Request.model_validate_json(sys.stdin.read(64 * 1024))
    settings = settings_from_env()
    journal = OperationJournal(settings.cases.parent / "operation-receipts" / request.case_id / request.operation_id.hex)
    configured = [settings.detector,settings.tracker,settings.movement,settings.incident,settings.image_incident,settings.ocr]
    configured += [p for p in (settings.crash_window_detector, settings.crash_window_tracker, settings.crash_window_contact, settings.crash_alert) if p is not None]
    intent = {"operation":arguments.operation,"request":request.model_dump(mode="json"),"implementation":implementation_fingerprint(settings.repository),"configurations":{str(path.relative_to(settings.repository)):sha256_file(path) for path in configured}}
    operations = {"track":track, "calibrate":calibrate, "build":build, "review":review, "crash_window":crash_window, "camera_profile":camera_profile, "crash_alert":crash_alert}
    with journal.lock(intent), redirect_stdout(sys.stderr):
        result = operations[arguments.operation](request, settings, journal)
        journal.save("completed", result)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
