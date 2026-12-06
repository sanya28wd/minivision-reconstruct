"""Score reconstruction alone, video analysis alone, and their combinations against released impact labels.

Development split only. The truth is the ACCIDENT benchmark's released impact time per clip (not AI-made).
Every clip in the selection contains a crash, so this measures whether and how precisely each method finds
it; it cannot measure false alarms. Missing video-analysis output is reported as not run, never as a miss.

Primary proposals are chosen without the label: highest confidence, then most consequence signals, then
earliest peak. Combinations use the report app's 1.0 s agreement tolerance (agreement.py, a project
assumption, to be validated).
"""

from __future__ import annotations

import csv
import hashlib
import json
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

AGREEMENT_SECONDS = (
    1.0  # report app TIMESTAMP_TOLERANCE_SECONDS; project assumption, to be validated
)
TOLERANCES = (0.5, 1.0)
CONTACT = {"collision_candidate", "single_vehicle_candidate"}
CLOSE = CONTACT | {"near_miss_candidate"}
_CONFIDENCE = {"high": 3, "medium": 2, "low": 1}

METHODS = (
    ("reconstruction_collision", "Reconstruction alone · collision proposals"),
    (
        "reconstruction_contact_or_near_miss",
        "Reconstruction alone · collision or near-miss proposals",
    ),
    ("video", "Video analysis alone"),
    (
        "combined_either",
        "Combined · either method (video first, else reconstruction collision)",
    ),
    ("combined_confirmed", "Combined · both agree within 1.0 s (reconstruction time)"),
    ("combined_refined", "Combined · video detects, reconstruction refines the time"),
)


@dataclass(frozen=True)
class Truth:
    clip_id: str
    impact_time: float
    collision_type: str


@dataclass(frozen=True)
class ClipScore:
    clip_id: str
    collision_type: str
    impact_time: float
    video_status: str
    predictions: dict[str, float | None]
    errors: dict[str, float | None]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_truth(selection: Path) -> tuple[Truth, ...]:
    """Development rows only; a sealed test row in the file is skipped, never scored."""
    with selection.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    return tuple(
        Truth(row["local_video_id"], float(row["accident_time"]), row["type"])
        for row in rows
        if row["split"] == "real_dev"
    )


def primary(
    events: Iterable[Mapping[str, Any]], kinds: set[str]
) -> Mapping[str, Any] | None:
    """The proposal a reviewer would open first, chosen without looking at the label."""
    candidates = [e for e in events if e.get("event_type") in kinds]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda e: (
            -_CONFIDENCE.get(str(e.get("confidence")), 0),
            -sum(1 for s in e.get("signals", ()) if s.get("kind") == "consequence"),
            float(e["peak_time"]),
        ),
    )


def nearest(
    events: Iterable[Mapping[str, Any]], kinds: set[str], time: float
) -> Mapping[str, Any] | None:
    close = [
        e
        for e in events
        if e.get("event_type") in kinds
        and abs(float(e["peak_time"]) - time) <= AGREEMENT_SECONDS
    ]
    return (
        min(close, key=lambda e: abs(float(e["peak_time"]) - time)) if close else None
    )


def video_contact(record: Mapping[str, Any] | None) -> tuple[str, float | None]:
    """First cited contact of a valid Collision report; other statuses propose no contact time."""
    if record is None:
        return "not run", None
    status = str(record.get("incident_status"))
    if not record.get("is_valid") or status != "Collision":
        return status, None
    times = [float(t) for t in record.get("contact_times", ())]
    return status, min(times) if times else None


def score_clip(
    truth: Truth, events: Sequence[Mapping[str, Any]], video: Mapping[str, Any] | None
) -> ClipScore:
    collision = primary(events, CONTACT)
    close = primary(events, CLOSE)
    status, video_time = video_contact(video)
    agreed = nearest(events, CLOSE, video_time) if video_time is not None else None
    predictions: dict[str, float | None] = {
        "reconstruction_collision": float(collision["peak_time"])
        if collision
        else None,
        "reconstruction_contact_or_near_miss": float(close["peak_time"])
        if close
        else None,
        "video": video_time,
        "combined_either": video_time
        if video_time is not None
        else (float(collision["peak_time"]) if collision else None),
        "combined_confirmed": float(agreed["peak_time"]) if agreed else None,
        "combined_refined": float(agreed["peak_time"]) if agreed else video_time,
    }
    return ClipScore(
        truth.clip_id,
        truth.collision_type,
        truth.impact_time,
        status,
        predictions,
        {
            k: (None if v is None else v - truth.impact_time)
            for k, v in predictions.items()
        },
    )


