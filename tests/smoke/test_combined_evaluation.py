"""Combined evaluation scoring on hand-made events; no video, model or network access."""

from __future__ import annotations

from pathlib import Path

import pytest

from minivision_reconstruct.incident.combined_evaluation import (
    Truth,
    load_truth,
    primary,
    score_clip,
    summarise,
    write_result,
)

TRUTH = Truth("clip_00", 5.0, "rear-end")


def event(
    kind: str, peak: float, confidence: str = "low", consequences: int = 0
) -> dict[str, object]:
    return {
        "event_type": kind,
        "peak_time": peak,
        "confidence": confidence,
        "signals": [{"kind": "consequence"}] * consequences,
    }


def video(status: str, *times: float, valid: bool = True) -> dict[str, object]:
    return {
        "incident_status": status,
        "is_valid": valid,
        "contact_times": list(times),
        "model": "m",
    }


def test_primary_ignores_label_and_prefers_confidence_then_consequences_then_earliest() -> (
    None
):
    events = [
        event("near_miss_candidate", 5.0),
        event("near_miss_candidate", 9.0, "medium"),
        event("near_miss_candidate", 8.0, "medium", 2),
    ]
    chosen = primary(events, {"near_miss_candidate"})
    assert chosen is not None and chosen["peak_time"] == 8.0


def test_reconstruction_alone_uses_collision_and_near_miss_rows_separately() -> None:
    score = score_clip(TRUTH, [event("near_miss_candidate", 5.2)], None)
    assert score.predictions["reconstruction_collision"] is None
    assert score.errors["reconstruction_contact_or_near_miss"] == pytest.approx(0.2)
    assert score.video_status == "not run"


def test_video_only_counts_a_valid_collision_report() -> None:
    assert (
        score_clip(TRUTH, [], video("Cannot Determine", 5.0)).predictions["video"]
        is None
    )
    assert (
        score_clip(TRUTH, [], video("Collision", 5.0, valid=False)).predictions["video"]
        is None
    )
    assert (
        score_clip(TRUTH, [], video("Collision", 6.0, 4.5)).predictions["video"] == 4.5
    )


def test_reconstruction_refines_video_time_only_within_agreement_window() -> None:
    near = score_clip(
        TRUTH, [event("near_miss_candidate", 5.1)], video("Collision", 5.8)
    )
    assert near.predictions["combined_confirmed"] == 5.1
    assert near.predictions["combined_refined"] == 5.1
    far = score_clip(
        TRUTH, [event("near_miss_candidate", 7.5)], video("Collision", 5.8)
    )
    assert far.predictions["combined_confirmed"] is None
    assert far.predictions["combined_refined"] == 5.8


def test_either_falls_back_to_reconstruction_collision_only() -> None:
    score = score_clip(TRUTH, [event("collision_candidate", 5.3)], video("No Incident"))
    assert score.predictions["combined_either"] == 5.3


def test_video_rows_exclude_clips_without_a_saved_analysis() -> None:
    scores = [
        score_clip(TRUTH, [], video("Collision", 5.3)),
        score_clip(Truth("clip_01", 2.0, "single"), [], None),
    ]
    row = summarise(scores, "video", video_dependent=True)
    assert row["clips_scored"] == 1 and row["found_within"] == {"0.5s": 1, "1s": 1}
    assert (
        summarise(scores, "reconstruction_collision", video_dependent=False)[
            "clips_scored"
        ]
        == 2
    )


def test_sealed_test_rows_are_never_loaded(tmp_path: Path) -> None:
    selection = tmp_path / "selection.csv"
    selection.write_text(
        "local_video_id,split,type,accident_time\na,real_dev,single,1.0\nb,real_test,single,2.0\n",
        encoding="utf-8",
    )
    assert [t.clip_id for t in load_truth(selection)] == ["a"]


def test_results_are_versioned_and_never_overwritten(tmp_path: Path) -> None:
    result = {
        "clips": 0,
        "video_analysis_run_on": 0,
        "reconstruction_variant": "v",
        "video_models": [],
        "methods": {},
        "limitations": [],
    }
    out = tmp_path / "combined-001.json"
    write_result(result, out, ["cmd"])
    assert out.exists() and out.with_suffix(".md").exists()
    with pytest.raises(FileExistsError):
        write_result(result, out, ["cmd"])
