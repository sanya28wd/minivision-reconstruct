"""P07-03: extraction is scored against reviewed truth, separately from verdicts (synthetic truth)."""

from __future__ import annotations

from incident_report.fact_accuracy import TruthClip, TruthFact, score
from incident_report.facts import OverviewFacts, PartyFact, StructuredFact

A, B = "white SUV", "red sedan"


def sf(subject: str, field: str, value: str, other: str = "") -> StructuredFact:
    return StructuredFact.model_validate(
        {
            "subject": subject,
            "field": field,
            "value": value,
            "other_party": other,
            "view_id": "exterior",
            "timestamp_seconds": 2.0,
            "confidence": 0.9,
        }
    )


def facts(*items: StructuredFact) -> OverviewFacts:
    parties = [PartyFact(description=n, view_id="exterior", timestamp_seconds=0.0, confidence=0.9) for n in (A, B)]
    return OverviewFacts(
        parties=parties,
        events=[],
        candidate_collisions=[],
        behaviour_observations=[],
        location_conditions=[],
        structured_facts=list(items),
    )


def test_correct_wrong_abstained_and_unsupported_are_kept_apart() -> None:
    extracted = facts(
        sf(A, "movement", "straight"),
        sf(B, "movement", "left_turn"),
        sf(A, "signal_state_when_crossing_stop_line", "unknown"),
        sf(B, "signal_state_when_crossing_stop_line", "red"),
    )
    truth = TruthClip(
        clip="c1",
        reviewed=True,
        facts=(
            TruthFact(subject=A, field="movement", value="straight"),
            TruthFact(subject=B, field="movement", value="straight"),
            TruthFact(subject=A, field="signal_state_when_crossing_stop_line", value="green"),
        ),
    )
    result = score([(extracted, truth)])
    movement = result["fields"]["movement"]  # type: ignore[index]
    assert (movement["correct"], movement["wrong"], movement["accuracy_when_decided"]) == (1, 1, 0.5)
    signal = result["fields"]["signal_state_when_crossing_stop_line"]  # type: ignore[index]
    assert (signal["abstained"], signal["unsupported"]) == (1, 1)
    assert result["clips_on_unreviewed_truth"] == 0


def test_aliases_match_differently_worded_parties_and_unreviewed_truth_is_counted() -> None:
    truth = TruthClip(
        clip="c2",
        reviewed=False,
        facts=(TruthFact(subject="SUV (white)", field="movement", value="straight"),),
        aliases={A: "SUV (white)"},
    )
    result = score([(facts(sf(A, "movement", "straight")), truth)])
    assert result["overall"]["correct"] == 1 and result["clips_on_unreviewed_truth"] == 1  # type: ignore[index]
