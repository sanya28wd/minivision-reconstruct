"""Run the report app's video analysis on ONE declared public-research clip and save the Report as JSON.

Runs in the report app's environment (INCIDENTDESK_APP_PYTHON), the way `case_pipeline.py` runs in the
reconstruction environment; the evaluator only exchanges files with it. It is an owner-present command:

- The API key is read only from GEMINI_API_KEY / GOOGLE_API_KEY in the calling shell, never from a file.
- GEMINI_MODEL and the overview prompt version are required, never defaulted, so every result names them.
- Only clips declared public research are sent (the report app's own PublicResearchVideo gate).
- The overview pass is followed by the dense close-up pass unless --no-dense is given.

Exit 0 writes `<out>` atomically; it never overwrites an existing result.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from incident_report.agreement import AgreementSettings
from incident_report.ai.dense import (
    DENSE_PROMPT_VERSION,
    DensePassAIConnection,
    DenseSettings,
)
from incident_report.ai.errors import AIConnectionError
from incident_report.ai.gemini import (
    OVERVIEW_PROMPT_VERSIONS,
    GeminiAIConnection,
    GeminiSettings,
    PublicResearchVideo,
)
from incident_report.ai.google_video import GoogleVideoTransport
from incident_report.config import ConfigError, Environment, Settings
from incident_report.domain import Origin, Role, View
from incident_report.entry import analyse_incident
from incident_report.runlog import RunLog


def _contact_times(report: object) -> list[float]:
    """Every source time the analysis cites for contact: overview and dense candidates plus contact intervals."""
    facts = getattr(report, "facts", None)
    times: list[float] = []
    for group in (facts, *getattr(report, "dense_facts", ())):
        if group is None:
            continue
        times.extend(c.timestamp_seconds for c in group.candidate_collisions)
        for assessment in group.incident_assessments:
            if assessment.contact_interval_start_seconds is not None:
                times.append(assessment.contact_interval_start_seconds)
    return sorted(set(times))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--prompt-version", required=True, choices=sorted(OVERVIEW_PROMPT_VERSIONS)
    )
    parser.add_argument(
        "--public-research",
        action="store_true",
        help="declare this clip public research footage",
    )
    parser.add_argument(
        "--no-dense", action="store_true", help="skip the dense close-up pass"
    )
    args = parser.parse_args(argv)
    if args.out.exists():
        print(f"Refusing to overwrite {args.out}.", file=sys.stderr)
        return 1
    if not os.environ.get("GEMINI_MODEL", "").strip():
        print(
            "Set GEMINI_MODEL to the model the report owner names for this evaluation.",
            file=sys.stderr,
        )
        return 1
    transport = None
    try:
        video = PublicResearchVideo(args.video, args.public_research)
        settings = Settings.from_env()
        if settings.environment is not Environment.DEV:
            raise AIConnectionError(
                "This evaluation runner is for the dev environment only."
            )
        overview = GeminiSettings.from_env()
        transport = GoogleVideoTransport.from_env(overview)
        dense = (
            None
            if args.no_dense
            else DensePassAIConnection(
                DenseSettings.from_env(), video, transport=transport
            )
        )
        with video.path.open("rb") as stream:
            report = analyse_incident(
                [View(stream, video.path.name, Role.EXTERIOR)],
                Origin.BENCHMARK,
                ai=GeminiAIConnection(overview, video, transport=transport),
                dense_ai=dense,
                run_log=RunLog(settings.database_url),
                prompt_version=args.prompt_version,
                agreement_settings=AgreementSettings(n_runs=1),
            )
    except (AIConnectionError, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        for call in getattr(exc, "calls", ()):
            reason = call.provider_error
            print(
                f"  attempt {call.retry_index}: model {call.model}, HTTP {call.status_code}, "
                f"{call.error or 'response received'}"
                + (
                    f"; provider: {reason.status} {reason.message}"
                    if reason is not None
                    else ""
                ),
                file=sys.stderr,
            )
        return 1
    finally:
        if transport is not None:
            transport.close()
    record = {
        "format": "minivision.video-analysis-eval/1",
        "video": args.video.name,
        "model": os.environ["GEMINI_MODEL"].strip(),
        "prompt_version": args.prompt_version,
        "dense_prompt_version": None if args.no_dense else DENSE_PROMPT_VERSION,
        "run_id": str(report.run_id),
        "is_valid": report.is_valid,
        "incident_status": report.incident_status,
        "contact_times": _contact_times(report),
        "report": json.loads(report.model_dump_json()),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    partial = args.out.with_suffix(".partial")
    partial.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    partial.rename(args.out)
    # The plain report, as the case page's "Add a Gemini video analysis" import expects it.
    importable = args.out.with_name(args.out.stem + ".report.json")
    if not importable.exists():
        importable.write_text(report.model_dump_json(indent=1), encoding="utf-8")
    print(f"{args.video.name}: {report.incident_status}; Run {report.run_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
