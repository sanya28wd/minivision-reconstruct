"""P05-05: with a known crash time, a stop is never claimed through the contact window."""

from pathlib import Path

from minivision_reconstruct.domain.models import CalibrationDocument
from minivision_reconstruct.movement.models import SmoothedPoint
from minivision_reconstruct.movement.motion import MotionContext, analyze_segment
from minivision_reconstruct.movement.pipeline import load_movement_config

REPO = Path(__file__).resolve().parents[2]
CAL = CalibrationDocument("1.0", "image", "c", "0" * 64, 1920, 1080, "non_metric", "px", False, (), (),
                          ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), 0.0, 0.0, 0.0, 0.0, True, ())
FPS = 20.0


def parked_then_jolted():
    """Parked for 3 s, pushed ~5 px over 0.3 s at t = 3 s (about one position uncertainty), parked again for 3 s."""
    points = []
    for f in range(120):
        x = 600.0 + (0.0 if f < 60 else min(5.0, (f - 60) * 5.0 / 6))
        points.append(SmoothedPoint(track_id=1, source_frame=f, source_time=f / FPS, class_name="car", state="observed",
                                    provenance="automatic", segment_id=0, raw_position=(x, 500.0), smoothed_position=(x, 500.0),
                                    smoothed=True, footpoint_pixel=(x, 500.0), relative_uncertainty=5.5, position_uncertainty=5.5,
                                    unit="relative_units"))
    return tuple(points)


def test_contact_window_blocks_stopped_label_and_stop_events():
    cfg = load_movement_config(REPO / "configs/movement.json").motion
    points = parked_then_jolted()
    plain = analyze_segment(points, CAL, cfg, MotionContext("c", 1 / FPS, "relative_units", True, "t"))
    guarded = analyze_segment(points, CAL, cfg, MotionContext("c", 1 / FPS, "relative_units", True, "t", (2.5, 3.5)))
    assert plain.states[60] == "stopped"                      # without a crash time the jolt is below resolution
    assert all(guarded.states[f] != "stopped" for f in range(50, 71))
    assert guarded.states[10] == "stopped" and guarded.states[110] == "stopped"   # outside the window unchanged
    assert not [e for e in guarded.events if e.event_type in ("stop", "start") and 2.5 <= e.peak_time <= 3.5]
