"""BoT-SORT tracker configuration and connector (tracker-botsort-001)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from minivision_reconstruct.domain.errors import TrackerConfigurationError
from minivision_reconstruct.domain.models import RawDetection
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration

BYTETRACK = json.loads(Path("configs/bytetrack_week3_frozen.json").read_text())
BOTSORT = {**BYTETRACK, "tracker_type": "botsort", "gmc_method": "none", "proximity_thresh": 0.5,
           "appearance_thresh": 0.8, "with_reid": False, "reid_weights_path": None, "reid_device": "cpu"}


def write(tmp_path: Path, value: dict[str, object]) -> Path:
    path = tmp_path / "tracker.json"
    path.write_text(json.dumps(value))
    return path


def test_bytetrack_configuration_is_unchanged(tmp_path: Path) -> None:
    configuration = load_tracker_configuration(write(tmp_path, BYTETRACK))
    assert configuration.tracker_type == "bytetrack" and configuration.with_reid is False


def test_botsort_requires_its_own_fields(tmp_path: Path) -> None:
    incomplete = {key: value for key, value in BOTSORT.items() if key != "gmc_method"}
    with pytest.raises(TrackerConfigurationError, match="gmc_method"):
        load_tracker_configuration(write(tmp_path, incomplete))


def test_botsort_reid_needs_existing_weights(tmp_path: Path) -> None:
    with pytest.raises(TrackerConfigurationError, match="reid_weights_path"):
        load_tracker_configuration(write(tmp_path, {**BOTSORT, "with_reid": True, "reid_weights_path": "missing.pt"}))


def test_botsort_keeps_two_crossing_vehicles_apart(tmp_path: Path) -> None:
    tracker = ByteTrackConnector(load_tracker_configuration(write(tmp_path, BOTSORT)))
    image = np.zeros((720, 1280, 3), np.uint8)
    seen: set[int] = set()
    for frame in range(30):
        detections = (
            RawDetection("car", 0.9, 100 + 5 * frame, 300, 220 + 5 * frame, 380),
            RawDetection("car", 0.8, 700 - 4 * frame, 320, 820 - 4 * frame, 400),
        )
        seen |= {r.track_id for r in tracker.update(detections, "case", "run", frame, frame / 30, image) if r.state != "lost"}
    assert len(seen) == 2
