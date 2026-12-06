"""P07-04: the existing rules on reviewed facts, for ambiguous priority and for behaviour unrelated to the collision.

Ambiguous priority (both parties breach, or the facts give neither party the duty to yield) must give Cannot
Determine for both, never a split. A driver's phone or seatbelt violation lists its own cited fine and leaves the
collision Fault Status unchanged (CLAUDE.md pilot rule).
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

import test_core_fault_rules as core
from incident_report.agreement import agree_no_collision_violations
from incident_report.facts import CitedFact, DriverObservation
from incident_report.rules.engine import evaluate_fault, evaluate_situation
from incident_report.rules.models import FaultStatus
from incident_report.rules.situation import Situation
from rule_scenes import SCENES
from test_collision_pair_selection import A, B, signal_facts

CD = FaultStatus.CANNOT_DETERMINE


def _both(field: str, value: str) -> Callable[[Situation], Situation]:
    def change(scene: Situation) -> Situation:
        for i in range(2):
            scene = core.changed_party(scene, i, **{field: core.observed(value, field)})
        return scene

    return change


def _both_entering(scene: Situation) -> Situation:
    for i in range(2):
        scene = core.changed_party(
            scene,
            i,
            movement=core.observed("entering_from_side_road", "movement"),
            entry_origin=core.observed("side_road", "entry_origin"),
        )
    return scene


AMBIGUOUS: dict[str, tuple[str, Callable[[Situation], Situation]]] = {
    "both crossed on red": ("Red light", _both("signal_state_when_crossing_stop_line", "red")),
    "stop signs on both approaches": (
        "Stop sign at a crossing junction",
        _both("approach_control_faced", "stop_sign_or_line"),
    ),
    "give-way signs on both approaches": (
        "Stop sign at a crossing junction",
        _both("approach_control_faced", "give_way_sign_or_line"),
    ),
    "both entering from side roads": ("Entering from a side road", _both_entering),
    "both already circulating": (
        "Roundabout: circulating traffic first",
        _both("roundabout_entry_state", "already_inside_circulating"),
    ),
    "relations do not agree (each says the other is on its right)": (
        "Equal roads, traffic from the left",
        lambda s: core.changed_party(
            s, 0, relative_position_of_other={core.B: core.observed("B_from_A_right", "relative_position_of_other")}
        ),
    ),
}


@pytest.mark.parametrize("case", sorted(AMBIGUOUS))
def test_ambiguous_priority_is_cannot_determine_for_both(case: str) -> None:
    title, change = AMBIGUOUS[case]
    scene = change(SCENES[title].build())
    faults = evaluate_situation(scene)
    assert [f.status for f in faults] == [CD, CD], [f.reason for f in faults]
    assert all(f.rule_id is None and f.color == "grey" and f.reason.strip() for f in faults)


@pytest.mark.parametrize(
    "kinds,items",
    [(("phone_in_hand",), {"32a, 32b"}), (("phone_in_hand", "seatbelt_not_worn"), {"32a, 32b", "51a, 51b"})],
)
@pytest.mark.parametrize("subject", [A, B])
def test_unrelated_driver_violations_list_their_fine_and_leave_fault_unchanged(
    kinds: tuple[str, ...], items: set[str], subject: str
) -> None:
    contact = CitedFact(description="contact", view_id="exterior", timestamp_seconds=3.0, confidence=0.9)
    facts = signal_facts((A, B), [contact], [])
    before = [f.status for f in evaluate_fault(facts)]
    data = facts.model_dump()
    data["driver_observations"] = [
        DriverObservation.model_validate(
            {
                "kind": k,
                "subject": subject,
                "start_seconds": 0.0,
                "end_seconds": 6.0,
                "confidence": 0.9,
                "view_id": "interior",
            }
        ).model_dump()
        for k in kinds
    ]
    with_driver = type(facts).model_validate(data)
    faults = evaluate_fault(with_driver)
    assert [f.status for f in faults] == before == [FaultStatus.AT_FAULT, FaultStatus.NOT_AT_FAULT]
    fines, _ = agree_no_collision_violations([with_driver], [faults])
    assert {v.item_number for v in fines if v.party_description == subject} == items
    assert not {v.item_number for v in fines if v.party_description != subject} & items
