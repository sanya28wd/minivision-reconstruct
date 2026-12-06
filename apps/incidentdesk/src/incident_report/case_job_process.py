"""Execute one fenced job in a disposable process; the queue supervisor owns its lifetime."""

from __future__ import annotations

import argparse
import json
import logging
import os
import uuid
from pathlib import Path

import psycopg

from incident_report.agreement import AgreementSettings
from incident_report.ai import AIConnection, AIConnectionError, ReplayAIConnection
from incident_report.ai.dense import DensePassAIConnection, DenseSettings
from incident_report.ai.gemini import (
    OVERVIEW_PROMPT_VERSIONS,
    GeminiAIConnection,
    GeminiSettings,
    PublicResearchVideo,
)
from incident_report.ai.google_video import GoogleVideoTransport
from incident_report.case_evidence import import_case_evidence
from incident_report.case_jobs import KEEPS_STAGE, CaseJob, JobCancelled, JobLeaseLost, JobQueue, JobStatus
from incident_report.case_runner import PipelineError, configured_runner
from incident_report.cases import CaseConflict, CaseMissing, CaseStage, CaseStore, PipelineResult
from incident_report.config import ConfigError, Environment, ProcessingSettings, Settings
from incident_report.domain import Attribution, InvalidIncident, Origin, RunStatus
from incident_report.entry import analyse_incident
from incident_report.intake import configured_store
from incident_report.intake_limits import IntakeLimits
from incident_report.runlog import RunLog
from incident_report.storage import StorageError

logger = logging.getLogger(__name__)


def execute_analysis(queue: JobQueue, job: CaseJob) -> None:
    settings = Settings.from_env()
    log = RunLog(queue.database_url)
    existing = log.get(job.case_snapshot.report_run_id)
    if existing.status is RunStatus.SUCCEEDED:
        return
    mode = os.environ.get("INCIDENTDESK_AI_MODE", "replay")
    transport: GoogleVideoTransport | None = None
    ai: AIConnection
    dense: DensePassAIConnection | None = None
    prompt_version = str(job.parameters["prompt_version"])
    if mode == "replay":
        ai = ReplayAIConnection(settings.recordings_dir)
    elif mode == PUBLIC_RESEARCH_LIVE:
        # Dev only, and only for recordings listed as public research clips. Real or NDA footage stays
        # blocked here: it needs the reviewed Vertex zero-retention integration.
        if settings.environment is not Environment.DEV:
            raise AIConnectionError("Public-research live analysis runs in the dev environment only.")
        video = PublicResearchVideo(public_research_clip(job.case_snapshot.source_view.sha256), True)
        prompt_version = os.environ.get("INCIDENTDESK_LIVE_PROMPT_VERSION", "").strip()
        if prompt_version not in OVERVIEW_PROMPT_VERSIONS:
            raise AIConnectionError(
                "Set INCIDENTDESK_LIVE_PROMPT_VERSION to an overview prompt version (overview-1 to overview-11)."
            )
        try:
            overview = GeminiSettings.from_env()
            transport = GoogleVideoTransport.from_env(overview)
            ai = GeminiAIConnection(overview, video, transport=transport)
            if os.environ.get("INCIDENTDESK_LIVE_DENSE", "true").strip().lower() != "false":
                dense = DensePassAIConnection(DenseSettings.from_env(), video, transport=transport)
        except ConfigError as exc:
            if transport is not None:
                transport.close()
            raise AIConnectionError(f"Live analysis is not configured: {exc}") from None
    else:
        raise AIConnectionError(
            "No approved live private-footage transport is configured. Configure the reviewed Vertex integration before enabling live analysis."
        )
    queue.phase(job, "Independent video analysis")
    try:
        analyse_incident(
            (job.case_snapshot.source_view,),
            Origin.APP,
            prompt_version=prompt_version,
            ai=ai,
            dense_ai=dense,
            run_log=log,
            evidence=configured_store(),
            limits=IntakeLimits.from_env(),
            attribution=Attribution.model_validate(job.parameters["attribution"]),
            request_id=uuid.UUID(str(job.parameters["request_id"])),
            run_id=job.case_snapshot.report_run_id,
            processing_settings=ProcessingSettings.from_env(),
            agreement_settings=AgreementSettings(n_runs=1),
        )
    finally:
        if transport is not None:
            transport.close()


PUBLIC_RESEARCH_LIVE = "public-research-live"


