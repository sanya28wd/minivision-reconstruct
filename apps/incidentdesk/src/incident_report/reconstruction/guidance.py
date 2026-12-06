"""Export validated video findings for a dependent reconstruction review, never as geometry or truth."""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from incident_report.case_video_report import validate_saved_report
from incident_report.cases import CaseRecord, canonical_snapshot
from incident_report.domain import Report
from incident_report.facts import CONTACT_KINDS


class ContactCue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    kind: str
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    subject: str
    other_party: str
    confidence: float | None = Field(ge=0, le=1)
    description: str


class ReconstructionGuidance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    format: Literal["incidentdesk.reconstruction-guidance/1"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    report_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    report_run_id: str
    producer: str
    prompt_version: str
    incident_status: str
    created_at: str
    cues: tuple[ContactCue, ...]


def reconstruction_guidance(case: CaseRecord, report: Report, created_at: str) -> ReconstructionGuidance:
    """Keep final source-cited observations and uncertainty; no party-to-track association is inferred."""
    checked = validate_saved_report(case, report)
    if checked.facts is None:
        raise ValueError("Video evidence has no facts to guide reconstruction.")
    source = case.source_view.sha256
    cues = tuple(
        ContactCue(
            kind=row.kind,
            start_seconds=row.timestamp_seconds,
            end_seconds=row.timestamp_seconds,
            subject=row.subject,
            other_party=row.other_party,
            confidence=row.confidence,
            description=f"Visibility: {row.visibility or 'unspecified'}; source part: {row.source_part or 'unspecified'}.",
        )
        for row in checked.facts.collision_observations
        if row.view_id == source and row.kind in CONTACT_KINDS
    )
    intervals = tuple(
        ContactCue(
            kind="contact_window",
            start_seconds=row.contact_interval_start_seconds,
            end_seconds=row.contact_interval_end_seconds,
            subject="Scene",
            other_party="",
            confidence=None,
            description=f"{row.contact_state}: {row.assessment_note}",
        )
        for row in checked.facts.incident_assessments
        if row.view_id == source
        and row.contact_interval_start_seconds is not None
        and row.contact_interval_end_seconds is not None
    )
    return ReconstructionGuidance(
        format="incidentdesk.reconstruction-guidance/1",
        source_video_sha256=source,
        report_sha256=hashlib.sha256(canonical_snapshot(checked.model_dump(mode="json"))).hexdigest(),
        report_run_id=str(checked.run_id),
        producer=checked.provenance,
        prompt_version=checked.prompt_version,
        incident_status=checked.incident_status,
        created_at=created_at,
        cues=tuple(dict.fromkeys(cues + intervals)),
    )
