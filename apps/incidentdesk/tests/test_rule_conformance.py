"""P07-02: rule-conformance tests generated from the catalogue rows the engine covers.

For every base scene (tests/rule_scenes.py): the complete scene decides exactly as the rule text says; every required
observation, alone or in any combination with the others (2^n - 1 combinations), made unknown gives Cannot Determine
for every party and names what is missing; "not visible" behaves like "unknown"; and a police officer directing
traffic (catalogue C45: police instructions override rules, lights and markings) leaves fault undetermined.
"""

from __future__ import annotations

import pytest

from incident_report.rules.conformance import check_scene, required_slots, verdict, without
from incident_report.rules.engine import evaluate_situation
from incident_report.rules.models import FaultStatus, PartyFault
from incident_report.rules.situation import Situation
from rule_scenes import FALLBACKS, SCENES

CD = FaultStatus.CANNOT_DETERMINE
TITLES = sorted(SCENES)


@pytest.mark.parametrize("title", TITLES)
def test_complete_scene_decides_as_the_rule_text_requires(title: str) -> None:
    scene = SCENES[title]
    faults = evaluate_situation(scene.build())
    assert verdict(faults) == scene.expected
    for fault in faults:
        assert (fault.rule_id, fault.article, fault.legal_source) == (
            scene.rule.rule_id,
            scene.rule.article,
            scene.rule.legal_source,
        )
        assert fault.cited_facts, "every decision cites its facts"


@pytest.mark.parametrize("title", TITLES)
@pytest.mark.parametrize("missing", ["unknown", "not_visible"])
def test_each_missing_prerequisite_gives_cannot_determine_and_is_named(title: str, missing: str) -> None:
    situation = SCENES[title].build()
    required = required_slots(situation)
    assert required, "a decided scene has prerequisites"
    for slot in required:
        faults = evaluate_situation(without(situation, (slot,), missing))
        assert all(f.status is CD and f.color == "grey" and f.rule_id is None for f in faults), slot.name
        assert all(slot.field in f.reason for f in faults), (slot.name, faults[0].reason)


def _fallback_for(title: str):  # type: ignore[no-untyped-def]
    allowed = [SCENES[name] for name in FALLBACKS.get(title, ())]

    def is_fallback(_reduced: Situation, faults: tuple[PartyFault, ...]) -> bool:
        return any(verdict(faults) == s.expected and all(f.rule_id == s.rule.rule_id for f in faults) for s in allowed)

    return is_fallback


@pytest.mark.parametrize("title", TITLES)
def test_every_combination_of_missing_prerequisites_is_cannot_determine(title: str) -> None:
    result = check_scene(SCENES[title].build(), _fallback_for(title))
    assert result.combinations == 2 ** len(result.required) - 1
    assert not result.violations, [
        ([s.name for s in combo], [v.value for v in got]) for combo, got in result.violations[:3]
    ]
    if title not in FALLBACKS:
        assert result.fallbacks == 0


def test_the_declared_fallback_is_the_side_road_entry_duty() -> None:
    """Main road over side road with every road-class fact unknown is exactly a side-road entry (C49)."""
    result = check_scene(SCENES["Main road over side road"].build(), _fallback_for("Main road over side road"))
    assert result.fallbacks == 1


# Owner decision (2026-12-06): emergency-vehicle priority (C64, MR 130 Art. 4) prevails over an officer directing
# traffic (C45, MR 130 Art. 28). Every other scene with an officer directing traffic stays Cannot Determine.
EMERGENCY_SCENE = "Emergency vehicle with signals"


def _directed(title: str):
    situation = SCENES[title].build()
    return situation.model_copy(
        update={"officer_directing_traffic": situation.officer_directing_traffic.model_copy(update={"value": "yes"})}
    )


@pytest.mark.parametrize("title", [t for t in TITLES if t != EMERGENCY_SCENE])
def test_a_police_officer_directing_traffic_leaves_fault_undetermined(title: str) -> None:
    faults = evaluate_situation(_directed(title))
    assert all(f.status is CD for f in faults)


def test_emergency_priority_prevails_over_an_officer_directing_traffic() -> None:
    """C64 over C45 (owner decision, 2026-12-06): the officer's presence does not change the emergency outcome."""
    plain = evaluate_situation(SCENES[EMERGENCY_SCENE].build())
    directed = evaluate_situation(_directed(EMERGENCY_SCENE))
    assert [(f.party_description, f.status, f.rule_id) for f in directed] == [(f.party_description, f.status, f.rule_id) for f in plain]
    assert any(f.status is not CD for f in directed)
