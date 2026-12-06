"""P07-05: the report audit passes the recorded sample reports and catches each defect it is meant to catch."""

from __future__ import annotations

import pytest

from incident_report.decisions import ReportState, VersionInfo
from incident_report.domain import Report
from incident_report.report_audit import audit_rendered, audit_report, named_missing
from incident_report.rules.decree_law_14_2024 import RULE_ART_6_EMERGENCY
from incident_report.rules.models import FaultStatus
from incident_report.sample_reports import load_samples
from incident_report.web.printing import render_print

SAMPLES = {s.sample_id: s.report for s in load_samples()}


def _unapproved(report: Report) -> ReportState:
    return ReportState(
        run_id=report.run_id,
        version_number=1,
        versions=(VersionInfo(version_number=1, created_at=None, approved_at=None),),
        overrides={},
    )


def _decided(report: Report, **changes: object) -> Report:
    party = report.parties[0]
    cited = party.cited_facts or report.parties[0].cited_facts
    update = {
        "status": FaultStatus.AT_FAULT,
        "color": "pink",
        "rule_id": RULE_ART_6_EMERGENCY.rule_id,
        "article": RULE_ART_6_EMERGENCY.article,
        "legal_source": RULE_ART_6_EMERGENCY.legal_source,
        "cited_facts": cited,
        **changes,
    }
    return report.model_copy(update={"parties": (party.model_copy(update=update), *report.parties[1:])})


@pytest.mark.parametrize("sample_id", sorted(SAMPLES))
def test_every_recorded_sample_passes_the_audit(sample_id: str) -> None:
    report = SAMPLES[sample_id]
    assert audit_report(report).passed
    assert audit_rendered(render_print(report, _unapproved(report)).decode("utf-8"), approved=False).passed


def test_the_major_sample_names_every_missing_prerequisite() -> None:
    """The one recorded sample whose engine reason lists unknown facts: the audit really compares them."""
    report = SAMPLES["major-01"]
    assert all(len(named_missing(p.reason)) == 4 for p in report.parties)
    blanked = report.model_copy(
        update={"parties": tuple(p.model_copy(update={"reason": "Not decided."}) for p in report.parties)}
    )
    problems = audit_report(blanked).checks["missing_named"]
    assert len(problems) == len(report.parties) and all("reason does not name" in p for p in problems)


def test_a_decided_party_without_a_rule_is_caught() -> None:
    report = SAMPLES["major-01"]
    assert any(c.cited_facts for c in report.parties), "the sample cites facts"
    problems = audit_report(_decided(report, rule_id=None)).checks["decided_has_rule"]
    assert problems == ["party[0]: decided without a known rule (None)"]


def test_a_decided_party_with_an_unknown_rule_or_foreign_view_is_caught() -> None:
    report = SAMPLES["major-01"]
    assert audit_report(_decided(report, rule_id="made_up_rule")).checks["decided_has_rule"]
    foreign = tuple(c.model_copy(update={"view_id": "0" * 64}) for c in report.parties[0].cited_facts)
    assert audit_report(_decided(report, cited_facts=foreign)).checks["decided_has_rule"] == [
        "party[0]: cites a view that is not in the report"
    ]


def test_a_decided_party_with_a_rule_and_a_cited_fact_passes_that_check() -> None:
    assert audit_report(_decided(SAMPLES["major-01"])).checks["decided_has_rule"] == []


def test_a_stored_verdict_that_the_engine_no_longer_gives_is_drift() -> None:
    problems = audit_report(_decided(SAMPLES["major-01"])).checks["missing_named"]
    assert any("(drift)" in p for p in problems)


def test_fault_shown_without_advisory_wording_or_with_an_approval_claim_is_caught() -> None:
    report = SAMPLES["major-01"]
    html = render_print(report, _unapproved(report)).decode("utf-8")
    assert "At Fault" in html and "Advisory report. The officer decides." in html
    stripped = html.replace("Advisory report. The officer decides.", "")
    assert audit_rendered(stripped, approved=False).checks["advisory_until_approved"] == [
        "fault status shown without advisory wording"
    ]
    claimed = html.replace(
        "Advisory report. The officer decides.", "Advisory report. The officer decides. Officer-approved."
    )
    assert audit_rendered(claimed, approved=False).checks["advisory_until_approved"] == [
        "approval claimed for an unapproved version"
    ]
    assert audit_rendered(stripped, approved=True).passed
