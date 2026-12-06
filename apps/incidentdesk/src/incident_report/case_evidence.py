"""Verify a producer bundle before selecting it as current case evidence."""

import hashlib
import json
from pathlib import PurePosixPath

import psycopg

from incident_report.case_ocr import CaseOcr, OcrContext
from incident_report.case_quality import CaseQuality
from incident_report.case_runner import PipelineError
from incident_report.cases import CaseRecord, PipelineResult
from incident_report.domain import RunStatus
from incident_report.evidence_import.persistence import persist_inspection
from incident_report.evidence_import.reader import inspect_bundle
from incident_report.reconstruction.config import ReconstructionSettings
from incident_report.reconstruction.store import Workspace
from incident_report.runlog import RunLog


def import_case_evidence(database_url: str, case: CaseRecord, result: PipelineResult, reviewer: str) -> PipelineResult:
    settings = ReconstructionSettings.from_env()
    if settings.evidence_exports_root is None or result.bundle is None:
        raise PipelineError("Configure the evidence exports root and select a completed bundle before importing.")
    decision = inspect_bundle(settings.evidence_exports_root / result.bundle)
    if decision.provenance_state != "verified" or decision.envelope is None:
        raise PipelineError("Evidence provenance validation failed: " + "; ".join(decision.issues))
    sources = decision.envelope.sources
    if len(sources) != 1 or sources[0].original_video_sha256 != case.source_view.sha256:
        raise PipelineError("The export does not belong to this case's original evidence.")
    quality_path = str(PurePosixPath(sources[0].reconstruction_manifest).parent / "quality.json")
    raw_quality = decision.raw_artifacts.get(quality_path)
    quality = CaseQuality.model_validate_json(raw_quality) if raw_quality is not None else None
    if quality is not None:
        manifest = json.loads(decision.raw_artifacts[sources[0].reconstruction_manifest])
        if (
            quality.source_video_sha256 != case.source_view.sha256
            or quality.calibration_sha256 != manifest["source_calibration_sha256"]
        ):
            raise PipelineError("The quality assessment is not bound to the selected source and calibration.")
    ocr: CaseOcr | None = None
    if result.ocr is not None:
        name = result.ocr.run_id
        if not name.startswith("ocr-") or not name.removeprefix("ocr-").isalnum():
            raise PipelineError("The selected OCR run identifier is invalid.")
        prefix = f"{case.producer_id}/analysis/ocr/{name}/"
        raw_manifest = decision.raw_artifacts.get(prefix + "manifest.json")
        raw_context = decision.raw_artifacts.get(prefix + "context.json")
        if raw_manifest is None or raw_context is None:
            raise PipelineError("The selected OCR evidence is missing from the verified package.")
        manifest = json.loads(raw_manifest)
        if (
            manifest["source_video_sha256"] != case.source_view.sha256
            or manifest["case_id"] != case.producer_id
            or manifest["run_id"] != name
            or hashlib.sha256(raw_manifest).hexdigest() != result.ocr.manifest_sha256
        ):
            raise PipelineError("OCR evidence does not match the selected case, source and revision.")
        ocr = CaseOcr(
            run_id=name,
            manifest_sha256=hashlib.sha256(raw_manifest).hexdigest(),
            source_video_sha256=case.source_view.sha256,
            view_id=manifest["view_id"],
            context=tuple(OcrContext.model_validate(item) for item in json.loads(raw_context)["context"]),
        )
        if ocr != result.ocr:
            raise PipelineError("The supplied OCR summary differs from the verified source artifacts.")
    with psycopg.connect(database_url) as conn:
        persist_inspection(decision, conn)
    report = RunLog(database_url).get(case.report_run_id)
    if report.status is RunStatus.SUCCEEDED and report.report is not None:
        with psycopg.connect(database_url) as conn:
            Workspace(conn, settings).attach(case.report_run_id, result.bundle, reviewer)
    return result.model_copy(update={"import_id": decision.import_id, "quality": quality, "ocr": ocr})