def public_research_clip(sha256: str) -> Path:
    """The local public research file with this fingerprint, from the owner-built manifest; anything else is refused."""
    location = os.environ.get("INCIDENTDESK_PUBLIC_RESEARCH_MANIFEST", "").strip()
    if not location:
        raise AIConnectionError("Set INCIDENTDESK_PUBLIC_RESEARCH_MANIFEST to the public research clip manifest.")
    try:
        manifest = json.loads(Path(location).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AIConnectionError("The public research clip manifest cannot be read.") from None
    if not isinstance(manifest, dict) or manifest.get("format") != "incidentdesk.public-research-clips/1":
        raise AIConnectionError("The public research clip manifest has an unknown format.")
    clips = manifest.get("clips")
    path = clips.get(sha256) if isinstance(clips, dict) else None
    if not isinstance(path, str):
        raise AIConnectionError(
            "This recording is not a listed public research clip. Live analysis of real or NDA footage "
            "needs the reviewed Vertex zero-retention integration."
        )
    return Path(path)


def execute_pipeline(queue: JobQueue, job: CaseJob) -> tuple[PipelineResult, CaseStage]:
    messages = {
        "track": "Detecting and tracking source frames",
        "calibrate": "Validating calibration and measurement provenance",
        "build": "Building projection, movement and incident proposals",
        "review": "Saving proposal review and evidence export",
        "crash_window": "Tracking the seconds around the crash with the crash-window detector",
        "camera_profile": "Comparing this camera view with saved camera profiles",
        "crash_alert": "Scanning the whole clip with the alert model and checking each alert against tracks",
    }
    parameters = worker_parameters(job)
    automatic = job.operation == "camera_profile" and parameters.get("action") == "auto_calibrate"
    queue.phase(
        job, "Calibrating this camera automatically from the first 15 minutes" if automatic else messages[job.operation]
    )
    response = configured_runner().run(job.operation, job.case_snapshot, parameters, job.job_id)
    snapshot = job.case_snapshot.result
    if job.operation == "crash_window":
        changes: dict[str, object] = {"crash_window": response}
    elif job.operation == "camera_profile":
        changes = {"camera_profile": {"action": parameters["action"], **response}}
    elif job.operation == "crash_alert":
        changes = {"crash_alert": response}
    else:
        changes = response
    result = PipelineResult.model_validate({**snapshot.model_dump(mode="json"), **changes})
    if result.bundle is not None and job.operation in {"build", "review"}:
        queue.phase(job, "Verifying evidence export provenance")
        result = import_case_evidence(queue.database_url, job.case_snapshot, result, str(job.parameters["reviewer"]))
    if job.operation in KEEPS_STAGE:
        return result, job.case_snapshot.stage
    stages = {
        "track": CaseStage.REVIEW,
        "calibrate": CaseStage.STALE,
        "build": CaseStage.READY,
        "review": CaseStage.READY,
    }
    return result, stages[job.operation]


def worker_parameters(job: CaseJob) -> dict[str, object]:
    """Only the fields the worker operation reads; build also receives the case's recorded crash time."""
    fields = job.parameters
    if job.operation == "crash_window":
        return {
            "crash_time_seconds": float(fields["crash_time_seconds"]),
            "crash_time_source": str(fields["crash_time_source"]),
            "before_seconds": float(fields.get("before_seconds", 5.0)),
            "after_seconds": float(fields.get("after_seconds", 5.0)),
        }
    if job.operation == "crash_alert":
        return {}  # the adopted configuration is fixed on the server; nothing from the form reaches the worker
    if job.operation == "camera_profile":
        action = str(fields["action"])
        return (
            {"action": action, "camera_label": str(fields.get("camera_label", "")), "reviewer": str(fields["reviewer"])}
            if action in {"save", "auto_calibrate"}
            else {"action": action}
        )
    if job.operation == "build" and job.case_snapshot.result.crash_window is not None:
        window = job.case_snapshot.result.crash_window
        return {
            **fields,
            "crash_time_seconds": window["crash_time_seconds"],
            "crash_time_source": window["crash_time_source"],
        }
    return dict(fields)


def queue_camera_lookup(queue: JobQueue, job: CaseJob) -> None:
    """After tracking, look for a known camera automatically when the server keeps camera profiles.

    Set INCIDENTDESK_AUTO_CAMERA_LOOKUP=1 only where the reconstruction worker has INCIDENTDESK_CAMERA_PROFILES_ROOT.
    A match is only offered on the calibration tab; a reviewer action already queued takes precedence.
    """
    if os.environ.get("INCIDENTDESK_AUTO_CAMERA_LOOKUP") != "1":
        return
    try:
        case = CaseStore(queue.database_url).get(job.case_id, job.case_snapshot.link_id)
        queue.enqueue(
            case, "camera_profile", {"action": "lookup"}, "worker", "Automatic known-camera lookup after tracking."
        )
    except (CaseConflict, CaseMissing) as exc:
        logger.info("Automatic camera lookup skipped: %s", exc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=uuid.UUID, required=True)
    parser.add_argument("--lease-owner", type=uuid.UUID, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    queue = JobQueue(os.environ["DATABASE_URL"])
    job = queue.get(args.job)
    if job.lease_owner != args.lease_owner or job.status is not JobStatus.RUNNING:
        raise JobLeaseLost("This process does not own the current job lease.")
    try:
        if job.operation == "analyse":
            execute_analysis(queue, job)
            result, stage = job.case_snapshot.result, job.case_snapshot.stage
        else:
            result, stage = execute_pipeline(queue, job)
        queue.complete(job, result, stage)
        if job.operation == "track":
            queue_camera_lookup(queue, job)
    except JobCancelled as exc:
        queue.fail(job, str(exc), JobStatus.CANCELLED)
    except (
        PipelineError,
        AIConnectionError,
        InvalidIncident,
        StorageError,
        ValueError,
        KeyError,
        OSError,
        psycopg.Error,
    ) as exc:
        logger.exception("Case job failed", extra={"job_id": str(job.job_id), "operation": job.operation})
        if job.operation == "analyse":
            log = RunLog(queue.database_url)
            run = log.get(job.case_snapshot.report_run_id)
            if run.status is RunStatus.PROCESSING:
                log.record(run.model_copy(update={"status": RunStatus.FAILED, "error": str(exc), "current_step": None}))
        queue.fail(job, str(exc), JobStatus.FAILED)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
