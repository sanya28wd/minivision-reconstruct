"""Durable case-replay intents; recovery adopts only artifacts planned by this exact request."""

from __future__ import annotations

import json
import hashlib
from pathlib import Path
import socket
from typing import Any
from uuid import UUID

import cv2
from starlette.responses import JSONResponse

from integration.job_receipts import OperationJournal, implementation_fingerprint
from integration.tools_worker.bundle_export import export_bundle
from integration.tools_worker.writes import WriteConflict
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.reconstruction.export import export_reconstruction, export_snapshot
from minivision_reconstruct.reconstruction.media import ASSET_DIRECTORY, ReplayMediaConnector
from minivision_reconstruct.reconstruction.guidance import ReconstructionGuidance, guidance_markers, recheck_windows
from minivision_reconstruct.reconstruction.models import MarkerDocument, MarkerRevision, SceneDocument, SceneRevision
from minivision_reconstruct.reconstruction.storage import read_record, revision_ids, save_marker_revision, save_scene_revision, verify_hash, write_record


PROTOCOL = "durable-replay-1"


def recovered_revision(run: Path, category: str, document: object, reviewer: str, journal: OperationJournal) -> str | None:
    current = revision_ids(run,category)
    planned = journal.read("revision-before")
    if planned is None:
        journal.save("revision-before",{"revisions":list(current)})
        return None
    added = [revision for revision in current if revision not in planned["revisions"]]
    if not added:
        return None
    if len(added) != 1:
        raise OSError("Unconfirmed replay save has multiple new revisions. Inspect producer history before continuing.")
    name = added[0]
    path = run / category / name / "revision.json"
    seal = json.loads((path.parent / "sha256.json").read_bytes())
    verify_hash(path,seal["revision_sha256"])
    revision = read_record(path,SceneRevision) if category == "scenes" else read_record(path,MarkerRevision)
    if revision.document != document or revision.reviewer != reviewer.strip():
        raise OSError("A different producer revision appeared during this unconfirmed save. Inspect history.")
    return name


def plan_artifact(journal: OperationJournal, destination: Path) -> None:
    planned = journal.read("artifact-plan")
    if planned is None:
        if destination.exists():
            raise WriteConflict("An artifact already exists outside this request's intent.")
        journal.save("artifact-plan",{"filename":destination.name})
    elif planned["filename"] != destination.name:
        raise WriteConflict("Artifact destination changed for this action ID.")


def render_artifact(root: Path, run: Path, body: dict[str,Any], journal: OperationJournal, ffmpeg: str) -> dict[str,Any]:
    identity = UUID(body["action_id"]).hex
    snapshot = body["action"] == "snapshot_request"
    destination = run / "snapshots" / f"frame-{int(body['source_frame'])}-{identity}.png" if snapshot else run / "exports" / f"export-{identity}"
    plan_artifact(journal,destination)
    if destination.exists():
        if snapshot:
            image = cv2.imread(str(destination))
            if image is None or image.shape != (1080,1920,3):
                raise OSError("The planned snapshot is incomplete. Inspect it before recovery.")
        else:
            manifest = json.loads((destination / "manifest.json").read_bytes())
            if manifest["source_manifest_sha256"] != sha256_file(run / "manifest.json") or manifest["scene_revision"] != body["scene_revision"] or manifest["marker_revision"] != body["marker_revision"] or manifest["renderer_sha256"] != sha256_file(ASSET_DIRECTORY / "renderer.js"):
                raise OSError("The planned video export has different source, scene, marker or renderer inputs.")
            for artifact in manifest["artifacts"]:
                path = destination / artifact["filename"]
                if path.is_symlink() or not path.resolve(strict=True).is_relative_to(destination.resolve()):
                    raise OSError("Unsafe export artifact path.")
                verify_hash(path,artifact["sha256"])
        return {"snapshot":destination.name} if snapshot else {"export":destination.name}
    with socket.socket() as temporary:
        temporary.bind(("127.0.0.1",0))
        port = temporary.getsockname()[1]
    media = ReplayMediaConnector(root,run,body["scene_revision"],body["marker_revision"],port)
    media.start()
    try:
        if snapshot:
            export_snapshot(media,destination,int(body["source_frame"]))
            return {"snapshot":destination.name}
        export_reconstruction(media,destination,body["scene_revision"],body["marker_revision"],int(body["source_frame"]),ffmpeg,lambda current,total: None)
        return {"export":destination.name}
    finally:
        media.close()


def execute_durable(root: Path, exports_root: Path | None, context: tuple[Any,...], body: dict[str,Any], ffmpeg: str) -> JSONResponse:
    if not body["reviewer"].strip() or not body["reason"].strip():
        raise ValueError("Reviewer and reason are required for durable replay actions.")
    case,evidence,_video,run,media = context
    identity = UUID(body["action_id"])
    journal = OperationJournal(run / ".replay-actions" / identity.hex)
    intent = {"body":body,"source_manifest":sha256_file(run / "manifest.json"),"renderer":sha256_file(ASSET_DIRECTORY / "renderer.js"),"implementation":implementation_fingerprint(Path(__file__).resolve().parents[2])}
    with journal.lock(intent):
        completed = journal.read("completed")
        if completed is not None:
            return JSONResponse(completed)
        action = body["action"]
        if action == "scene_save":
            document = SceneDocument.model_validate(body["document"])
            revision = recovered_revision(run,"scenes",document,body["reviewer"],journal)
            name = revision if revision is not None else save_scene_revision(run,document,body["reviewer"]).name
            result: dict[str,Any] = {"revision":name,"category":"scene"}
        elif action == "marker_save":
            markers = MarkerDocument.model_validate(body["document"])
            revision = recovered_revision(run,"markers",markers,body["reviewer"],journal)
            name = revision if revision is not None else save_marker_revision(run,markers,body["reviewer"],media.bundle).name
            result = {"revision":name,"category":"marker"}
        elif action == "report_guidance":
            guidance = ReconstructionGuidance.model_validate(body["guidance"])
            markers = guidance_markers(media.bundle, guidance)
            windows = recheck_windows(media.bundle, guidance, 1.5)
            revision = recovered_revision(run,"markers",markers,body["reviewer"],journal)
            name = revision if revision is not None else save_marker_revision(run,markers,body["reviewer"],media.bundle).name
            journal.save("guidance",guidance.model_dump(mode="json"))
            guidance_path = run / "markers" / name / "video_guidance.json"
            if guidance_path.exists():
                verify_hash(guidance_path,hashlib.sha256((guidance.model_dump_json(indent=2) + "\n").encode()).hexdigest())
            else:
                write_record(guidance_path,guidance)
            result = {"revision":name,"category":"marker","report_sha256":guidance.report_sha256,"report_run_id":guidance.report_run_id,"source_video_sha256":guidance.source_video_sha256,"guidance_path":guidance_path.relative_to(root).as_posix(),"guidance_sha256":sha256_file(guidance_path),"windows":[window.model_dump(mode="json") for window in windows],"review_status":"unreviewed","independent_confirmation":False}
        elif action in {"snapshot_request","reconstruction_export"}:
            result = render_artifact(root,run,body,journal,ffmpeg)
        elif action == "export_attach":
            incident = case / "analysis/incident" / body["incident_run"]
            if not incident.resolve(strict=True).is_relative_to(case.resolve()) or incident.is_symlink():
                raise ValueError("Incident run is outside this case.")
            result = export_bundle(exports_root,case,run,incident,evidence,{**body,"export_id":str(identity)})
        else:
            raise ValueError("Unsupported durable replay action.")
        journal.save("completed",result)
        return JSONResponse(result)
