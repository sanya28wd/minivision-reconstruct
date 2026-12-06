"""P07: one complete base scene per covered catalogue row (docs/research/RTA_RULES_CATALOGUE.md).

Each scene carries the verdict the rule text requires when every prerequisite is observed. Builders are the ones the
existing rule tests already use, so the scenes are the same situations those tests decide.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import test_core_fault_rules as core
import test_rules_catalogue_extensions as catalogue
import test_rules_decree_law_14_2024 as decree
from incident_report.rules.decree_law_14_2024 import (
    RULE_ART_5_1_F_CROSSWALK,
    RULE_ART_6_EMERGENCY,
    RULE_ART_6_MAIN_ROAD,
    RULE_ART_6_PRIORITY_LEFT_EQUAL,
    RULE_ART_6_ROUNDABOUT,
    RULE_ART_7_4_PEDESTRIAN_SPEED,
)
from incident_report.rules.models import FaultStatus, Rule
from incident_report.rules.mr130_1997 import (
    RULE_ENTRY,
    RULE_LANE_CHANGE,
    RULE_ONCOMING_LEFT_TURN,
    RULE_REAR_END,
    RULE_ROUNDABOUT_EXIT,
    RULE_SIGNAL,
    RULE_STOP_GIVE_WAY,
)
from incident_report.rules.situation import Situation, Tri

AT, NOT = FaultStatus.AT_FAULT, FaultStatus.NOT_AT_FAULT


@dataclass(frozen=True)
class Scene:
    rows: tuple[str, ...]  # catalogue row IDs
    title: str
    build: Callable[[], Situation]
    expected: tuple[FaultStatus, ...]  # what the rule text requires when every prerequisite is observed
    rule: Rule


def _junction(kind: str) -> Situation:
    scene = core.junction_situation()
    if kind in {"stop", "give_way"}:
        i = 0 if kind == "stop" else 1
        value = "stop_sign_or_line" if kind == "stop" else "give_way_sign_or_line"
        scene = core.changed_party(scene, i, approach_control_faced=core.observed(value, "approach_control_faced"))
    if kind == "entry":
        scene = core.changed_party(
            scene,
            0,
            movement=core.observed("entering_from_side_road", "movement"),
            entry_origin=core.observed("side_road", "entry_origin"),
        )
    return scene


def _roundabout() -> Situation:
    scene = core.junction_situation().model_copy(
        update={"conflict_zone_type": core.observed("roundabout_unsignalised", "conflict_zone_type")}
    )
    scene = core.changed_party(
        scene,
        0,
        movement=core.observed("circulating_roundabout", "movement"),
        roundabout_entry_state=core.observed("already_inside_circulating", "roundabout_entry_state"),
        relative_position_of_other={core.B: core.observed("B_from_A_right", "relative_position_of_other")},
    )
    return core.changed_party(
        scene,
        1,
        movement=core.observed("entering_roundabout", "movement"),
        roundabout_entry_state=core.observed("entering_from_approach", "roundabout_entry_state"),
        relative_position_of_other={core.A: core.observed("B_from_A_left", "relative_position_of_other")},
    )


def _pedestrian(speed: int, at_crossing: bool) -> Situation:
    walker = decree.party(
        decree.WALKER, party_type="pedestrian", emergency=None, crossing=Tri.YES if at_crossing else Tri.NO
    )
    return decree.situation(walker, decree.party(decree.CAMRY), speed=speed)


SCENES: dict[str, Scene] = {
    s.title: s
    for s in (
        Scene(("C43",), "Red light", lambda: core.signal_situation("red", "green"), (AT, NOT), RULE_SIGNAL),
        Scene(("C46",), "Stop sign at a crossing junction", lambda: _junction("stop"), (AT, NOT), RULE_STOP_GIVE_WAY),
        Scene(
            ("C46",),
            "Give-way sign at a crossing junction",
            lambda: _junction("give_way"),
            (NOT, AT),
            RULE_STOP_GIVE_WAY,
        ),
        Scene(
            ("C47",),
            "Equal roads, traffic from the left",
            lambda: _junction("uncontrolled"),
            (AT, NOT),
            RULE_ART_6_PRIORITY_LEFT_EQUAL,
        ),
        Scene(("C49",), "Entering from a side road", lambda: _junction("entry"), (AT, NOT), RULE_ENTRY),
        Scene(("C48",), "Main road over side road", catalogue.main_road_scene, (AT, NOT), RULE_ART_6_MAIN_ROAD),
        Scene(("C10", "C11"), "Roundabout: circulating traffic first", _roundabout, (NOT, AT), RULE_ART_6_ROUNDABOUT),
        Scene(("C15", "C16", "C17"), "Roundabout exit curve", catalogue.exit_scene, (NOT, AT), RULE_ROUNDABOUT_EXIT),
        Scene(
            ("C1", "C2"),
            "Left turn across oncoming traffic",
            catalogue.oncoming_scene,
            (AT, NOT),
            RULE_ONCOMING_LEFT_TURN,
        ),
        Scene(("C50",), "Lane change into another path", core.lane_situation, (AT, NOT), RULE_LANE_CHANGE),
        Scene(("C57",), "Rear end", core.rear_situation, (AT, NOT), RULE_REAR_END),
        Scene(
            ("C62",), "Pedestrian on a crosswalk", lambda: _pedestrian(30, True), (NOT, AT), RULE_ART_5_1_F_CROSSWALK
        ),
        Scene(
            ("C63",),
            "Pedestrian outside a crossing, road above 80",
            lambda: _pedestrian(100, False),
            (AT, NOT),
            RULE_ART_7_4_PEDESTRIAN_SPEED,
        ),
        Scene(
            ("C64",),
            "Emergency vehicle with signals",
            lambda: decree.situation(
                decree.party(decree.CAMRY, emergency=Tri.YES), decree.party(decree.PATROL, emergency=Tri.NO)
            ),
            (NOT, AT),
            RULE_ART_6_EMERGENCY,
        ),
    )
}

# A reduced scene may legitimately be the complete scene of another rule (P07-02 fallback). Declared, never inferred.
FALLBACKS: dict[str, tuple[str, ...]] = {
    "Main road over side road": ("Entering from a side road",),
}
