"""Owned, same-origin access to the unchanged MiniVision replay component and producer saves."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from incident_report.case_brief import bound_video_report
from incident_report.case_evidence import import_case_evidence
from incident_report.case_replay import ReplayActions, ReplayCompletionError, ReplayPending
from incident_report.case_runner import PipelineError
from incident_report.cases import CaseConflict, CaseRecord, CaseStage, CaseStore, PipelineResult, canonical_snapshot
from incident_report.evidence_import.models import ImportDecision
from incident_report.evidence_import.persistence import load_import
from incident_report.reconstruction.guidance import reconstruction_guidance
from incident_report.reconstruction.native_client import ToolsRefused, ToolsUnavailable, ToolsWorker
from incident_report.runlog import RunLog

logger = logging.getLogger(__name__)
OwnedCase = Callable[[Request, uuid.UUID], CaseRecord]
ReviewFields = Callable[[Request], Awaitable[dict[str, str]]]
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
EXPORT_FILE = re.compile(
    r"export/export-[a-f0-9]{32}/(?:birds_eye\.mp4|comparison\.mp4|snapshot\.png|birds_eye_snapshot\.png|manifest\.json|reconstruction_manifest\.json|quality\.json|quality_review\.json|scene\.json|markers\.json|observations\.jsonl|source_frames\.jsonl|replay_frames\.jsonl)"
)
SAVE_ACTIONS = frozenset(
    {"scene_save", "marker_save", "report_guidance", "snapshot_request", "reconstruction_export", "export_attach"}
)


def selected_revisions(case: CaseRecord, values: dict[str, str]) -> dict[str, str]:
    selected = {
        "scene_revision": values.get("scene_revision", case.result.scene_revision),
        "marker_revision": values.get("marker_revision", case.result.marker_revision),
        "review_revision": case.result.review_revision,
    }
    if not all(IDENTIFIER.fullmatch(value) for value in selected.values()):
        raise ValueError("Select valid scene and marker revision identifiers.")
    if case.result.incident_run is not None:
        selected["incident_run"] = case.result.incident_run
    # The crash-window run comes from the case record, never from the browser (identity overlay, P03-06b/c).
    crash_window = getattr(case.result, "crash_window", None)
    crash_run = crash_window.get("crash_window_run") if isinstance(crash_window, dict) else None
    if isinstance(crash_run, str) and IDENTIFIER.fullmatch(crash_run):
        selected["crash_window_run"] = crash_run
    return selected


def producer_request(case: CaseRecord, fields: dict[str, str], database_url: str) -> dict[str, Any]:
    action = fields.get("action", "")
    if action not in SAVE_ACTIONS:
        raise ValueError("Choose a supported replay action.")
    action_id = str(uuid.UUID(fields["action_id"]))
    frame = int(fields["source_frame"])
    if not 0 <= frame < case.result.frame_count:
        raise ValueError("Select a source frame inside this clip.")
    body: dict[str, Any] = {
        "protocol": "durable-replay-1",
        **selected_revisions(case, fields),
        "action": action,
        "action_id": action_id,
        "source_frame": frame,
        "reviewer": fields["reviewer"].strip(),
        "reason": fields["reason"].strip(),
    }
    if action in {"scene_save", "marker_save"}:
        document = json.loads(fields["document"])
        if not isinstance(document, dict):
            raise ValueError("Scene and marker documents must be JSON objects.")
        body["document"] = document
    if action == "report_guidance":
        report = bound_video_report(case, RunLog(database_url).get(case.report_run_id))
        if report is None:
            raise ValueError("Generate or import a valid video report for this recording before using its evidence.")
        body["guidance"] = reconstruction_guidance(case, report, datetime.now(UTC).isoformat()).model_dump(mode="json")
    if action == "export_attach":
        if case.result.import_id is None or case.result.incident_run is None:
            raise ValueError("Build and import reconstruction evidence before updating its bundle.")
        with psycopg.connect(database_url) as conn:
            decision = load_import(case.result.import_id, conn)
        if not isinstance(decision, ImportDecision) or decision.envelope is None:
            raise ValueError("The current verified evidence import is unavailable.")
        body["export_template"] = decision.envelope.model_dump(mode="json")
        source = next(
            (source for source in decision.envelope.sources if source.original_video_sha256 == case.source_view.sha256),
            None,
        )
        if source is None:
            raise ValueError("The current import does not match this case's original video.")
        body["source_view_id"] = source.view_id
        body["ocr_run"] = case.result.ocr.run_id if case.result.ocr is not None else None
    return body


def saved_result(
    case: CaseRecord, body: dict[str, Any], output: dict[str, Any], database_url: str
) -> tuple[PipelineResult, CaseStage]:
    action = body["action"]
    if action == "scene_save":
        if output.get("category") != "scene" or not IDENTIFIER.fullmatch(str(output.get("revision", ""))):
            raise PipelineError("The producer did not confirm a scene revision.")
        return case.result.model_copy(update={"scene_revision": output["revision"]}), CaseStage.PACKAGE_PENDING
    if action in {"marker_save", "report_guidance"}:
        if output.get("category") != "marker" or not IDENTIFIER.fullmatch(str(output.get("revision", ""))):
            raise PipelineError("The producer did not confirm a marker revision.")
        if action == "report_guidance":
            if output.get("report_sha256") != body["guidance"]["report_sha256"]:
                raise PipelineError("The producer's report-guidance receipt does not match the selected report.")
            receipt = {"kind": "reconstruction_report_guidance", **output}
            observations = (*case.result.observations, receipt)
            return case.result.model_copy(
                update={"marker_revision": output["revision"], "observations": observations}
            ), CaseStage.PACKAGE_PENDING
        return case.result.model_copy(update={"marker_revision": output["revision"]}), CaseStage.PACKAGE_PENDING
    if action == "export_attach":
        bundle = output.get("bundle")
        if not isinstance(bundle, str) or re.fullmatch(r"native-[a-f0-9]{32}", bundle) is None:
            raise PipelineError("The producer did not confirm a completed evidence bundle.")
        result = case.result.model_copy(
            update={
                "bundle": bundle,
                "scene_revision": body["scene_revision"],
                "marker_revision": body["marker_revision"],
            }
        )
        return import_case_evidence(database_url, case, result, body["reviewer"]), CaseStage.READY
    return case.result, case.stage


def execute_replay(
    store: CaseStore, case: CaseRecord, run_id: str, fields: dict[str, str]
) -> tuple[dict[str, Any], int]:
    actions = ReplayActions(store.database_url)
    action_id = uuid.UUID(fields["action_id"])
    fingerprint = hashlib.sha256(canonical_snapshot({k: v for k, v in fields.items() if k != "csrf_token"})).hexdigest()
    with actions.lock(case.case_id):
        body = producer_request(case, fields, store.database_url)
        receipt = actions.start(
            case, action_id, fingerprint, body, fields.get("revision", ""), body["reviewer"], body["reason"]
        )
        if receipt is not None and receipt.response is not None and receipt.status_code is not None:
            return receipt.response, receipt.status_code
        if receipt is not None:
            body = receipt.worker_request
            if receipt.worker_response is None and body.get("protocol") != "durable-replay-1":
                raise ToolsUnavailable(
                    "This unconfirmed action predates durable replay receipts. Inspect producer history before reconciling it."
                )
        path = f"/cases/{case.producer_id}/replay/{run_id}"
        try:
            if receipt is None:
                output = ToolsWorker().json(path, body)
            elif receipt.worker_response is not None:
                output = receipt.worker_response
            else:
                try:
                    output = ToolsWorker().json(path + "/completed", body)
                except ToolsRefused as exc:
                    raise ToolsUnavailable(
                        "The producer has no confirmed receipt for this action. Inspect saved revisions and case history; completion remains unresolved."
                    ) from exc
        except ToolsRefused as exc:
            response = {"error": str(exc), "write_state": "refused"}
            return actions.finish(case, action_id, case.result, case.stage, response, exc.status_code), exc.status_code
        actions.record_output(case.case_id, action_id, output)
        result, stage = saved_result(case, body, output, store.database_url)
        return actions.finish(case, action_id, result, stage, output, 200), 200


def recover_replay(store: CaseStore, case: CaseRecord, run_id: str, reviewer: str, reason: str) -> None:
    """Recover a persisted intent after page reload without reconstructing its document from browser state."""
    actions = ReplayActions(store.database_url)
    with actions.lock(case.case_id):
        receipt = actions.current(case)
        if receipt is None or case.operation_id is None:
            raise CaseConflict("There is no pending replay intent for this case. Inspect processing jobs instead.")
        if receipt.response is not None:
            if receipt.status_code == 200:
                return
            raise CaseConflict("The original action was refused. Reload the case to inspect its result.")
        actions.record_recovery(case, reviewer, reason)
        body = receipt.worker_request
        output = receipt.worker_response
        if output is None:
            if body.get("protocol") != "durable-replay-1":
                raise ToolsUnavailable(
                    "This action predates durable worker receipts. Inspect producer history before reconciliation."
                )
            try:
                output = ToolsWorker().json(f"/cases/{case.producer_id}/replay/{run_id}/completed", body)
            except ToolsRefused as exc:
                raise ToolsUnavailable(
                    "The original action could not be confirmed. Inspect producer history before continuing."
                ) from exc
        actions.record_output(case.case_id, case.operation_id, output)
        result, stage = saved_result(case, body, output, store.database_url)
        actions.finish(case, case.operation_id, result, stage, output, 200)


def install_case_replay(app: FastAPI, store: CaseStore, owned: OwnedCase, review_fields: ReviewFields) -> None:
    def selected_case(request: Request, case_id: uuid.UUID, run_id: str) -> CaseRecord:
        case = owned(request, case_id)
        if case.result.reconstruction_run != run_id or IDENTIFIER.fullmatch(run_id) is None:
            raise HTTPException(404, "This reconstruction is no longer selected. Reload the case.")
        return case

    def resource_response(request: Request, case: CaseRecord, run_id: str, resource: str) -> Response:
        allowed = resource in {
            "",
            "bundle",
            "video",
            "assets/workspace.js",
            "assets/workspace.css",
            "assets/renderer.js",
            "ground.png",
            "ground.json",
            "incident.json",
            "crash-identity.json",
        }
        frame = re.fullmatch(r"frame/([0-9]+)", resource)
        if frame is not None:
            allowed = 0 <= int(frame[1]) < case.result.frame_count
        allowed = allowed or re.fullmatch(r"snapshot/frame-[0-9]+-[a-f0-9]{32}\.png", resource) is not None
        allowed = allowed or EXPORT_FILE.fullmatch(resource) is not None
        if not allowed:
            raise HTTPException(404, "Replay resource not found.")
        try:
            values = selected_revisions(case, dict(request.query_params))
            path = f"/cases/{case.producer_id}/replay/{run_id}" + (f"/{resource}" if resource else "")
            path += "?" + urlencode(values)
            if resource == "video" or resource.startswith("export/"):
                chunks, mime, status, headers = ToolsWorker().stream(path, request.headers.get("range"))
                if resource.startswith("export/"):
                    headers["Content-Disposition"] = f'attachment; filename="{resource.rsplit("/", 1)[-1]}"'
                return StreamingResponse(chunks, media_type=mime, status_code=status, headers=headers)
            content, mime, status, headers = ToolsWorker().exchange(path)
            return Response(content, media_type=mime, status_code=status, headers=headers)
        except ValueError as exc:
            raise HTTPException(503 if isinstance(exc, ToolsUnavailable) else 422, str(exc)) from exc

    @app.get("/cases/{case_id}/replay/{run_id}")
    def replay_metadata(request: Request, case_id: uuid.UUID, run_id: str) -> Response:
        return resource_response(request, selected_case(request, case_id, run_id), run_id, "")

    @app.get("/cases/{case_id}/replay/{run_id}/{resource:path}")
    def replay_resource(request: Request, case_id: uuid.UUID, run_id: str, resource: str) -> Response:
        return resource_response(request, selected_case(request, case_id, run_id), run_id, resource)

    @app.post("/cases/{case_id}/replay/{run_id}")
    async def replay_write(request: Request, case_id: uuid.UUID, run_id: str) -> Response:
        case = selected_case(request, case_id, run_id)
        fields = await review_fields(request)
        if case.stage not in {CaseStage.READY, CaseStage.PACKAGE_PENDING}:
            return JSONResponse(
                {
                    "error": "Complete the current reconstruction before saving replay edits or exports.",
                    "write_state": "refused",
                },
                status_code=409,
            )
        try:
            response, status = await run_in_threadpool(execute_replay, store, case, run_id, fields)
            return JSONResponse(response, status_code=status)
        except ReplayPending as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except CaseConflict as exc:
            return JSONResponse({"error": str(exc), "write_state": "refused"}, status_code=409)
        except (ToolsUnavailable, PipelineError, ReplayCompletionError, psycopg.Error, OSError) as exc:
            logger.exception("Replay completion unconfirmed", extra={"case_id": str(case_id), "run_id": run_id})
            return JSONResponse(
                {"error": f"Completion unconfirmed: {exc}. Retry the pending action to retrieve its receipt."},
                status_code=503,
            )
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"error": str(exc), "write_state": "refused"}, status_code=422)

    @app.post("/cases/{case_id}/replay/{run_id}/recover")
    async def recover_pending_replay(request: Request, case_id: uuid.UUID, run_id: str) -> Response:
        case = selected_case(request, case_id, run_id)
        fields = await review_fields(request)
        if fields.get("revision") != str(case.revision):
            raise HTTPException(409, "The case changed. Reload before recovering its pending action.")
        try:
            await run_in_threadpool(recover_replay, store, case, run_id, fields["reviewer"], fields["reason"])
        except CaseConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ToolsUnavailable, PipelineError, ReplayCompletionError, psycopg.Error, OSError) as exc:
            raise HTTPException(503, f"Recovery remains unconfirmed: {exc}") from exc
        return RedirectResponse(f"/cases/{case_id}?tab=reconstruction", status_code=303)
