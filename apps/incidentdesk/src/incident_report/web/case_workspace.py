"""One-upload case journey, with owned evidence, explicit review gates and independent analysis."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
import secrets
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from incident_report.ai import AIConnection
from incident_report.case_brief import VisualNote, bound_video_report, build_case_brief, reconstruction_results
from incident_report.case_incident import incident_description
from incident_report.case_jobs import JobQueue
from incident_report.case_replay import ReplayActions
from incident_report.case_temporal import temporal_evidence
from incident_report.case_video_report import saved_report_record
from incident_report.cases import CaseConflict, CaseMissing, CaseRecord, CaseStage, CaseStore
from incident_report.domain import Attribution, InvalidIncident, Origin, Role, Run, RunStatus, View
from incident_report.evidence_import.models import ImportDecision
from incident_report.evidence_import.persistence import load_import
from incident_report.hashing import incident_input_hash
from incident_report.intake import receive_view
from incident_report.intake_limits import IntakeLimits
from incident_report.reconstruction.config import ReconstructionSettings
from incident_report.reconstruction.cross_check import compare_view
from incident_report.reconstruction.mapping import mapping_history
from incident_report.reconstruction.native_client import ToolsUnavailable, ToolsWorker
from incident_report.reconstruction.store import Workspace
from incident_report.release_check import case_readiness, readiness_document
from incident_report.runlog import RunLog
from incident_report.storage import EvidenceStore, StorageError
from incident_report.web.access import _check_origin, _contains_disallowed_control_chars, _csrf_token
from incident_report.web.body_limit import BodyTooLargeError, read_limited_body
from incident_report.web.case_exports import case_archive
from incident_report.web.case_replay import install_case_replay
from incident_report.web.native_tools import track_action
from incident_report.web.review import VideoResponse
from incident_report.web.templating import TEMPLATES_DIR, build_environment
from incident_report.web.uploads import staged_form

logger = logging.getLogger(__name__)


def print_stylesheet() -> str:
    content = (TEMPLATES_DIR.parent / "static/css/case-print.css").read_bytes()
    content += (TEMPLATES_DIR.parent / "static/css/officer-report.css").read_bytes()
    return "data:text/css;base64," + base64.b64encode(content).decode("ascii")


def initial_replay_frame(case: CaseRecord) -> int:
    """Open a source-bound visual briefing near its central event; explicit source-frame links take precedence."""
    notes = tuple(
        VisualNote.model_validate(row)
        for row in case.result.observations
        if row.get("kind") == "visual_review" and row.get("category") == "event"
    )
    if not notes:
        return 0
    note = notes[len(notes) // 2]
    if note.source_video_sha256 != case.source_view.sha256 or not 0 <= note.source_frame < case.result.frame_count:
        raise ValueError("The visual briefing's replay frame does not belong to this recording.")
    return note.source_frame


def saved_analysis(log: RunLog, case: CaseRecord) -> Run | None:
    try:
        return log.get(case.report_run_id)
    except KeyError:
        return None


def case_comparisons(log: RunLog, case: CaseRecord, analysis: Run | None) -> tuple[dict[str, Any], ...]:
    report = bound_video_report(case, analysis)
    if report is None or report.facts is None or case.result.import_id is None:
        return ()
    with psycopg.connect(log.database_url) as conn:
        decision = load_import(case.result.import_id, conn)
        if not isinstance(decision, ImportDecision) or decision.envelope is None:
            raise ValueError("The selected reconstruction import is unavailable for comparison.")
        mappings = mapping_history(Workspace(conn, ReconstructionSettings.from_env()), case.report_run_id)
        current = {
            m.track_ref: m.party_code
            for m in mappings
            if not m.stale and m.import_id == case.result.import_id and m.action == "map" and m.party_code is not None
        }
        source = next(s for s in decision.envelope.sources if s.original_video_sha256 == case.source_view.sha256)
        return tuple(
            asdict(row)
            for row in compare_view(decision, source.view_id, case.source_view.sha256, report.facts, current)
        )


def evidence_snapshot(
    case: CaseRecord,
    analysis: Run | None,
    reviewer: str,
    note: str,
    comparisons: tuple[dict[str, Any], ...],
    attribution: Attribution | None,
    request_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Freeze the reviewed evidence version without promoting proposals into legal findings."""
    report = bound_video_report(case, analysis)
    temporal = temporal_evidence(case)
    return {
        "format": "incidentdesk.case/1",
        "case_id": str(case.case_id),
        "title": case.title,
        "revision": case.revision,
        "approved_at": datetime.now(UTC).isoformat(),
        "reviewer": reviewer,
        "review_note": note,
        "approval_session_id": str(attribution.session_id) if attribution else None,
        "approval_request_id": str(request_id) if request_id else None,
        "source": case.source_view.model_dump(mode="json"),
        "reconstruction": case.result.model_dump(mode="json"),
        "analysis_status": "available"
        if report is not None
        else analysis.status.value
        if analysis is not None
        else "unavailable",
        "video_facts": report.facts.model_dump(mode="json")
        if report is not None and report.facts is not None
        else None,
        "video_report": report.model_dump(mode="json") if report is not None else None,
        "officer_report": build_case_brief(case, analysis, comparisons).model_dump(mode="json"),
        "temporal_accident_evidence": temporal.model_dump(mode="json") if temporal is not None else None,
        "comparisons": comparisons,
        "limitations": [
            "Fixed-camera reconstruction; road-plane projection depends on reviewed calibration.",
            "Event and contribution outputs are evidence-supported proposals; approval records reviewer assessment, not legal fault.",
            "Speed and acceleration are not derived from video. Occlusion, tracking gaps and uncertainty remain part of the evidence.",
        ],
    }


