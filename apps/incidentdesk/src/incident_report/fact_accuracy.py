"""P07-03: score extracted facts against reviewed truth, separately from fault recommendations.

A truth file is one clip's reviewed facts (docs/adr/0001: Gemini dense annotation, owner-reviewed). Each extracted
structured fact is compared field by field with the truth for the same party (or the scene). Outcomes:

- correct: the same known value
- wrong: a different known value (the error that can move a fault decision)
- abstained: truth is known, the extraction is unknown, not visible or absent (safe, leads to Cannot Determine)
- unsupported: the extraction is known where truth is unknown (an invented observation)

Every result states how many clips rest on unreviewed truth (ADR 0001). Nothing here reads or changes a verdict.

    python -m incident_report.fact_accuracy --truth DIR --facts DIR   # <clip>.json in each folder
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from incident_report.facts import OverviewFacts, StructuredFact

UNKNOWN = frozenset({"unknown", "not_visible", "not_in_view", ""})
SCENE = "scene"


class TruthFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    subject: str = Field(min_length=1)  # party description as reviewed, or "scene"
    field: str = Field(min_length=1)
    value: str
    other_party: str = ""


class TruthClip(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    clip: str = Field(min_length=1)
    reviewed: bool  # owner-reviewed (ADR 0001); unreviewed truth is counted and reported
    facts: tuple[TruthFact, ...]
    aliases: dict[str, str] = Field(default_factory=dict)  # default-ok: extracted description -> truth subject


def _key(subject: str, field: str, other: str) -> tuple[str, str, str]:
    return (subject, field, other)


def score_clip(extracted: list[StructuredFact], truth: TruthClip) -> dict[str, Counter[str]]:
    """Per field: counts of correct / wrong / abstained / unsupported."""

    def alias(name: str) -> str:
        return truth.aliases.get(name, name)

    got = {_key(alias(f.subject), f.field, alias(f.other_party) if f.other_party else ""): f.value for f in extracted}
    want = {_key(t.subject, t.field, t.other_party): t.value for t in truth.facts}
    per_field: dict[str, Counter[str]] = defaultdict(Counter)
    for key in set(got) | set(want):
        field = key[1]
        g, w = got.get(key, "unknown"), want.get(key, "unknown")
        if w in UNKNOWN and g in UNKNOWN:
            continue
        if w in UNKNOWN:
            per_field[field]["unsupported"] += 1
        elif g in UNKNOWN:
            per_field[field]["abstained"] += 1
        else:
            per_field[field]["correct" if g == w else "wrong"] += 1
    return per_field


def score(pairs: list[tuple[OverviewFacts, TruthClip]]) -> dict[str, object]:
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    for facts, truth in pairs:
        for field, counts in score_clip(list(facts.structured_facts), truth).items():
            totals[field].update(counts)
    fields = {}
    for field, c in sorted(totals.items()):
        decided = c["correct"] + c["wrong"]
        fields[field] = {
            **{k: c[k] for k in ("correct", "wrong", "abstained", "unsupported")},
            "accuracy_when_decided": round(c["correct"] / decided, 3) if decided else None,
        }
    all_c = sum(totals.values(), Counter())
    decided = all_c["correct"] + all_c["wrong"]
    return {
        "clips": len(pairs),
        "clips_on_unreviewed_truth": sum(not t.reviewed for _, t in pairs),
        "overall": {
            **{k: all_c[k] for k in ("correct", "wrong", "abstained", "unsupported")},
            "accuracy_when_decided": round(all_c["correct"] / decided, 3) if decided else None,
        },
        "fields": fields,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--truth", type=Path, required=True)
    parser.add_argument("--facts", type=Path, required=True)
    args = parser.parse_args()
    pairs = []
    for path in sorted(args.truth.glob("*.json")):
        facts_path = args.facts / path.name
        if not facts_path.exists():
            continue
        pairs.append(
            (
                OverviewFacts.model_validate_json(facts_path.read_bytes()),
                TruthClip.model_validate_json(path.read_bytes()),
            )
        )
    print(json.dumps(score(pairs), indent=1))


if __name__ == "__main__":
    main()
