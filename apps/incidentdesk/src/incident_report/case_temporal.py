"""Source-bound temporal model evidence for reconstruction and fault review; no automatic fault findings."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from incident_report.cases import CaseRecord
from incident_report.model_calls import ModelCall
from incident_report.reconstruction.accident_model import (
    AccidentAssessment,
    ActionProposal,
    ContactProposal,
    Record,
    TemporalPacket,
    validate_grounding,
)


class SourceCitation(Record):
    item: int
    start_frame: int
    start_source_time: float
    end_frame: int
    end_source_time: float


class AccidentResult(Record):
    format: Literal["incidentdesk.temporal-accident-result/1"]
    created_at: datetime
    source_video_sha256: str
    reconstruction_manifest_sha256: str
    observations_sha256: str
    packet_sha256: str
    model: str
    prompt_version: str
    prompt_sha256: str
    assessment: AccidentAssessment
    contact_citations: tuple[SourceCitation, ...]
    action_citations: tuple[SourceCitation, ...]
    calls: tuple[ModelCall, ...]
    review_status: Literal["PROPOSED_BY_SYSTEM"]
    fault_status: Literal["not_assessed"]
    independently_verified: Literal[False]


class TemporalAttachment(Record):
    kind: Literal["temporal_accident_assessment"]
    result_json: str
    result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    packet_json: str
    packet_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    imported_by: str
    note: str


class TemporalEvidence(Record):
    result: AccidentResult
    tracking_run: str
    mappings_current: bool
    combined_classification: Literal["collision", "near_miss", "no_incident", "uncertain"]
    disagreement: str | None


def validated_evidence(case: CaseRecord, attachment: TemporalAttachment) -> TemporalEvidence:
    """Verify exact file bytes, original footage, source citations and proposed participant identities."""
    if (
        hashlib.sha256(attachment.result_json.encode()).hexdigest() != attachment.result_sha256
        or hashlib.sha256(attachment.packet_json.encode()).hexdigest() != attachment.packet_sha256
    ):
        raise ValueError("Temporal model evidence changed after import; inspect its saved evidence receipts.")
    result = AccidentResult.model_validate_json(attachment.result_json)
    packet = TemporalPacket.model_validate_json(attachment.packet_json)
    if (
        packet.case_id != case.producer_id
        or packet.source_video_sha256 != case.source_view.sha256
        or result.source_video_sha256 != case.source_view.sha256
    ):
        raise ValueError("Temporal model evidence belongs to different source footage or a different case.")
    if (
        result.packet_sha256 != attachment.packet_sha256
        or result.observations_sha256 != packet.observations_sha256
        or result.reconstruction_manifest_sha256 != packet.reconstruction_manifest_sha256
    ):
        raise ValueError("Temporal model output does not match its sealed tracker-context input.")
    if len(packet.source_frames) != case.result.frame_count:
        raise ValueError("Temporal model evidence has a different original frame count.")
    validate_grounding(result.assessment, packet)
    for citations, count in (
        (result.contact_citations, len(result.assessment.contacts)),
        (result.action_citations, len(result.assessment.observable_actions)),
    ):
        if tuple(row.item for row in citations) != tuple(range(count)):
            raise ValueError("Every model contact and action must have exactly one source-frame citation.")
        for row in citations:
            if not 0 <= row.start_frame <= row.end_frame < len(packet.source_frames):
                raise ValueError("Temporal model citation points outside the original video.")
            if (
                abs(packet.source_frames[row.start_frame].source_time - row.start_source_time) > 1e-6
                or abs(packet.source_frames[row.end_frame].source_time - row.end_source_time) > 1e-6
            ):
                raise ValueError("Temporal model citation has the wrong source-frame time.")
    facts: tuple[ContactProposal | ActionProposal, ...] = (
        *result.assessment.contacts,
        *result.assessment.observable_actions,
    )
    for fact, citation in zip(
        facts,
        (*result.contact_citations, *result.action_citations),
        strict=True,
    ):
        first = min(packet.source_frames, key=lambda frame: abs(frame.source_time - fact.start_seconds))
        last = min(packet.source_frames, key=lambda frame: abs(frame.source_time - fact.end_seconds))
        if (citation.start_frame, citation.end_frame) != (first.source_frame, last.source_frame):
            raise ValueError(
                "Temporal model citation does not point to the nearest original frames for its claimed interval."
            )
    conflict = result.assessment.classification == "no_incident" and bool(case.result.events)
    return TemporalEvidence(
        result=result,
        tracking_run=packet.tracking_run,
        mappings_current=packet.tracking_run == case.result.tracking_run,
        combined_classification="uncertain" if conflict else result.assessment.classification,
        disagreement="The video model reports no incident, while the reconstruction contains proximity or contact proposals. Those alerts do not establish contact; review the cited source intervals before resolving this disagreement."
        if conflict
        else None,
    )


def temporal_evidence(case: CaseRecord) -> TemporalEvidence | None:
    rows = tuple(row for row in case.result.observations if row.get("kind") == "temporal_accident_assessment")
    return validated_evidence(case, TemporalAttachment.model_validate(rows[-1])) if rows else None


def temporal_record(
    case: CaseRecord, result_payload: bytes, packet_payload: bytes, actor: str, note: str
) -> dict[str, Any]:
    attachment = TemporalAttachment(
        kind="temporal_accident_assessment",
        result_json=result_payload.decode("utf-8"),
        result_sha256=hashlib.sha256(result_payload).hexdigest(),
        packet_json=packet_payload.decode("utf-8"),
        packet_sha256=hashlib.sha256(packet_payload).hexdigest(),
        imported_by=actor,
        note=note,
    )
    evidence = validated_evidence(case, attachment)
    if not evidence.mappings_current:
        raise ValueError(
            "Re-run temporal analysis for the currently selected tracking run before importing participant associations."
        )
    return attachment.model_dump(mode="json")
