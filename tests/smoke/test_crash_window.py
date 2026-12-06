"""Crash-window tracking run and identity states across the impact (P03-06c/d product step)."""

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from minivision_reconstruct.domain.errors import TrackingError, TrackingRunExistsError
from minivision_reconstruct.incident.staged_fixture import create_incident_case
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.contact_identity import ContactParameters
from minivision_reconstruct.perception.crash_window import identity_states, run_crash_window
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration

REPO = Path(__file__).resolve().parents[2]


def box(x):
    return (x, 50.0, x + 40.0, 70.0)


def test_identity_states_kept_uncertain_outside_and_relinked():
    frames = {}
    for f in range(0, 40):
        rows = [(1, box(f))]                                   # spans the crash at frame 20: kept
        if f < 5:
            rows.append((2, box(200 + f)))                     # ends long before: outside
        if f < 18:
            rows.append((3, box(100)))                         # ends just before the crash, nothing links it: uncertain
        if f >= 23:
            rows.append((4, box(400)))                         # new track far away just after: uncertain
        frames[f] = rows
    states, _, _ = identity_states(frames, fps=10, crash_frame=20, contact=None)
    assert {k: v["state"] for k, v in states.items()} == {1: "kept", 2: "outside", 3: "uncertain", 4: "uncertain"}
    # with the contact pass, a new ID taking over the same box is a relink, not a gap
    frames2 = {f: [(1, box(f))] for f in range(0, 19)} | {f: [(9, box(f))] for f in range(19, 40)}
    states2, events, _ = identity_states(frames2, fps=10, crash_frame=20, contact=ContactParameters())
    assert states2 == {1: {"state": "relinked", "tracker_ids": [1, 9], "first_frame": 0, "last_frame": 39, "estimated_frames": 0}}
    assert events[0]["kind"] == "relink"


def test_crash_window_run_writes_records_identity_and_manifest(tmp_path):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg/ffprobe not on PATH")
    root = tmp_path / "cases"; case_id = "crash-window-test"
    create_incident_case(root, case_id, "rear_end", 1, 0.0, ffmpeg, ffprobe)
    detector = load_detector_configuration(REPO / "configs/yolov8n_tracking.json")
    tracker = load_tracker_configuration(REPO / "configs/botsort_p03_noreid_nofuse.json")
    result = run_crash_window(root, case_id, "crash-window-1", 3.0, 1.0, 1.0, detector, tracker, ContactParameters())
    manifest = json.loads((result.run_directory / "run_manifest.json").read_text())
    identity = json.loads((result.run_directory / "identity.json").read_text())
    assert manifest["kind"] == "crash_window" and manifest["window_seconds"] == [2.0, 4.0]
    assert identity["estimates_are_observations"] is False
    records = [json.loads(l) for l in open(result.run_directory / "tracks.jsonl")]
    assert all(2.0 - 1e-6 <= r["timestamp_seconds"] <= 4.0 + 1e-6 for r in records)
    assert {r["state"] for r in records} <= {"observed", "recovered", "lost", "interpolated"}
    with pytest.raises(TrackingRunExistsError):
        run_crash_window(root, case_id, "crash-window-1", 3.0, 1.0, 1.0, detector, tracker)
    with pytest.raises(TrackingError):
        run_crash_window(root, case_id, "crash-window-2", 500.0, 1.0, 1.0, detector, tracker)
