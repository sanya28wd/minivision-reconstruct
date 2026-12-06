"""Combined pipeline evaluation on the development split.

score   Score cached reconstruction runs and any saved video analyses against released impact labels.
run     Run the report app's video analysis on development clips that have no saved result yet, through
        integration/video_analysis_runner.py in the report app's environment. Needs, in YOUR shell:
        GEMINI_API_KEY (paid key), GEMINI_MODEL (pinned), INCIDENTDESK_APP_PYTHON, DATABASE_URL.
        Sealed test clips are never sent.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from minivision_reconstruct.incident.combined_evaluation import (
    evaluate,
    load_truth,
    to_markdown,
    write_result,
)

ROOT = Path(__file__).resolve().parent.parent


def run(args: argparse.Namespace) -> int:
    python = os.environ.get("INCIDENTDESK_APP_PYTHON")
    if not python:
        print(
            "Set INCIDENTDESK_APP_PYTHON to the report app's Python.", file=sys.stderr
        )
        return 1
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        print(
            "Export GEMINI_API_KEY in this shell first (read -s GEMINI_API_KEY && export GEMINI_API_KEY).",
            file=sys.stderr,
        )
        return 1
    truths = (
        load_truth(args.selection)[: args.limit]
        if args.limit
        else load_truth(args.selection)
    )
    failures = 0
    for truth in truths:
        out = args.video_dir / f"{truth.clip_id}.json"
        if out.exists():
            continue
        command = [
            python,
            str(ROOT / "integration" / "video_analysis_runner.py"),
            str(args.videos / f"{truth.clip_id}.mp4"),
            "--out",
            str(out),
            "--prompt-version",
            args.prompt_version,
            "--public-research",
            *(["--no-dense"] if args.no_dense else []),
        ]
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        if subprocess.run(command, env=env, check=False).returncode != 0:
            failures += 1
            print(
                f"{truth.clip_id}: analysis failed; it will be retried on the next run.",
                file=sys.stderr,
            )
    print(f"{len(truths) - failures}/{len(truths)} clips have a saved video analysis.")
    return 1 if failures else 0


def score(args: argparse.Namespace) -> int:
    result = evaluate(args.selection, args.comparison, args.variant, args.video_dir)
    if args.output is None:
        print(to_markdown(result))
    else:
        write_result(result, args.output, sys.argv)
        print(f"Wrote {args.output} and {args.output.with_suffix('.md')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("score", "run"):
        sub = commands.add_parser(name)
        sub.add_argument(
            "--selection",
            type=Path,
            default=ROOT / "evaluation/real-footage/selection.csv",
        )
        sub.add_argument(
            "--video-dir",
            type=Path,
            default=ROOT / "data/accident/real/evaluation-work/video-analysis-001",
        )
    commands.choices["score"].add_argument(
        "--comparison",
        type=Path,
        default=ROOT / "data/accident/real/evaluation-work/dev-comparison-001",
    )
    commands.choices["score"].add_argument("--variant", default="larger-1280-linked")
    commands.choices["score"].add_argument(
        "--output", type=Path, help="versioned JSON path; prints only if omitted"
    )
    commands.choices["run"].add_argument(
        "--videos", type=Path, default=ROOT / "data/accident/real/real_videos"
    )
    commands.choices["run"].add_argument(
        "--prompt-version", required=True, help="overview prompt the report owner names"
    )
    commands.choices["run"].add_argument("--no-dense", action="store_true")
    commands.choices["run"].add_argument(
        "--limit", type=int, help="only the first N development clips (trial run)"
    )
    args = parser.parse_args()
    return run(args) if args.command == "run" else score(args)


if __name__ == "__main__":
    raise SystemExit(main())
