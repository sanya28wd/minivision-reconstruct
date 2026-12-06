"""P04-08 crash-alert product module: frozen configuration, windowing, crops, stage 1, features, verifier, proposals.

Full decision parity with the evaluated research run (21 Brno views, 40 dev clips, identical candidates, confirmed
alerts and features) is recorded in outputs/accuracy-improvement/phase-4-008/integration/decision-parity.json.
"""

import json
from pathlib import Path

import numpy as np
import pytest

from minivision_reconstruct.perception import crash_alert as C

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "configs/crash_alert_p04_08.json"
FIXTURE = Path(__file__).parent / "fixtures/crash_alert/brno_track_records.json"


@pytest.fixture(scope="module")
def cfg() -> C.CrashAlertConfiguration:
    return C.load_crash_alert_configuration(CONFIG, REPO)


def test_configuration_is_the_adopted_one(cfg):
    assert cfg.stage1_threshold == 0.823 and cfg.verifier_threshold == 0.3704
    assert cfg.raw["verifier"]["feature_names"] == C.TRACK_FEATURES + C.SCORE_FEATURES
    assert "never a finding" in cfg.raw["output_rule"] and "never fault" in cfg.raw["output_rule"]


@pytest.mark.parametrize("change", ["order", "length"])
def test_an_altered_verifier_is_refused(tmp_path, change):
    raw = json.loads(CONFIG.read_text())
    if change == "order":
        raw["verifier"]["feature_names"] = list(reversed(raw["verifier"]["feature_names"]))
    else:
        raw["verifier"]["weights"] = raw["verifier"]["weights"][:-1]
    path = tmp_path / "c.json"; path.write_text(json.dumps(raw))
    with pytest.raises(C.CrashAlertError):
        C.load_crash_alert_configuration(path, REPO)


def test_a_changed_model_file_is_refused(tmp_path, cfg):
    fake = tmp_path / "a6.pt"; fake.write_bytes(b"not the evaluated model")
    with pytest.raises(C.CrashAlertError, match="differs from the evaluated one"):
        C._checked(cfg, {**cfg.raw["alert_model"], "weights_path": str(fake)})
    with pytest.raises(C.CrashAlertError, match="missing"):
        C._checked(cfg, {**cfg.raw["alert_model"], "weights_path": str(tmp_path / "gone.pt")})


def test_windows_take_the_nearest_frame_every_half_second():
    plan = C.window_plan(165, 30.0)
    assert len(plan) == 8 and [s for s, _ in plan][:3] == [0.0, 0.5, 1.0]
    assert plan[0][1][:3] == [0, 4, 7] and plan[1][1][:3] == [15, 19, 22] and all(len(f) == 16 for _, f in plan)
    assert plan[-1][1][-1] <= 164
    assert len(C.window_plan(60, 30.0)) == 1  # exactly one 2 s window


def test_crops_are_two_closest_pairs_plus_eight_tiles():
    boxes = [[100, 100, 200, 200], [210, 100, 310, 200], [900, 600, 1000, 700]]
    crops = C.crop_proposals(boxes, 1280, 720)
    assert [t for t, _ in crops] == ["pair", "pair"] + ["tile"] * 8
    assert all(b[2] - b[0] == b[3] - b[1] and 0 <= b[0] and b[2] <= 1280 and b[3] <= 720 for _, b in crops)
    single = C.crop_proposals([[600, 300, 700, 380]], 1280, 720)
    assert [t for t, _ in single][:1] == ["single"] and len(single) == 9
    assert len(C.crop_proposals([], 1280, 720)) == 8


def test_stage1_runs_and_hot_box():
    items = [{"start": k * 0.5, "score": s, "crops": [(s, "tile", [k, 0, k + 10, 10])]} for k, s in enumerate([0.1, 0.9, 0.95, 0.2, 0.83, 0.5])]
    runs = C.stage1_runs(items, 0.823)
    assert runs == [[1, 2], [4]]
    assert C.hot_box(items, runs[0]) == [2, 0, 12, 10]  # best crop of the peak window
    assert C.stage1_runs(items[:1], 0.823) == []


def test_track_features_equal_the_research_features():
    for row in json.loads(FIXTURE.read_text()):
        assert np.allclose(C.track_features(row["record"]), row["research_track_features"], atol=1e-9), row["record"]["source"]


def test_verifier_probability_is_the_frozen_logistic_model(cfg):
    v = cfg.raw["verifier"]
    at_mean = C.verifier_probability(cfg, v["mu"])
    assert at_mean == pytest.approx(1 / (1 + np.exp(-v["bias"])))


def test_proposals_are_confirmed_candidates_only_and_never_findings(cfg):
    x = [0.0] * 22
    cands = [{"time": 2.0, "run": [2], "hot_box": [1, 2, 3, 4], "peak_score": 0.99, "score_features": x[9:], "track_features": x[:9],
              "verifier_probability": 0.8, "confirmed": True},
             {"time": 6.0, "run": [10], "hot_box": None, "peak_score": 0.9, "score_features": x[9:], "track_features": x[:9],
              "verifier_probability": 0.1, "confirmed": False}]
    analysis = C.CrashAlertAnalysis(30.0, 300, (1280, 720), [], cands)
    props = C.proposals(analysis, cfg)
    assert len(props) == 1
    p = props[0]
    assert p["event_type"] == "collision_candidate" and p["review_status"] == "proposal" and p["producer"] == C.PRODUCER
    assert p["source_time_seconds"] == 2.0 and p["source_frame"] == 60 and p["hot_box"] == [1, 2, 3, 4]
    assert set(p["evidence"]) == set(C.TRACK_FEATURES + C.SCORE_FEATURES)
    assert "not a finding" in p["meaning"] and "fault" in p["meaning"]
