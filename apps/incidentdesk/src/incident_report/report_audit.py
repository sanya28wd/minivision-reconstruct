"""P07-05: automatic audit of explanations and frozen reports. Reads only; never repairs or decides.

Three properties of every stored or rendered report, added on top of `validate_report` (which already checks
citation validity, legal metadata and raw IDs):

- decided_has_rule: a decided party (At Fault or Not at Fault) and every Finding names a rule the engine knows and
  cites at least one fact in one of the report's views, at a source time.
- missing_named: when the engine, re-run on the report's own facts, gives Cannot Determine, every prerequisite it
  names as unknown appears in the stored reason (the officer sees what is missing). A stored verdict that differs
  from the re-run is reported as drift.
- advisory_until_approved: rendered HTML that shows a fault status for an unapproved version carries the advisory
  wording and never claims approval.

    python -m incident_report.report_audit            # every stored run report in DATABASE_URL, plus the samples
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from incident_report.domain import Report
from incident_report.guardrails import PROJECT_OBSERVATION_RULES
from incident_report.rules.adapter import situation_from_overview
from incident_report.rules.decree_law_14_2024 import ALL_RULES, RULE_ART_6_MAIN_ROAD
from incident_report.rules.engine import evaluate_situation
from incident_report.rules.models import FaultStatus, PartyFault
from incident_report.rules.mr130_1997 import CATALOGUE_RULES, MR_RULES

DECIDED = frozenset({FaultStatus.AT_FAULT, FaultStatus.NOT_AT_FAULT})
KNOWN_RULE_IDS = frozenset(
    {r.rule_id for r in (*ALL_RULES, *MR_RULES, *CATALOGUE_RULES, RULE_ART_6_MAIN_ROAD)}
    | set(PROJECT_OBSERVATION_RULES)
)
ADVISORY_WORDING = (
    "Advisory report. The officer decides.",
    "officer determination pending",
    "DRAFT — awaiting officer review",
)
FAULT_WORDS = ("At Fault", "Not at Fault")
_MISSING = re.compile(r"([a-z_]+(?:\[[^\]]+\])?) unknown or unresolved")
_ALSO = re.compile(r"Also unknown: ([^.]+)\.")
_APPROVAL_CLAIM = re.compile(r"\b(?:officer[- ]approved|approved by|Approved \d)", re.IGNORECASE)


@dataclass
class AuditResult:
    report: str
    checks: dict[str, list[str]] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not any(self.checks.values())


def named_missing(reason: str) -> tuple[str, ...]:
    """Prerequisites an engine reason names as unknown."""
    names = list(_MISSING.findall(reason))
    for group in _ALSO.findall(reason):
        names += [n.strip() for n in group.split(";") if n.strip()]
    return tuple(dict.fromkeys(names))


def _decided_has_rule(report: Report) -> list[str]:
    view_ids = {v.sha256 for v in report.views}
    out = []
    conclusions: list[tuple[str, object]] = []
    for i, party in enumerate(report.parties):
        if party.status in DECIDED:
            conclusions.append((f"party[{i}]", party))
        conclusions += [(f"party[{i}].finding[{j}]", f) for j, f in enumerate(party.findings)]
    for path, c in conclusions:
        rule_id = getattr(c, "rule_id", None)
        if not rule_id or rule_id not in KNOWN_RULE_IDS:
            out.append(f"{path}: decided without a known rule ({rule_id!r})")
        cited = getattr(c, "cited_facts", ())
        if not cited:
            out.append(f"{path}: decided without a cited fact")
        elif not all(f.view_id in view_ids for f in cited):
            out.append(f"{path}: cites a view that is not in the report")
    return out


def _missing_named(report: Report) -> list[str]:
    if report.facts is None:
        return []
    try:
        recomputed: tuple[PartyFault, ...] = evaluate_situation(situation_from_overview(report.facts))
    except Exception as exc:  # noqa: BLE001 - a report whose facts no longer adapt is itself an audit finding
        return [f"facts no longer evaluate: {type(exc).__name__}"]
    out = []
    stored = {p.party_description: p for p in report.parties}
    for fresh in recomputed:
        old = stored.get(fresh.party_description)
        if old is None:
            continue
        if old.status is not fresh.status:
            out.append(
                f"{fresh.party_description}: stored {old.status.value}, engine now gives {fresh.status.value} (drift)"
            )
            continue
        if old.status is not FaultStatus.CANNOT_DETERMINE:
            continue
        text = " ".join(filter(None, (old.reason, old.agreement_detail)))
        absent = [n for n in named_missing(fresh.reason) if n not in text]
        if absent:
            out.append(f"{fresh.party_description}: reason does not name {', '.join(absent)}")
    return out


def audit_rendered(html: str, *, approved: bool, label: str = "rendered") -> AuditResult:
    """A rendered page that shows fault for an unapproved version must say it is advisory and never claim approval."""
    problems = []
    if not approved and any(w in html for w in FAULT_WORDS):
        if not any(w in html for w in ADVISORY_WORDING):
            problems.append("fault status shown without advisory wording")
        if _APPROVAL_CLAIM.search(html):
            problems.append("approval claimed for an unapproved version")
    return AuditResult(label, {"advisory_until_approved": problems})


def audit_report(report: Report, label: str | None = None) -> AuditResult:
    return AuditResult(
        label or str(report.run_id),
        {"decided_has_rule": _decided_has_rule(report), "missing_named": _missing_named(report)},
    )


def summarise(results: Iterable[AuditResult]) -> dict[str, object]:
    rows = list(results)
    return {
        "audited": len(rows),
        "passed": sum(r.passed for r in rows),
        "failures": {r.report: {k: v for k, v in r.checks.items() if v} for r in rows if not r.passed},
    }


def _stored_reports(database_url: str) -> list[tuple[str, Report]]:
    import psycopg

    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            "select run_id::text, report::text from runs where report is not null order by created_at"
        ).fetchall()
    return [(f"run {run_id}", Report.model_validate_json(text)) for run_id, text in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", "postgresql:///incidentdesk_dev"))
    parser.add_argument("--no-samples", action="store_true")
    args = parser.parse_args()
    from incident_report.decisions import ReportState, VersionInfo
    from incident_report.web.printing import render_print

    reports = _stored_reports(args.database_url)
    if not args.no_samples:
        from incident_report.sample_reports import load_samples

        reports += [(f"sample {s.sample_id}", s.report) for s in load_samples()]
    results = []
    for label, report in reports:
        results.append(audit_report(report, label))
        state = ReportState(
            run_id=report.run_id,
            version_number=1,
            versions=(VersionInfo(version_number=1, created_at=None, approved_at=None),),
            overrides={},
        )
        results.append(
            audit_rendered(
                render_print(report, state).decode("utf-8"), approved=False, label=f"{label} (print, unapproved)"
            )
        )
    print(json.dumps(summarise(results), indent=1))


if __name__ == "__main__":
    main()
