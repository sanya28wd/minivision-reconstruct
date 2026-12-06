"""Combined report: each question answered by the stronger model, cross-checked by the other (in-memory records).

Also covers the reconstruction model's own results panel and that the pages name models, never people.
"""

from __future__ import annotations

from typing import Any

from incident_report.case_brief import (
    BOTH_MODELS,
    NOT_DETERMINED,
    RECONSTRUCTION_MODEL,
    RULE_ENGINE,
    VIDEO_MODEL,
    CombinedFinding,
    _best_findings,
    build_case_brief,
    reconstruction_results,
)
from incident_report.case_fusion import combine_case_findings
from incident_report.cases import CaseRecord
from incident_report.facts import CitedFact
from test_case_fusion import SHA, _case, _fault_report, _report, _row

CONTACT = {
    "event_id": "e1",
    "event_type": "collision_candidate",
    "peak_time": 4.0,
    "peak_frame": 60,
    "time_window": (3.5, 4.5),
    "track_ids": (3, 7),
}


def _rows(case: CaseRecord, report: Any, comparisons: tuple[dict[str, Any], ...] = ()) -> dict[str, CombinedFinding]:
    combined = combine_case_findings(case, report, None, comparisons)
    return {row.question: row for row in _best_findings(case, report, combined)}


def test_both_models_agree_on_contact_and_the_reconstruction_gives_the_exact_time() -> None:
    case = _case(events=(CONTACT,))
    rows = _rows(case, _report(contact=True), (_row("agree", "matched"),))
    collision = rows["Did a collision happen?"]
    assert collision.method == BOTH_MODELS and collision.agreement == "agree"
    when = rows["When did contact happen?"]
    assert when.method == RECONSTRUCTION_MODEL and when.agreement == "agree"
    assert when.citation is not None and when.citation.frame == 60 and "frame 60" in when.answer


def test_video_contact_without_a_reconstruction_candidate_uses_gemini_and_shows_the_difference() -> None:
    rows = _rows(_case(), _report(contact=True))
    collision = rows["Did a collision happen?"]
    assert collision.method == VIDEO_MODEL and collision.agreement == "differ"
    assert "no collision candidate" in collision.cross_check
    when = rows["When did contact happen?"]
    assert when.method == VIDEO_MODEL and when.citation is not None and when.citation.seconds == 4.0


def test_models_that_disagree_are_not_resolved_by_either() -> None:
    rows = _rows(_case(events=(CONTACT,)), _report(contact=False))
    collision = rows["Did a collision happen?"]
    assert collision.method == NOT_DETERMINED and collision.agreement == "differ"
    assert "Not established" in collision.answer


def test_reconstruction_alone_is_a_proposal_and_never_decides_fault() -> None:
    rows = _rows(_case(events=(CONTACT,)), None)
    assert rows["Did a collision happen?"].method == RECONSTRUCTION_MODEL
    assert rows["Did a collision happen?"].agreement == "one_model"
    assert "proposal" in rows["When did contact happen?"].answer
    assert rows["Which road users were involved?"].answer.startswith("Tracks #3 and #7")
    fault = rows["Fault status (advisory)"]
    assert fault.method == NOT_DETERMINED and "never used for fault" in fault.cross_check


def test_fault_comes_only_from_the_rule_engine_and_speed_is_never_derived() -> None:
    rows = _rows(_case(events=(CONTACT,)), _fault_report())
    fault = rows["Fault status (advisory)"]
    assert fault.method == RULE_ENGINE and "silver sedan" in fault.answer and "white SUV" in fault.answer
    speed = rows["How fast were they going?"]
    assert speed.method == NOT_DETERMINED and speed.answer == "Not derived"


def test_gemini_answers_driver_actions_and_the_reconstruction_answers_movement() -> None:
    report = _report(contact=True)
    assert report.facts is not None
    signal = CitedFact(description="Signal shows red for the sedan", view_id=SHA, timestamp_seconds=3.0, confidence=0.9)
    report = report.model_copy(update={"facts": report.facts.model_copy(update={"location_conditions": [signal]})})
    case = _case(events=(CONTACT,))
    case = case.model_copy(update={"result": case.result.model_copy(update={"track_count": 5})})
    rows = _rows(case, report)
    actions = rows["What did drivers do, and what controlled the road?"]
    assert actions.method == VIDEO_MODEL and "Signal shows red" in actions.answer
    movement = rows["How did they move before and through the crash?"]
    assert movement.method == RECONSTRUCTION_MODEL and movement.answer.startswith("5 tracked road users")


def test_reconstruction_results_panel_holds_only_the_reconstruction() -> None:
    case = _case(events=(CONTACT,))
    window = {
        "crash_window_run": "crash-window-x",
        "crash_time_seconds": 4.0,
        "crash_time_source": "officer",
        "identity_counts": {"kept": 2, "relinked": 1, "uncertain": 1},
        "uncertain_identities": [7],
    }
    case = case.model_copy(update={"result": case.result.model_copy(update={"crash_window": window, "track_count": 9})})
    results = reconstruction_results(case)
    assert results.available and results.track_count == 9 and len(results.contacts) == 1
    assert results.geometry == "Image coordinates · unmeasured"
    assert results.crash_window is not None and "#7" in results.crash_window and "2 kept" in results.crash_window


def test_combined_report_names_models_not_people_and_escapes_model_text() -> None:
    from incident_report.web.templating import build_environment

    case = _case(events=(CONTACT,))
    brief = build_case_brief(case, None, ())
    assert brief.best_findings
    report = _fault_report()
    combined = combine_case_findings(case, report, None, ())
    brief = brief.model_copy(update={"best_findings": _best_findings(case, report, combined)})
    html = build_environment().get_template("officer_brief.html").render(brief=brief, case=None, print_view=False)
    assert "Combined findings · best evidence for each question" in html
    assert "Gemini video analysis" in html and "Reconstruction model" in html
    assert "Joseph" not in html and "Sanya" not in html
    assert "<script>" not in html and "&lt;script&gt;" in html
