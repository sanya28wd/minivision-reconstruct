"""Track disruption and continuation in image-space incident proposals (incident-image-development-004 options)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from minivision_reconstruct.incident.image_space import ImageIncidentConfig, _disruption
from minivision_reconstruct.reconstruction.models import Observation

BASE = json.loads(Path("configs/incident_image.json").read_text())
FPS = 10


def obs(
    track: int, frame: int, x: float, y: float = 500.0, h: float = 100.0
) -> Observation:
    return Observation(
        source_frame=frame,
        source_time=frame / FPS,
        track_id=track,
        class_name="car",
        position=None,
        bbox=(x - 50, y - h, x + 50, y),
        state="observed",
        provenance="automatic",
        detection_confidence=0.9,
    )


def tracks(*items: Observation) -> dict[int, dict[int, Observation]]:
    out: dict[int, dict[int, Observation]] = {}
    for item in items:
        out.setdefault(item.track_id, {})[item.source_frame] = item
    return out


def config(**changes: object) -> ImageIncidentConfig:
    return ImageIncidentConfig.model_validate({**BASE, "config_id": "test", **changes})


def test_options_off_leave_the_track_unchanged() -> None:
    data = tracks(*(obs(1, f, 100 + f) for f in range(12)))
    items, signal = _disruption(1, 2, 1.0, data, 5.0, config())
    assert signal is None and len(items) == 12


def test_track_ending_after_contact_while_recording_continues_is_disrupted() -> None:
    data = tracks(
        *(obs(1, f, 100 + f) for f in range(12))
    )  # ends at 1.1 s, peak at 1.0 s
    _, signal = _disruption(1, 2, 1.0, data, 5.0, config(disruption_window_seconds=0.5))
    assert (
        signal is not None
        and signal.name == "track_disruption_at_contact"
        and signal.kind == "consequence"
    )
    assert signal.source_frames == (11,)


def test_track_ending_with_the_recording_is_not_disrupted() -> None:
    data = tracks(*(obs(1, f, 100 + f) for f in range(12)))
    _, signal = _disruption(1, 2, 1.0, data, 1.2, config(disruption_window_seconds=0.5))
    assert signal is None


def test_new_track_at_the_contact_point_is_stitched_as_continuation() -> None:
    data = tracks(
        *(obs(1, f, 100 + f) for f in range(12)),
        *(obs(3, f, 112) for f in range(12, 30)),  # starts where track 1 ended
        *(obs(4, f, 900) for f in range(12, 30)),  # starts far away: not a continuation
        *(obs(2, f, 160) for f in range(30)),  # the partner is never stitched
    )
    items, signal = _disruption(
        1,
        2,
        1.0,
        data,
        5.0,
        config(disruption_window_seconds=0.5, continuation_distance_heights=1.0),
    )
    assert signal is not None and signal.source_frames == (11, 12)
    assert {item.track_id for item in items} == {1, 3}
    assert items[-1].source_frame == 29


def test_continuation_and_any_two_rule_require_the_disruption_window() -> None:
    with pytest.raises(ValidationError):
        config(continuation_distance_heights=1.0)
    with pytest.raises(ValidationError):
        config(collision_rule="any_two_consequences")
