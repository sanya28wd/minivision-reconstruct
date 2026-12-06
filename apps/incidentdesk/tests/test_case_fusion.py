"""Combined reconstruction + video-analysis verdict (case_fusion), built from in-memory records only.

The same-event check reads the same-recording cross-check rows; rows are built from the real
`Comparison` dataclass so their shape cannot drift from `reconstruction.cross_check`.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import pytest

from incident_report.case_brief import build_sample_brief
from incident_report.case_fusion import combine_case_findings
from incident_report.cases import CaseRecord, CaseStage, PipelineResult
from incident_report.domain import Report, ReportView, Role
from incident_report.facts import CitedFact, OverviewFacts
from incident_report.reconstruction.cross_check import Comparison

SHA = "b" * 64
OTHER_SHA = "c" * 64
NOW = datetime(2026, 11, 20, tzinfo=UTC)
COLLISION_EVENT = {"event_id": "e1", "event_type": "collision_candidate", "peak_time": 4.0, "peak_frame": 60}
NEAR_MISS_EVENT = {"event_id": "e2", "event_type": "near_miss_candidate", "peak_time": 2.0, "peak_frame": 30}


def _view(sha: str = SHA) -> ReportView:
    return ReportView(
        filename="clip.mp4", role=Role.EXTERIOR, label="Junction camera", acquisition_method=None, sha256=sha
    )


def _case(
    *,
    events: tuple[dict[str, Any], ...] = (),
    reconstructed: bool = True,
    stage: CaseStage = CaseStage.READY,
    busy: bool = False,
) -> CaseRecord:
    return CaseRecord(
        case_id=uuid.uuid4(),
        link_id=uuid.uuid4(),
        title="Fusion fixture",
        created_at=NOW,
        updated_at=NOW,
        source_view=_view(),
        report_run_id=uuid.uuid4(),
        stage=stage,
        revision=1,
        operation_id=uuid.uuid4() if busy else None,
        error=None,
        result=PipelineResult(
            reconstruction_run="reconstruction-1" if reconstructed else None,
            import_id="import-1" if reconstructed else None,
            events=events,
        ),
    )


def _report(*, contact: bool, sha: str = SHA, facts: bool = True) -> Report:
    fact = CitedFact(description="Contact at the junction", view_id=sha, timestamp_seconds=4.0, confidence=1.0)
    return Report(
        run_id=uuid.uuid4(),
        input_hash=sha,
        prompt_version="synthetic-fusion",
        provenance="synthetic",
        summary="Fusion fixture",
        views=(_view(sha),),
        facts=OverviewFacts(
            parties=[],
            events=[],
            candidate_collisions=[fact] if contact else [],
            behaviour_observations=[],
            location_conditions=[],
        )
        if facts
        else None,
    )


def _row(state: str, reason: str, *, time: float | None = 4.1, delta: float | None = None) -> dict[str, Any]:
    return asdict(
        Comparison(
            item="Contact time",
            state=state,
            reason=reason,
            view_id=SHA,
            producer_time=time,
            producer_frame=61 if time is not None else None,
            video_times=(3.8, 4.4),
            review_status="Proposal",
            difference_seconds=delta,
        )
    )


def test_nothing_available_is_unavailable_not_no_incident() -> None:
    result = combine_case_findings(_case(reconstructed=False), None, None, ())
    assert result.state == "unavailable"
    assert result.same_event == "not_applicable"
    assert "No Incident" not in result.reconstruction


def test_reconstruction_without_video_analysis_is_partial() -> None:
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), None, None, ())
    assert result.state == "partial"
    assert result.reconstruction == "Collision candidate proposed"
    assert "video analysis unavailable" in result.label


def test_video_analysis_while_reconstruction_rebuilds_is_partial() -> None:
    case = _case(events=(COLLISION_EVENT,), busy=True)
    result = combine_case_findings(case, _report(contact=True), None, ())
    assert result.state == "partial"
    assert "reconstruction pending" in result.label
    assert result.video_analysis == "Collision"


def test_report_for_another_recording_is_refused() -> None:
    with pytest.raises(ValueError, match="exact original recording"):
        combine_case_findings(_case(events=(COLLISION_EVENT,)), _report(contact=True, sha=OTHER_SHA), None, ())


def test_video_contact_without_reconstruction_candidate_is_a_named_disagreement() -> None:
    result = combine_case_findings(_case(events=(NEAR_MISS_EVENT,)), _report(contact=True), None, ())
    assert result.state == "both_available"
    assert result.reconstruction == "Proximity alerts only; contact not established by the tracker"
    assert len(result.disagreements) == 1
    assert "video analysis reports contact" in result.disagreements[0]
    assert "near-miss conclusion" in result.summary
    assert result.same_event == "not_applicable"


def test_reconstruction_candidate_without_video_contact_is_a_named_disagreement() -> None:
    report = _report(contact=False)
    assert report.incident_status in {"No Incident", "No collision"}
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), report, None, ())
    assert len(result.disagreements) == 1
    assert "reconstruction proposes a collision" in result.disagreements[0]
    assert "Neither output overrides" in result.summary


def test_video_cannot_determine_stays_cannot_determine() -> None:
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), _report(contact=True, facts=False), None, ())
    assert result.video_analysis == "Cannot Determine"
    assert result.disagreements == ()
    assert result.same_event == "not_applicable"


def test_both_report_contact_and_cross_check_agrees_is_the_same_event() -> None:
    rows = (_row("agree", "Reconstruction peak and video analysis contact times"),)
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), _report(contact=True), None, rows)
    assert result.same_event == "confirmed"
    assert "4.1 s" in result.same_event_detail
    assert "reviewer-mapped" in result.same_event_detail
    assert "not officer verification" in result.summary


def test_both_report_contact_at_different_times_is_not_merged() -> None:
    rows = (_row("disagree_time", "Reconstruction peak and video analysis contact times", time=9.0, delta=4.6),)
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), _report(contact=True), None, rows)
    assert result.same_event == "different_time"
    assert "4.6 s" in result.same_event_detail
    assert "Neither finding is merged" in result.summary


def test_both_report_contact_without_track_mapping_is_not_yet_the_same_event() -> None:
    rows = (_row("cannot_compare", "Tracks need same-view reviewer mappings"),)
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), _report(contact=True), None, rows)
    assert result.same_event == "not_established"
    assert "Tracks need same-view reviewer mappings" in result.same_event_detail
    assert "has not yet shown" in result.summary


def test_both_report_contact_without_any_cross_check_is_not_the_same_event() -> None:
    motion_only = ({**_row("agree", "motion context"), "item": "Motion"},)
    result = combine_case_findings(_case(events=(COLLISION_EVENT,)), _report(contact=True), None, motion_only)
    assert result.same_event == "not_established"
    assert "no contact-time comparison" in result.same_event_detail


def test_sample_brief_never_attaches_a_reconstruction() -> None:
    brief = build_sample_brief(_report(contact=True))
    assert brief.combined_evidence.state == "partial"
    assert brief.combined_evidence.reconstruction == "Not attached"
    assert brief.combined_evidence.same_event == "not_applicable"


def _fault_report() -> Report:
    from incident_report.rules.models import FaultStatus, PartyFault, PartyViolation

    fact = CitedFact(description="Contact at the junction", view_id=SHA, timestamp_seconds=4.0, confidence=1.0)
    report = _report(contact=True)
    return report.model_copy(
        update={
            "parties": (
                PartyFault(
                    party_description="silver sedan <script>",
                    status=FaultStatus.AT_FAULT,
                    color="pink",
                    rule_id="r1",
                    legal_source="MR 178/2017",
                    article="Article 1",
                    reason="Failed to keep a safe distance",
                    cited_facts=(fact,),
                ),
                PartyFault(
                    party_description="white SUV",
                    status=FaultStatus.NOT_AT_FAULT,
                    color="green",
                    reason="Was stationary",
                    cited_facts=(fact,),
                ),
            ),
            "violations": (
                PartyViolation(
                    party_description="silver sedan <script>",
                    rule_id="v1",
                    item_number="item-1",
                    name_en="Tailgating",
                    aed=400,
                    black_points=4,
                    source_url="https://example.com/source",
                    status="verified",
                    cited_facts=(fact,),
                ),
            ),
        }
    )


def test_officer_report_renders_fault_colours_and_fines_escaped() -> None:
    from incident_report.web.templating import build_environment

    brief = build_sample_brief(_fault_report())
    assert [rule.colour for rule in brief.rule_assessments] == ["pink", "green"]
    assert brief.fines[0].aed == 400
    html = build_environment().get_template("officer_brief.html").render(brief=brief, case=None, print_view=False)
    assert "ir-fault--pink" in html and "ir-fault--green" in html
    assert "Tailgating" in html and ">400<" in html
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_officer_report_renders_old_snapshots_without_new_fields() -> None:
    from incident_report.web.templating import build_environment

    old = build_sample_brief(_report(contact=True)).model_dump(mode="json")
    for key in ("reference", "fines", "proximity_alerts"):
        old.pop(key)
    old["combined_evidence"].pop("same_event")
    html = build_environment().get_template("officer_brief.html").render(brief=old, case=None, print_view=True)
    assert "Fault analysis" in html