def install_case_workspace(
    app: FastAPI, log: RunLog, evidence: EvidenceStore | None, ai: AIConnection, prompt_version: str
) -> None:
    store = CaseStore(log.database_url)
    jobs = JobQueue(log.database_url)
    templates = Jinja2Templates(env=build_environment())
    limits = IntakeLimits.from_env()

    def owned(request: Request, case_id: uuid.UUID) -> CaseRecord:
        attribution = request.state.attribution
        if attribution is None:
            raise HTTPException(403, "Open your access link before using the case workspace.")
        try:
            case = store.get(case_id, attribution.link_id)
        except CaseMissing as exc:
            raise HTTPException(404, str(exc)) from exc
        request.state.run_id = case.report_run_id
        return case

    async def review_fields(request: Request) -> dict[str, str]:
        if not _check_origin(request):
            raise HTTPException(403, "Cross-origin submission refused.")
        try:
            await read_limited_body(request, max_bytes=64 * 1024)
        except BodyTooLargeError as exc:
            raise HTTPException(413, "Review form exceeds the 64 KiB limit.") from exc
        form = await request.form(max_part_size=64 * 1024)
        fields = {key: value for key, value in form.items() if isinstance(value, str)}
        if not secrets.compare_digest(fields.get("csrf_token", ""), _csrf_token(request)):
            raise HTTPException(403, "Invalid CSRF token. Reload the case before submitting.")
        reviewer, reason = fields.get("reviewer", "").strip(), fields.get("reason", "").strip()
        if not 1 <= len(reviewer) <= 120 or not 1 <= len(reason) <= 2000:
            raise HTTPException(422, "Enter a reviewer name of 1–120 characters and a reason of 1–2000 characters.")
        if _contains_disallowed_control_chars(reviewer, allow_newlines=False) or _contains_disallowed_control_chars(
            reason, allow_newlines=True
        ):
            raise HTTPException(422, "Reviewer fields contain unsupported control characters.")
        return fields

    async def submitted(request: Request, case: CaseRecord) -> dict[str, str]:
        fields = await review_fields(request)
        if fields.get("revision") != str(case.revision) or case.busy:
            raise HTTPException(409, "This case changed or is processing. Refresh before continuing.")
        return fields

    install_case_replay(app, store, owned, review_fields)

    @app.get("/cases")
    def case_list(request: Request) -> Response:
        cases = store.list(request.state.attribution.link_id)
        counts = {
            "total": len(cases),
            "review": sum(c.stage in {CaseStage.REVIEW, CaseStage.STALE, CaseStage.PACKAGE_PENDING} for c in cases),
            "ready": sum(c.stage is CaseStage.READY for c in cases),
            "processing": sum(c.busy for c in cases),
        }
        return templates.TemplateResponse(
            request,
            "case_list.html",
            {
                "cases": cases,
                "counts": counts,
                "active_nav": "cases",
                "real_cases": tuple(
                    c
                    for c in cases
                    if c.source_view.acquisition_method == "ACCIDENT research benchmark · development split"
                    and any(row.get("kind") == "visual_review" for row in c.result.observations)
                )[:3],
            },
        )

    @app.get("/cases/new")
    def new_case(request: Request) -> Response:
        return templates.TemplateResponse(
            request,
            "case_new.html",
            {
                "csrf_token": _csrf_token(request),
                "active_nav": "new",
                "max_upload_mb": limits.max_upload_bytes // (1024 * 1024),
            },
        )

    @app.post("/cases")
    async def create_case(request: Request) -> Response:
        if evidence is None:
            raise HTTPException(503, "Configure local evidence storage before creating a case.")
        if not _check_origin(request):
            raise HTTPException(403, "Cross-origin submission refused.")
        attribution = request.state.attribution
        case_id, report_id = uuid.uuid4(), uuid.uuid4()
        try:
            async with staged_form(request, evidence, limits) as form:
                if not secrets.compare_digest(str(form.get("csrf_token", "")), _csrf_token(request)):
                    raise HTTPException(403, "Invalid CSRF token. Reload the upload page.")
                files = form.getlist("video")
                if len(files) != 1 or not isinstance(files[0], UploadFile):
                    raise InvalidIncident("Choose one fixed-camera CCTV video for this case.")
                upload = files[0]
                filename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
                title = str(form.get("title", "")).strip()
                if not filename or len(filename) > 200 or not 1 <= len(title) <= 120:
                    raise InvalidIncident(
                        "Enter a case title of 1–120 characters and choose a video with a shorter filename."
                    )
                if any(
                    _contains_disallowed_control_chars(value, allow_newlines=False)
                    for value in (filename, title, str(form.get("camera_label", "")))
                ):
                    raise InvalidIncident("Case details contain unsupported control characters.")
                if form.get("camera_type") != "fixed":
                    raise InvalidIncident("This reconstruction workflow supports fixed-camera CCTV only.")
                view = receive_view(
                    View(
                        upload.file,
                        filename,
                        Role.EXTERIOR,
                        str(form.get("camera_label", "")).strip()[:120] or None,
                        "fixed-camera CCTV",
                        None,
                    ),
                    evidence,
                    session_id=str(attribution.session_id),
                    limits=limits,
                    record=lambda accepted: log.record_intake_view(report_id, 0, accepted),
                )
                if view.validation_error:
                    raise InvalidIncident(view.validation_error)
                log.record_upload_audit(
                    run_id=report_id,
                    view_number=0,
                    view=view,
                    attribution=attribution,
                    request_id=request.state.request_id,
                )
                log.record(
                    Run(
                        run_id=report_id,
                        origin=Origin.APP,
                        created_at=datetime.now(UTC),
                        input_hash=incident_input_hash(((view.role, view.sha256),)),
                        report=None,
                        status=RunStatus.PROCESSING,
                        total_latency_ms=0.0,
                        current_step="overview",
                        attribution=attribution,
                        request_id=request.state.request_id,
                    )
                )
                case = store.create(case_id, attribution.link_id, title, view, report_id)
                jobs.enqueue(case, "track", {}, str(attribution.session_id), "Local detection and tracking queued.")
                jobs.enqueue(
                    case,
                    "analyse",
                    {
                        "prompt_version": prompt_version,
                        "attribution": attribution.model_dump(mode="json"),
                        "request_id": str(request.state.request_id),
                    },
                    str(attribution.session_id),
                    "Independent analysis queued.",
                )
        except InvalidIncident as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    @app.get("/cases/{case_id}")
    def show_case(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        tab = request.query_params.get("tab", "overview")
        try:
            first_frame = initial_replay_frame(case) if tab == "reconstruction" else 0
            frame = int(request.query_params.get("frame", str(first_frame)))
        except ValueError as exc:
            raise HTTPException(422, "Choose a numeric source frame.") from exc
        if tab not in {"overview", "tracks", "calibration", "reconstruction", "quality", "report", "history"}:
            raise HTTPException(404, "Case section not found.")
        data: dict[str, Any] | None = None
        tools_error: str | None = None
        if tab == "tracks" and case.result.tracking_run is not None:
            if not 0 <= frame < case.result.frame_count:
                raise HTTPException(422, "Choose a frame inside the clip.")
            try:
                data = ToolsWorker().json(f"/cases/{case.producer_id}/tracks/{case.result.tracking_run}?frame={frame}")
            except ToolsUnavailable as exc:
                tools_error = str(exc)
        if (
            tab == "reconstruction"
            and case.result.reconstruction_run is not None
            and not 0 <= frame < case.result.frame_count
        ):
            raise HTTPException(422, "Select a reconstruction source frame inside the clip.")
        if request.query_params.get("track") and not request.query_params["track"].isdigit():
            raise HTTPException(422, "Select a numeric track identifier.")
        analysis = saved_analysis(log, case)
        approvals = store.approvals(case)
        preview = evidence_snapshot(case, analysis, "", "", case_comparisons(log, case, analysis), None, None)
        offered = offered_calibration(case) if request.query_params.get("use_profile") == "1" else None
        form_calibration = offered or case.result.calibration
        road_features = tuple(
            {
                "feature_id": feature["feature_id"],
                "name": feature["name"],
                "kind": feature["kind"],
                "points": "\n".join(f"{x},{y}" for x, y in feature["image_points"]),
            }
            for feature in (form_calibration or {}).get("features", [])
        )
        return templates.TemplateResponse(
            request,
            "case_detail.html",
            {
                "case": case,
                "active_tab": tab,
                "active_nav": "cases",
                "analysis": analysis,
                "history": store.history(case),
                "jobs": jobs.list(case),
                "pending_replay": ReplayActions(log.database_url).current(case),
                "worker_available": jobs.worker_available(30),
                "approvals": approvals,
                "preview": preview,
                "recon_results": reconstruction_results(case),
                "incident_description": incident_description(case),
                "temporal_evidence": temporal_evidence(case),
                "csrf_token": _csrf_token(request),
                "frame": frame,
                "track_data": data,
                "tools_error": tools_error,
                "action_id": str(uuid.uuid4()),
                "road_features": road_features,
                "form_calibration": form_calibration,
                "offered_calibration": offered,
            },
        )

    @app.get("/cases/{case_id}/status")
    def case_status(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        analysis = saved_analysis(log, case)
        return JSONResponse(
            {
                "revision": case.revision,
                "stage": case.stage.value,
                "busy": case.busy,
                "analysis": analysis.status.value if analysis else "unavailable",
                "jobs": [
                    {"job_id": str(j.job_id), "status": j.status, "phase": j.phase, "attempts": j.attempts}
                    for j in jobs.list(case)
                ],
            }
        )

    @app.get("/cases/{case_id}/readiness")
    def download_readiness(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        document = readiness_document(case, case_readiness(case))
        return JSONResponse(
            document, headers={"Content-Disposition": f'attachment; filename="case-{case_id.hex[:8]}-readiness.json"'}
        )

    @app.get("/cases/{case_id}/frame")
    def case_frame(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        try:
            frame = int(request.query_params.get("frame", "0"))
        except ValueError as exc:
            raise HTTPException(422, "Choose a numeric source frame.") from exc
        if case.result.tracking_run is None or not 0 <= frame < case.result.frame_count:
            raise HTTPException(422, "A completed tracking run and valid source frame are required.")
        try:
            content, mime, status, _headers = ToolsWorker().exchange(
                f"/cases/{case.producer_id}/tracks/{case.result.tracking_run}/frame?frame={frame}"
            )
        except ToolsUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        return Response(content, media_type=mime, status_code=status)

    @app.get("/cases/{case_id}/video")
    def case_video(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        if evidence is None:
            raise HTTPException(503, "Evidence storage is unavailable.")
        try:
            stream = evidence.get(case.source_view.sha256)
        except StorageError as exc:
            raise HTTPException(404, "Original evidence is missing.") from exc
        size = stream.seek(0, 2)
        start, end = 0, size - 1
        requested = request.headers.get("range")
        if requested:
            match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", requested)
            if match is None or not any(match.groups()):
                stream.close()
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            first, last = match.groups()
            start = int(first) if first else max(0, size - int(last))
            end = min(int(last), size - 1) if first and last else size - 1
        if not 0 <= start <= end < size:
            stream.close()
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        stream.seek(start)
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1)}
        if requested:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return VideoResponse(
            stream,
            end - start + 1,
            status_code=206 if requested else 200,
            media_type=case.source_view.mime_type or "application/octet-stream",
            headers=headers,
        )

    @app.post("/cases/{case_id}/tracks")
    async def save_tracks(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        if case.result.tracking_run is None:
            raise HTTPException(409, "Wait for tracking to finish.")
        try:
            body = track_action(fields)
            operation = store.begin(case, CaseStage.REVIEW, fields["reviewer"], fields["reason"])
            try:
                await run_in_threadpool(
                    ToolsWorker().json, f"/cases/{case.producer_id}/tracks/{case.result.tracking_run}", body
                )
            except ToolsUnavailable as exc:
                store.finish(case.case_id, operation, CaseStage.FAILED, case.result, str(exc))
                raise
            store.finish(
                case.case_id,
                operation,
                CaseStage.STALE if case.result.reconstruction_run else CaseStage.REVIEW,
                case.result,
                None,
            )
        except (ValueError, ToolsUnavailable) as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=tracks&frame={fields.get('frame_number', '0')}", status_code=303)

    @app.post("/cases/{case_id}/process")
    async def process_case(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        if case.result.tracking_run is not None:
            raise HTTPException(409, "This case already has tracks. Review or correct its current run.")
        try:
            jobs.enqueue(case, "track", {}, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}", status_code=303)

    @app.post("/cases/{case_id}/calibration")
    async def save_calibration(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        if case.result.tracking_run is None:
            raise HTTPException(409, "Wait for tracking before calibrating.")
        try:
            features = json.loads(fields.get("features", "[]"))
            if not isinstance(features, list):
                raise ValueError("Road features must be a JSON list.")
            parameters = {**fields, "features": features}
            jobs.enqueue(case, "calibrate", parameters, fields["reviewer"], fields["reason"])
        except (ValueError, CaseConflict) as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=calibration", status_code=303)

    @app.post("/cases/{case_id}/build")
    async def build_case(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        if case.result.tracking_run is None or case.result.calibration_revision is None:
            raise HTTPException(409, "Review tracks and save calibration before reconstruction.")
        if fields.get("tracks_reviewed") != "yes":
            raise HTTPException(422, "Confirm that you inspected the tracks before building.")
        try:
            jobs.enqueue(case, "build", fields, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=reconstruction", status_code=303)

    @app.post("/cases/{case_id}/crash-window")
    async def crash_window(request: Request, case_id: uuid.UUID) -> Response:
        """Track the seconds around an officer-given crash time with the crash-window detector (an added run)."""
        case = owned(request, case_id)
        fields = await submitted(request, case)
        try:
            if fields.get("crash_time_source") == "alert_model":
                fields = {**fields, "crash_time_seconds": str(alert_model_crash_time(case))}
            parameters = crash_window_parameters(fields, case.result.duration_seconds)
            jobs.enqueue(case, "crash_window", {**fields, **parameters}, fields["reviewer"], fields["reason"])
        except (ValueError, CaseConflict) as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=reconstruction", status_code=303)

    @app.post("/cases/{case_id}/crash-alert")
    async def crash_alert(request: Request, case_id: uuid.UUID) -> Response:
        """Scan the whole clip with the adopted alert model and its track check (an added run, never applied).

        The configuration is fixed on the server; the result is collision_candidate proposals for officer review only.
        """
        case = owned(request, case_id)
        fields = await submitted(request, case)
        try:
            jobs.enqueue(case, "crash_alert", {"reviewer": fields["reviewer"]}, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=reconstruction", status_code=303)

    @app.post("/cases/{case_id}/camera-profile")
    async def camera_profile(request: Request, case_id: uuid.UUID) -> Response:
        """Look up a saved profile for this camera view (offered, never applied), save one from a reviewed calibration,
        or calibrate the camera automatically from a long recording (relative geometry, saved unreviewed, never applied)."""
        case = owned(request, case_id)
        fields = await submitted(request, case)
        action = fields.get("action", "")
        if action not in {"lookup", "save", "auto_calibrate"}:
            raise HTTPException(422, "Choose to look up, save or automatically calibrate a camera profile.")
        if action in {"save", "auto_calibrate"}:
            label = fields.get("camera_label", "").strip()
            if not 1 <= len(label) <= 80 or _contains_disallowed_control_chars(label, allow_newlines=False):
                raise HTTPException(422, "Enter a camera label of 1–80 characters.")
        if action == "save" and (case.result.calibration_revision is None or case.result.calibration_review is None):
            raise HTTPException(409, "Save a reviewed calibration before creating a camera profile.")
        if action == "auto_calibrate" and (
            case.result.duration_seconds is None or case.result.duration_seconds < AUTO_CALIBRATION_MIN_SECONDS
        ):
            raise HTTPException(
                422, "Automatic calibration needs at least 15 minutes of recording from the fixed camera."
            )
        try:
            jobs.enqueue(case, "camera_profile", fields, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=calibration", status_code=303)

    @app.post("/cases/{case_id}/review")
    async def review_proposal(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        if (
            case.stage is not CaseStage.READY
            or case.result.reconstruction_run is None
            or case.result.incident_run is None
        ):
            raise HTTPException(409, "Build the current reconstruction before reviewing its proposals.")
        try:
            parameters = {
                **fields,
                "reconstruction_run": case.result.reconstruction_run,
                "incident_run": case.result.incident_run,
                "review_revision": case.result.review_revision,
                "scene_revision": case.result.scene_revision,
                "marker_revision": case.result.marker_revision,
                "ocr_run": case.result.ocr.run_id if case.result.ocr is not None else None,
                "modified_peak_time": float(fields["modified_peak_time"]) if fields.get("modified_peak_time") else None,
                "modified_outcome": fields.get("modified_outcome") or None,
                "modified_contributing_track_ids": json.loads(fields["modified_contributing_track_ids"])
                if fields.get("modified_contributing_track_ids")
                else None,
            }
            jobs.enqueue(case, "review", parameters, fields["reviewer"], fields["reason"])
        except (ValueError, CaseConflict) as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=reconstruction", status_code=303)

    @app.post("/cases/{case_id}/jobs/{job_id}/cancel")
    async def cancel_job(request: Request, case_id: uuid.UUID, job_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await review_fields(request)
        if fields.get("revision") != str(case.revision):
            raise HTTPException(409, "The case changed. Reload before cancelling.")
        try:
            jobs.cancel(case, job_id, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=history", status_code=303)

    @app.post("/cases/{case_id}/jobs/{job_id}/retry")
    async def retry_job(request: Request, case_id: uuid.UUID, job_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        try:
            jobs.retry(case, job_id, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=history", status_code=303)

    @app.get("/cases/{case_id}/report/print")
    def print_draft(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        analysis = saved_analysis(log, case)
        snapshot = evidence_snapshot(case, analysis, "", "", case_comparisons(log, case, analysis), None, None)
        request.state.embedded_print = True
        return templates.TemplateResponse(
            request,
            "case_print.html",
            {
                "snapshot": snapshot,
                "version": "DRAFT",
                "print_view": True,
                "print_styles": print_stylesheet(),
            },
        )

    @app.post("/cases/{case_id}/video-report")
    async def import_video_report(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        if evidence is None:
            raise HTTPException(503, "Evidence storage is required to preserve the imported report.")
        if not _check_origin(request):
            raise HTTPException(403, "Cross-origin submission refused.")
        try:
            await read_limited_body(request, max_bytes=2 * 1024 * 1024)
        except BodyTooLargeError as exc:
            raise HTTPException(413, "The saved report must be smaller than 2 MiB.") from exc
        form = await request.form(max_part_size=2 * 1024 * 1024)
        fields = {key: value for key, value in form.items() if isinstance(value, str)}
        if not secrets.compare_digest(fields.get("csrf_token", ""), _csrf_token(request)):
            raise HTTPException(403, "Invalid CSRF token. Reload the case.")
        if fields.get("revision") != str(case.revision) or case.busy:
            raise HTTPException(409, "The case changed or is processing. Refresh before importing.")
        reviewer, reason = fields.get("reviewer", "").strip(), fields.get("reason", "").strip()
        if not 1 <= len(reviewer) <= 120 or not 1 <= len(reason) <= 2000:
            raise HTTPException(422, "Enter a reviewer name and a short import note.")
        if _contains_disallowed_control_chars(reviewer, allow_newlines=False) or _contains_disallowed_control_chars(
            reason, allow_newlines=True
        ):
            raise HTTPException(422, "Import details contain unsupported control characters.")
        upload = form.get("report")
        if not isinstance(upload, UploadFile):
            raise HTTPException(422, "Choose a saved report JSON file.")
        payload = await upload.read(2 * 1024 * 1024)
        try:
            attachment = saved_report_record(case, payload, reviewer, reason)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        operation: uuid.UUID | None = None
        try:
            operation = store.begin(
                case, case.stage, reviewer, "Importing a saved, source-bound video-analysis report."
            )
            evidence.put(io.BytesIO(payload), sha256=hashlib.sha256(payload).hexdigest())
            result = case.result.model_copy(update={"observations": (*case.result.observations, attachment)})
            store.finish(case.case_id, operation, case.stage, result, None)
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except StorageError as exc:
            if operation is not None:
                store.finish(case.case_id, operation, case.stage, case.result, str(exc))
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=report", status_code=303)

    @app.post("/cases/{case_id}/approve")
    async def approve_case(request: Request, case_id: uuid.UUID) -> Response:
        case = owned(request, case_id)
        fields = await submitted(request, case)
        if fields.get("evidence_reviewed") != "yes":
            raise HTTPException(422, "Confirm that you reviewed the evidence and limitations.")
        analysis = saved_analysis(log, case)
        snapshot = evidence_snapshot(
            case,
            analysis,
            fields["reviewer"],
            fields["reason"],
            case_comparisons(log, case, analysis),
            request.state.attribution,
            request.state.request_id,
        )
        approvals = store.approvals(case)
        version = int(approvals[0]["version"]) + 1 if approvals else 1
        rendered = (
            templates.env.get_template("case_print.html")
            .render(snapshot=snapshot, version=version, print_view=True, print_styles=print_stylesheet())
            .encode()
        )
        snapshot = {
            **snapshot,
            "report_version": version,
            "report_html_base64": base64.b64encode(rendered).decode("ascii"),
        }
        try:
            store.approve(case, snapshot, fields["reviewer"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return RedirectResponse(f"/cases/{case_id}?tab=report", status_code=303)

    @app.get("/cases/{case_id}/print/{version}")
    def print_case(request: Request, case_id: uuid.UUID, version: int) -> Response:
        case = owned(request, case_id)
        approved = next((a for a in store.approvals(case) if a["version"] == version), None)
        if approved is None:
            raise HTTPException(404, "Approved report version not found.")
        request.state.embedded_print = True
        content = base64.b64decode(approved["snapshot"]["report_html_base64"], validate=True)
        return Response(content, media_type="text/html")

    @app.get("/cases/{case_id}/package/{version}")
    def package_case(request: Request, case_id: uuid.UUID, version: int) -> Response:
        case = owned(request, case_id)
        approved = next((a for a in store.approvals(case) if a["version"] == version), None)
        if approved is None or evidence is None:
            raise HTTPException(404, "Approved evidence package not found.")
        snapshot = approved["snapshot"]
        with psycopg.connect(store.database_url) as conn:
            decision = load_import(snapshot["reconstruction"]["import_id"], conn)
        if not isinstance(decision, ImportDecision):
            raise HTTPException(409, "Approved reconstruction evidence is unavailable.")
        html = base64.b64decode(snapshot["report_html_base64"], validate=True)
        try:
            content = case_archive(snapshot, html, evidence, decision, approved["snapshot_sha256"])
        except (ValueError, StorageError) as exc:
            raise HTTPException(409, str(exc)) from exc
        log.audit.append(
            event_type="reconstruction",
            action="case.package",
            actor="visitor",
            session_id=request.state.attribution.session_id,
            link_id=request.state.attribution.link_id,
            request_id=request.state.request_id,
            run_id=case.report_run_id,
            target_type="workspace_case",
            target_id=str(case.case_id),
            details={"version": version, "snapshot_sha256": approved["snapshot_sha256"]},
        )
        return Response(
            content,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="incidentdesk-{case_id.hex[:8]}-v{version}.zip"'},
        )


AUTO_CALIBRATION_MIN_SECONDS = 900.0  # P05-02b was validated on the first 15 minutes of highway recordings


def offered_calibration(case: CaseRecord) -> dict[str, Any] | None:
    """The reviewed calibration of a matched known camera, for pre-filling the form only (never saved as is)."""
    found = (case.result.camera_profile or {}).get("profile") or {}
    offered = found.get("calibration") if (case.result.camera_profile or {}).get("action") == "lookup" else None
    if not isinstance(offered, dict) or not offered.get("control_points"):
        return None
    return offered


def alert_model_crash_time(case: CaseRecord) -> float:
    """Crash time from the alert model's own contact citation (midpoint of its first contact interval).

    Taken from the stored assessment, never from the form, so the 'alert model' label cannot be attached to a typed time.
    """
    try:
        evidence = temporal_evidence(case)
    except ValueError:
        evidence = None
    if evidence is None or not evidence.result.contact_citations:
        raise ValueError("No alert-model contact time is available for this case. Enter the crash time yourself.")
    first = min(evidence.result.contact_citations, key=lambda item: item.start_source_time)
    return round((first.start_source_time + first.end_source_time) / 2, 3)


def crash_window_parameters(fields: dict[str, str], duration_seconds: float | None) -> dict[str, float | str]:
    """Validate an officer-entered crash time and window; the source is recorded with the run."""
    try:
        crash_time = float(fields.get("crash_time_seconds", ""))
        before = float(fields.get("before_seconds") or 5)
        after = float(fields.get("after_seconds") or 5)
    except ValueError:
        raise ValueError("Enter the crash time and window lengths in seconds.") from None
    if not all(value == value and abs(value) != float("inf") for value in (crash_time, before, after)):
        raise ValueError("Enter the crash time and window lengths in seconds.")
    if crash_time < 0 or (duration_seconds is not None and crash_time > duration_seconds):
        raise ValueError("The crash time must lie inside the uploaded clip.")
    if not (1 <= before <= 30 and 1 <= after <= 30):
        raise ValueError("Track 1–30 seconds before and after the crash.")
    source = fields.get("crash_time_source", "officer")
    if source not in {"officer", "alert_model"}:
        raise ValueError("State where the crash time comes from: officer or alert model.")
    return {
        "crash_time_seconds": crash_time,
        "crash_time_source": source,
        "before_seconds": before,
        "after_seconds": after,
    }
