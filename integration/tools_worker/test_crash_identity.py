"""Crash-window identity overlay for the replay camera view (P03-06b/c)."""

import json

import pytest

from minivision_reconstruct.evidence.integrity import sha256_file

from integration.tools_worker.replay import crash_identity

CASE = "case-001"
RUN = "crash-window-" + "a" * 32


def _row(frame, track, state="observed", box=(10.0, 20.0, 50.0, 60.0)):
    return {"frame_number": frame, "track_id": track, "state": state,
            "bbox_x1": box[0], "bbox_y1": box[1], "bbox_x2": box[2], "bbox_y2": box[3]}


def _write_run(case, tracks, identity):
    run = case / "analysis/tracks" / RUN
    run.mkdir(parents=True)
    (run / "tracks.jsonl").write_text("".join(json.dumps(r) + "\n" for r in tracks))
    (run / "identity.json").write_text(json.dumps(identity))
    manifest = {"kind": "crash_window", "case_id": CASE, "run_id": RUN, "window_seconds": [0.0, 2.0],
                "tracks_sha256": sha256_file(run / "tracks.jsonl"), "identity_sha256": sha256_file(run / "identity.json"),
                "identity_scope": "Track IDs are stable only within this crash-window run."}
    (run / "run_manifest.json").write_text(json.dumps(manifest))
    return run


def _identity():
    return {"crash_frame": 5, "crash_time_seconds": 0.2,
            "tracks": {"1": {"state": "kept", "tracker_ids": [1]}, "2": {"state": "relinked", "tracker_ids": [2, 7]},
                       "3": {"state": "uncertain", "tracker_ids": [3]}, "4": {"state": "outside", "tracker_ids": [4]}},
            "contact_estimates": [{"frame": 5, "identity": 2, "box": [1, 2, 3, 4], "placed_on_track": 1}]}


def test_states_boxes_and_estimates(tmp_path):
    tracks = [_row(4, 1), _row(6, 1), _row(4, 2), _row(6, 7), _row(4, 3), _row(6, 4), _row(5, 1, "lost", (None,) * 4),
              _row(5, 3, "interpolated")]
    _write_run(tmp_path, tracks, _identity())
    out = crash_identity(tmp_path, CASE, RUN)
    assert out["available"] and out["crash_frame"] == 5
    assert out["states"] == {"1": "kept", "2": "relinked", "3": "uncertain"}  # 'outside' is not drawn
    # Tracker ID 7 is drawn as identity 2; lost rows without a box and 'outside' identities are dropped.
    assert sorted((b[0], b[1]) for b in out["boxes"]) == [(4, 1), (4, 2), (4, 3), (5, 3), (6, 1), (6, 2)]
    assert [b[6] for b in out["boxes"] if b[:2] == [5, 3]] == [True]
    assert out["estimates"] == [[5, 2, 1, 2, 3, 4]] and out["estimates_are_observations"] is False


def test_altered_files_are_refused(tmp_path):
    run = _write_run(tmp_path, [_row(4, 1)], _identity())
    (run / "identity.json").write_text(json.dumps({**_identity(), "crash_frame": 9}))
    with pytest.raises(ValueError, match="do not match"):
        crash_identity(tmp_path, CASE, RUN)


def test_wrong_case_and_bad_run_id_are_refused(tmp_path):
    _write_run(tmp_path, [_row(4, 1)], _identity())
    with pytest.raises(ValueError):
        crash_identity(tmp_path, "case-002", RUN)
    with pytest.raises(ValueError, match="Invalid crash-window run"):
        crash_identity(tmp_path, CASE, "../" + RUN)
