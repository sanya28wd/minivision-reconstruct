"""P07-01/P07-02: which facts each fault rule needs, and how the engine behaves when any of them is missing.

Pure functions over a typed Situation; nothing here decides fault. A *slot* is one known observation in a scene: a
scene field, a party field, or one party's relation toward another party. A slot is *required* when making it unknown
changes the scene's verdict. The conformance property (rule text: a missing prerequisite gives Cannot Determine) is
that every combination of required slots made unknown gives Cannot Determine for every party, unless the reduced scene
is a complete scene of another rule (a declared fallback).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from incident_report.rules.engine import evaluate_situation
from incident_report.rules.models import FaultStatus, PartyFault
from incident_report.rules.situation import Observed, Situation

# Checked by the engine for every pair before any rule runs: not specific to one catalogue row.
ENGINE_GATES = frozenset(
    {"party_type", "officer_directing_traffic", "conflict_zone_type", "movement", "approach_control_faced"}
)


@dataclass(frozen=True, order=True)
class Slot:
    party: int | None  # None = scene field
    field: str
    key: str | None = None  # the other party, for relation fields

    @property
    def name(self) -> str:
        return self.field + (f"[{self.key}]" if self.key else "")


def known_slots(situation: Situation) -> tuple[Slot, ...]:
    out = [Slot(None, name) for name, value in situation if isinstance(value, Observed) and value.is_known]
    for i, party in enumerate(situation.parties):
        for name, value in party:
            if isinstance(value, Observed) and value.is_known:
                out.append(Slot(i, name))
            elif isinstance(value, dict):
                out += [Slot(i, name, k) for k, v in value.items() if isinstance(v, Observed) and v.is_known]
    return tuple(out)


# Fields whose type takes None as the missing value (timestamps); learnt on first use.
_MISSING_VALUE: dict[tuple[str, str], Any] = {}


def without(situation: Situation, slots: tuple[Slot, ...] | list[Slot], missing: str = "unknown") -> Situation:
    """The same scene with the given observations made missing and uncited.

    Each field takes the first missing value its type accepts: `missing` ("unknown" or "not_visible"), then "unknown",
    then None (numeric fields such as timestamps).
    """
    data = situation.model_dump()
    for slot in slots:
        target = data if slot.party is None else data["parties"][slot.party]
        holder, key = (target, slot.field) if slot.key is None else (target[slot.field], slot.key)
        holder[key] = {"value": _MISSING_VALUE.get((slot.field, missing), missing), "evidence": []}
    try:
        return Situation.model_validate(data)
    except ValidationError:
        pass
    for slot in slots:
        target = data if slot.party is None else data["parties"][slot.party]
        holder, key = (target, slot.field) if slot.key is None else (target[slot.field], slot.key)
        for candidate in dict.fromkeys((missing, "unknown", None)):
            holder[key] = {"value": candidate, "evidence": []}
            try:
                Situation.model_validate(data)
                _MISSING_VALUE[(slot.field, missing)] = candidate
                break
            except ValidationError:
                continue
        else:
            raise ValueError(f"No missing value is accepted for {slot.name}.")
    return Situation.model_validate(data)


def verdict(faults: tuple[PartyFault, ...]) -> tuple[FaultStatus, ...]:
    return tuple(f.status for f in faults)


def required_slots(situation: Situation) -> tuple[Slot, ...]:
    base = verdict(evaluate_situation(situation))
    return tuple(s for s in known_slots(situation) if verdict(evaluate_situation(without(situation, (s,)))) != base)


def missing_combinations(slots: tuple[Slot, ...]) -> Iterator[tuple[Slot, ...]]:
    """Every non-empty combination of the required slots (2^n - 1)."""
    for size in range(1, len(slots) + 1):
        yield from itertools.combinations(slots, size)


@dataclass(frozen=True)
class ConformanceResult:
    required: tuple[Slot, ...]
    combinations: int
    cannot_determine: int
    fallbacks: int
    violations: tuple[tuple[tuple[Slot, ...], tuple[FaultStatus, ...]], ...]


def check_scene(
    situation: Situation, is_fallback: Callable[[Situation, tuple[PartyFault, ...]], bool] | None = None
) -> ConformanceResult:
    required = required_slots(situation)
    n = cd = fb = 0
    violations = []
    for combo in missing_combinations(required):
        reduced = without(situation, combo)
        faults = evaluate_situation(reduced)
        n += 1
        if all(f.status is FaultStatus.CANNOT_DETERMINE for f in faults):
            cd += 1
        elif is_fallback is not None and is_fallback(reduced, faults):
            fb += 1
        else:
            violations.append((combo, verdict(faults)))
    return ConformanceResult(required, n, cd, fb, tuple(violations))
