"""Validate and retain a saved report as a source-bound input, without changing producer findings."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from incident_report.cases import CaseRecord, canonical_snapshot
from incident_report.domain import Report
from incident_report.guardrails import validate_report
from incident_report.hashing import incident_input_hash


class SavedVideoReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["saved_video_report"]
    report: Report
    report_sha256: str
    original_upload_sha256: str
    imported_by: str
    import_note: str


def validate_saved_report(case: CaseRecord, report: Report) -> Report:
    """A one-camera case accepts only a valid report of its exact original bytes and source time."""
    if not report.is_valid or report.facts is None:
        raise ValueError("The saved analysis is invalid or contains no cited observations.")
    if len(report.views) != 1 or report.views[0].sha256 != case.source_view.sha256:
        raise ValueError(
            "This analysis belongs to different footage. Choose the report for this case's original video."
        )
    expected = incident_input_hash(((case.source_view.role, case.source_view.sha256),))
    if report.input_hash != expected:
        raise ValueError("The report input fingerprint does not match its cited recording.")
    validation = validate_report(report.model_copy(update={"views": (case.source_view,)}))
    if not validation.is_valid:
        raise ValueError("Saved analysis failed report checks: " + "; ".join(validation.validation_errors))
    return report


def attached_report(case: CaseRecord) -> Report | None:
    rows = tuple(row for row in case.result.observations if row.get("kind") == "saved_video_report")
    if not rows:
        return None
    attachment = SavedVideoReport.model_validate(rows[-1])
    if (
        hashlib.sha256(canonical_snapshot(attachment.report.model_dump(mode="json"))).hexdigest()
        != attachment.report_sha256
    ):
        raise ValueError("The attached saved analysis has changed since import. Inspect its evidence receipt.")
    return validate_saved_report(case, attachment.report)


def saved_report_record(case: CaseRecord, payload: bytes, reviewer: str, note: str) -> dict[str, Any]:
    report = validate_saved_report(case, Report.model_validate_json(payload))
    return SavedVideoReport(
        kind="saved_video_report",
        report=report,
        report_sha256=hashlib.sha256(canonical_snapshot(report.model_dump(mode="json"))).hexdigest(),
        original_upload_sha256=hashlib.sha256(payload).hexdigest(),
        imported_by=reviewer,
        import_note=note,
    ).model_dump(mode="json")
