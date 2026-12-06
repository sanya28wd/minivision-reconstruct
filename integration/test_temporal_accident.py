"""Run with IncidentDesk's Python: source grounding, fault abstention and frozen model evidence contracts."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from incident_report.case_temporal import (
    AccidentResult,
    SourceCitation,
    temporal_evidence,
    temporal_record,
)
from incident_report.cases import (
    CaseRecord,
    CaseStage,
    PipelineResult,
    canonical_snapshot,
)
from incident_report.domain import ReportView, Role
from incident_report.reconstruction.accident_model import (
    AccidentAssessment,
    ContactProposal,
    TemporalPacket,
    build_prompt,
    validate_grounding,
)
from incident_report.web.case_workspace import evidence_snapshot
from pydantic import ValidationError


@pytest.fixture()
def source_case() -> tuple[CaseRecord, TemporalPacket]:
    identity = uuid4()
    case = CaseRecord(
        case_id=identity,
        link_id=uuid4(),
        title="Synthetic temporal contract",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        source_view=ReportView(
            filename="synthetic.mp4",
            role=Role.EXTERIOR,
            label=None,
            acquisition_method="synthetic",
            sha256="a" * 64,
            duration_seconds=0.08,
        ),
        report_run_id=uuid4(),
        stage=CaseStage.READY,
        revision=0,
        operation_id=None,
        error=None,
        result=PipelineResult(
            tracking_run="tracks-fixture",
            reconstruction_run="reconstruction-fixture",
            frame_count=2,
            width=100,
            height=100,
            events=(
                {
                    "event_type": "near_miss_candidate",
                    "event_id": "fixture-proximity",
                    "peak_time": 0.04,
                    "peak_frame": 1,
                    "time_window": [0.0, 0.08],
                    "track_ids": [7, 8],
                },
            ),
        ),
    )
    packet = TemporalPacket.model_validate(
        {
            "format": "minivision.temporal-accident-input/1",
            "case_id": case.producer_id,
            "source_video_sha256": "a" * 64,
            "reconstruction_manifest_sha256": "b" * 64,
            "observations_sha256": "c" * 64,
            "tracking_run": "tracks-fixture",
            "source_width": 100,
            "source_height": 100,
            "duration_seconds": 0.08,
            "source_frames": [
                {
                    "source_frame": 0,
                    "source_time": 0.0,
                    "timestamp_source": "synthetic",
                },
                {
                    "source_frame": 1,
                    "source_time": 0.04,
                    "timestamp_source": "synthetic",
                },
            ],
            "candidate_context": [],
            "track_samples": [
                {
                    "source_frame": 0,
                    "source_time": 0.0,
                    "track_id": 7,
                    "class_name": "car",
                    "bbox": [0.0, 0.0, 20.0, 20.0],
                    "state": "observed",
                    "provenance": "automatic",
                    "confidence": 0.9,
                }
            ],
            "limitations": ["Synthetic interface check, not real contact truth."],
        }
    )
    return case, packet


def result_payload(
    packet: TemporalPacket, assessment: AccidentAssessment
) -> tuple[bytes, bytes]:
    payload = packet.model_dump_json(indent=2).encode()
    result = AccidentResult(
        format="incidentdesk.temporal-accident-result/1",
        created_at=datetime.now(UTC),
        source_video_sha256=packet.source_video_sha256,
        reconstruction_manifest_sha256=packet.reconstruction_manifest_sha256,
        observations_sha256=packet.observations_sha256,
        packet_sha256=hashlib.sha256(payload).hexdigest(),
        model="synthetic-fixture",
        prompt_version="synthetic",
        prompt_sha256="d" * 64,
        assessment=assessment,
        contact_citations=tuple(
            SourceCitation(
                item=index,
                start_frame=0,
                start_source_time=0.0,
                end_frame=1,
                end_source_time=0.04,
            )
            for index, _row in enumerate(assessment.contacts)
        ),
        action_citations=(),
        calls=(),
        review_status="PROPOSED_BY_SYSTEM",
        fault_status="not_assessed",
        independently_verified=False,
    )
    return result.model_dump_json(indent=2).encode(), payload


def test_negative_model_cannot_suppress_detector_alerts_or_become_fault_truth(
    source_case: tuple[CaseRecord, TemporalPacket],
) -> None:
    case, packet = source_case
    assessment = AccidentAssessment(
        classification="no_incident",
        summary="No contact was established in this synthetic response.",
        confidence=0.8,
        contacts=[],
        observable_actions=[],
        unresolved_facts=[],
    )
    result, payload = result_payload(packet, assessment)
    record = temporal_record(
        case, result, payload, "Synthetic test actor", "Interface check only"
    )
    attached = case.model_copy(
        update={"result": case.result.model_copy(update={"observations": (record,)})}
    )
    evidence = temporal_evidence(attached)
    assert evidence is not None and evidence.combined_classification == "uncertain"
    assert evidence.result.assessment.classification == "no_incident"
    assert (
        evidence.disagreement is not None
        and evidence.result.fault_status == "not_assessed"
    )
    snapshot = evidence_snapshot(attached, None, "", "", (), None, None)
    frozen = canonical_snapshot(snapshot)
    changed = attached.model_copy(
        update={
            "result": attached.result.model_copy(
                update={"tracking_run": "new-tracking"}
            )
        }
    )
    stale = temporal_evidence(changed)
    assert stale is not None and not stale.mappings_current
    assert canonical_snapshot(snapshot) == frozen


def test_temporal_grounding_refuses_invented_id_and_out_of_source_time(
    source_case: tuple[CaseRecord, TemporalPacket],
) -> None:
    _case, packet = source_case
    contact = ContactProposal(
        kind="overturn",
        start_seconds=0.0,
        end_seconds=0.04,
        visibility="visible",
        track_ids=[99],
        participant_descriptions=["Synthetic car"],
        evidence="Synthetic roll event.",
        confidence=0.5,
    )
    result = AccidentAssessment(
        classification="collision",
        summary="Synthetic contact proposal.",
        confidence=0.5,
        contacts=[contact],
        observable_actions=[],
        unresolved_facts=[],
    )
    with pytest.raises(ValueError, match="no supplied source observation"):
        validate_grounding(result, packet)
    outside = result.model_copy(
        update={
            "contacts": [
                contact.model_copy(update={"track_ids": [7], "end_seconds": 1.0})
            ]
        }
    )
    with pytest.raises(ValueError, match="outside source duration"):
        validate_grounding(outside, packet)


def test_temporal_import_refuses_cross_source_and_changed_packet(
    source_case: tuple[CaseRecord, TemporalPacket],
) -> None:
    case, packet = source_case
    assessment = AccidentAssessment(
        classification="uncertain",
        summary="Unresolved synthetic evidence.",
        confidence=0.2,
        contacts=[],
        observable_actions=[],
        unresolved_facts=["Not a reference label"],
    )
    result, payload = result_payload(packet, assessment)
    wrong = case.model_copy(
        update={"source_view": case.source_view.model_copy(update={"sha256": "f" * 64})}
    )
    with pytest.raises(ValueError, match="different source"):
        temporal_record(wrong, result, payload, "Synthetic actor", "Check")
    altered = json.loads(payload)
    altered["observations_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="sealed tracker-context"):
        temporal_record(
            case, result, json.dumps(altered).encode(), "Synthetic actor", "Check"
        )


def test_api_schema_is_supported_while_local_fault_fields_remain_forbidden(
    source_case: tuple[CaseRecord, TemporalPacket],
) -> None:
    _case, packet = source_case
    prompt = build_prompt(packet)
    assert "additionalProperties" not in json.dumps(prompt.response_schema)
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AccidentAssessment.model_validate(
            {
                "classification": "uncertain",
                "summary": "Unresolved",
                "confidence": 0.1,
                "contacts": [],
                "observable_actions": [],
                "unresolved_facts": [],
                "fault": "driver A",
            }
        )