def summarise(
    scores: Sequence[ClipScore], method: str, *, video_dependent: bool
) -> dict[str, Any]:
    pool = [s for s in scores if not video_dependent or s.video_status != "not run"]
    errors = [abs(error) for s in pool if (error := s.errors[method]) is not None]
    found = {f"{tol:g}s": sum(1 for e in errors if e <= tol) for tol in TOLERANCES}
    within = [e for e in errors if e <= TOLERANCES[-1]]
    return {
        "clips_scored": len(pool),
        "proposed": len(errors),
        "found_within": found,
        "median_abs_error_seconds_when_found_1s": round(statistics.median(within), 3)
        if within
        else None,
    }


def evaluate(
    selection: Path, comparison: Path, variant: str, video_dir: Path | None
) -> dict[str, Any]:
    truths = load_truth(selection)
    results = json.loads((comparison / "results.json").read_text(encoding="utf-8"))
    run_ids = {r["clip_id"] for r in results["runs"] if r["variant"] == variant}
    scores: list[ClipScore] = []
    inputs: dict[str, str] = {
        "selection": sha256(selection),
        "comparison_results": sha256(comparison / "results.json"),
    }
    for truth in truths:
        if truth.clip_id not in run_ids:
            raise ValueError(
                f"{truth.clip_id} has no cached {variant} reconstruction run."
            )
        path = comparison / "clips" / truth.clip_id / variant / "events.jsonl"
        events = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        video_path = video_dir / f"{truth.clip_id}.json" if video_dir else None
        video = (
            json.loads(video_path.read_text(encoding="utf-8"))
            if video_path and video_path.exists()
            else None
        )
        if video_path and video is not None:
            inputs[f"video/{truth.clip_id}"] = sha256(video_path)
        scores.append(score_clip(truth, events, video))
    video_runs = [s for s in scores if s.video_status != "not run"]
    models = (
        sorted(
            {
                str(json.loads((video_dir / f"{s.clip_id}.json").read_text())["model"])
                for s in video_runs
            }
        )
        if video_dir
        else []
    )
    return {
        "format": "minivision.combined-evaluation/1",
        "split": "real_dev",
        "reconstruction_variant": variant,
        "video_models": models,
        "agreement_seconds": AGREEMENT_SECONDS,
        "clips": len(scores),
        "video_analysis_run_on": len(video_runs),
        "methods": {
            key: {
                "label": label,
                **summarise(
                    scores, key, video_dependent=key.startswith(("video", "combined"))
                ),
            }
            for key, label in METHODS
        },
        "per_clip": [asdict(s) for s in scores],
        "input_sha256": inputs,
        "limitations": [
            "Every clip contains a crash: detection and timing are measured; false alarms are not.",
            (
                "Cached reconstruction ran only on a window of 3 s either side of the labelled impact, chosen with the "
                "label; reconstruction timing is therefore favoured relative to a full-clip run."
            ),
            "Video-dependent rows score only clips with a saved video analysis; reconstruction rows score all clips.",
            "The released label gives impact time and region, not the identities of the colliding road users.",
            "Development split only; no sealed test clip is read.",
        ],
    }


def to_markdown(result: Mapping[str, Any]) -> str:
    lines = [
        "# Combined pipeline evaluation (development split)",
        "",
        (
            f"Clips: {result['clips']} · video analysis run on {result['video_analysis_run_on']} · reconstruction "
            f"variant `{result['reconstruction_variant']}` · video model(s): {', '.join(result['video_models']) or 'none'}"
        ),
        "",
        "| Method | Clips scored | Proposed a time | Found ±0.5 s | Found ±1.0 s | Median error when found (s) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in result["methods"].values():
        median = row["median_abs_error_seconds_when_found_1s"]
        lines.append(
            f"| {row['label']} | {row['clips_scored']} | {row['proposed']} | {row['found_within']['0.5s']} | "
            f"{row['found_within']['1s']} | {'—' if median is None else f'{median:.2f}'} |"
        )
    lines += [
        "",
        "## Limitations",
        "",
        *(f"- {item}" for item in result["limitations"]),
        "",
    ]
    return "\n".join(lines)


def write_result(
    result: Mapping[str, Any], output: Path, command: Sequence[str]
) -> None:
    """Versioned output: refuses to overwrite an existing result."""
    if output.exists() or output.with_suffix(".md").exists():
        raise FileExistsError(f"{output} already exists; choose a new version.")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps({**result, "command": list(command)}, indent=1, sort_keys=True),
        encoding="utf-8",
    )
    output.with_suffix(".md").write_text(to_markdown(result), encoding="utf-8")
