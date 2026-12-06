"""Run the pre-declared incident-image-development-004 grid with 2-fold cross-validation (development only).

See evaluation/real-footage/incident-image-004/PLAN.md. Writes a versioned JSON result and refuses to overwrite.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
from pathlib import Path
from typing import Any

from rescore_development_incidents import load_tracks

from minivision_reconstruct.incident.combined_evaluation import primary
from minivision_reconstruct.incident.image_space import (
    ImageIncidentConfig,
    propose_image_incidents,
)
from minivision_reconstruct.perception.real_evaluation import track_observations

GRIDS = {
    "1": {
        "collision_rule": ("stop_and_heading", "any_two_consequences"),
        "disruption_window_seconds": (0.5, 1.0),
        "continuation_distance_heights": (None, 1.0),
        "contact_distance_heights": (0.75, 1.0),
    },
    "2": {
        "collision_rule": ("stop_and_heading", "stop_and_heading_or_both_stopped"),
        "disruption_window_seconds": (1.0,),
        "continuation_distance_heights": (None, 1.0),
        "contact_distance_heights": (0.75, 1.0),
    },
}
GRID = GRIDS["1"]
TOLERANCE = 1.0


def variants(base: dict[str, Any]) -> list[dict[str, Any]]:
    keys = list(GRID)
    return [
        {**base, **dict(zip(keys, values, strict=True))}
        for values in itertools.product(*GRID.values())
    ]


def complexity(config: dict[str, Any]) -> int:
    return (
        (config["collision_rule"] != "stop_and_heading")
        + (config["continuation_distance_heights"] is not None)
        + (config["contact_distance_heights"] != 0.75)
    )


def clip_scores(
    config: ImageIncidentConfig, clips: list[dict[str, Any]], cache: dict[str, Any]
) -> dict[str, tuple[int, int]]:
    out = {}
    for clip in clips:
        events = [
            e.model_dump(mode="json")
            for e in propose_image_incidents(
                cache[clip["id"]]["obs"],
                "dev-" + clip["id"],
                cache[clip["id"]]["dims"],
                config,
            )
        ]
        collisions = [e for e in events if e["event_type"] == "collision_candidate"]
        top = primary(collisions, {"collision_candidate"})
        x1, y1, x2, y2 = clip["box"]
        hit = int(
            top is not None
            and abs(top["peak_time"] - clip["impact"]) <= TOLERANCE
            and x1 <= top["location"][0] <= x2
            and y1 <= top["location"][1] <= y2
        )
        wrong = sum(
            1 for e in collisions if abs(e["peak_time"] - clip["impact"]) > TOLERANCE
        )
        out[clip["id"]] = (hit, wrong)
    return out


def total(scores: dict[str, tuple[int, int]], ids: set[str]) -> tuple[int, int]:
    return sum(scores[i][0] for i in ids), sum(scores[i][1] for i in ids)


def best(results: list[dict[str, Any]], ids: set[str]) -> dict[str, Any]:
    def key(r: dict[str, Any]) -> tuple[int, int, int]:
        hits, wrong = total(r["scores"], ids)
        return (-(hits - wrong), wrong, complexity(r["config"]))

    return min(results, key=key)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--variant", default="larger-1280-linked")
    parser.add_argument(
        "--base", type=Path, default=Path("configs/incident_image.json")
    )
    parser.add_argument(
        "--selection", type=Path, default=Path("evaluation/real-footage/selection.csv")
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--experiment", choices=sorted(GRIDS), default="1")
    args = parser.parse_args()
    global GRID
    GRID = GRIDS[args.experiment]
    if args.output.exists():
        raise FileExistsError(f"{args.output} already exists.")
    with args.selection.open(newline="", encoding="utf-8") as stream:
        rows = [r for r in csv.DictReader(stream) if r["split"] == "real_dev"]
    clips = sorted(
        (
            {
                "id": r["local_video_id"],
                "type": r["type"],
                "impact": float(r["accident_time"]),
                "box": tuple(float(r[k]) for k in ("x1", "y1", "x2", "y2")),
            }
            for r in rows
        ),
        key=lambda c: (c["type"], c["id"]),
    )
    folds = ({c["id"] for c in clips[0::2]}, {c["id"] for c in clips[1::2]})
    runs = {
        r["clip_id"]: r
        for r in json.loads((args.comparison / "results.json").read_text())["runs"]
        if r["variant"] == args.variant
    }
    cache = {
        c["id"]: {
            "obs": track_observations(
                load_tracks(
                    args.comparison / "clips" / c["id"] / args.variant / "tracks.jsonl"
                )
            ),
            "dims": tuple(runs[c["id"]]["source_dimensions"]),
        }
        for c in clips
    }
    base = json.loads(args.base.read_text())
    reference = clip_scores(ImageIncidentConfig.model_validate(base), clips, cache)
    results = []
    for index, raw in enumerate(variants(base)):
        raw = {
            **raw,
            "config_id": f"incident-image-development-004-e{args.experiment}-{index:02d}",
        }
        results.append(
            {
                "config": raw,
                "scores": clip_scores(
                    ImageIncidentConfig.model_validate(raw), clips, cache
                ),
            }
        )
    every = folds[0] | folds[1]
    chosen_a, chosen_b = best(results, folds[0]), best(results, folds[1])
    cv_hits = (
        total(chosen_a["scores"], folds[1])[0] + total(chosen_b["scores"], folds[0])[0]
    )
    cv_wrong = (
        total(chosen_a["scores"], folds[1])[1] + total(chosen_b["scores"], folds[0])[1]
    )
    final = best(results, every)
    summary = {
        "format": "minivision.incident-image-tuning/1",
        "plan": "evaluation/real-footage/incident-image-004/PLAN.md",
        "tracks_variant": args.variant,
        "comparison": str(args.comparison),
        "clips": len(clips),
        "reference_003": dict(
            zip(("hits", "wrong_time_collisions"), total(reference, every), strict=True)
        ),
        "cross_validated_004": {"hits": cv_hits, "wrong_time_collisions": cv_wrong},
        "chosen_on_fold_a": chosen_a["config"]["config_id"],
        "chosen_on_fold_b": chosen_b["config"]["config_id"],
        "final": {
            **final["config"],
            "all_40": dict(
                zip(
                    ("hits", "wrong_time_collisions"),
                    total(final["scores"], every),
                    strict=True,
                )
            ),
        },
        "grid": [
            {
                "config_id": r["config"]["config_id"],
                **{k: r["config"][k] for k in GRID},
                "hits": total(r["scores"], every)[0],
                "wrong_time_collisions": total(r["scores"], every)[1],
            }
            for r in results
        ],
        "per_clip_final": {
            k: {"hit": v[0], "wrong_time_collisions": v[1]}
            for k, v in final["scores"].items()
        },
        "per_clip_reference_003": {
            k: {"hit": v[0], "wrong_time_collisions": v[1]}
            for k, v in reference.items()
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=1))
    print(
        json.dumps(
            {
                k: summary[k]
                for k in (
                    "reference_003",
                    "cross_validated_004",
                    "chosen_on_fold_a",
                    "chosen_on_fold_b",
                )
            },
            indent=1,
        )
    )
    print("final", {k: summary["final"][k] for k in (*GRID, "all_40")})
    for row in summary["grid"]:
        print(row)


if __name__ == "__main__":
    main()
