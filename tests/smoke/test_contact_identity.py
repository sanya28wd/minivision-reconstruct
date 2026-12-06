"""P03-06a contact-aware identity: small hand-built track patterns."""

from minivision_reconstruct.perception.contact_identity import ContactParameters, resolve_contacts


def box(x, y, w=40, h=20):
    return (x, y, x + w, y + h)


def ids_at(out, frame, state=None):
    return {o.track_id for o in out if o.frame == frame and (state is None or o.state == state)}


def test_new_id_for_same_vehicle_is_relinked():
    frames = {f: [(1, box(10 + f, 50))] for f in range(5)}
    frames.update({f: [(7, box(10 + f, 50))] for f in range(5, 10)})
    out, events = resolve_contacts(frames, fps=10)
    assert ids_at(out, 9) == {1}
    assert [e.kind for e in events] == ["relink"]


def test_merge_then_split_keeps_both_identities():
    # car 1 at x=0 and car 2 at x=50 drive toward each other; frames 5-9 one big box (track 1 continues); frame 10 car 2 reappears as 9
    frames = {}
    for f in range(5):
        frames[f] = [(1, box(f * 2, 50)), (2, box(60 - f * 2, 50))]
    for f in range(5, 10):
        frames[f] = [(1, (10.0, 50.0, 90.0, 70.0))]
    for f in range(10, 14):
        frames[f] = [(1, box(10, 50)), (9, box(50, 50))]
    out, events = resolve_contacts(frames, fps=10)
    kinds = [e.kind for e in events]
    assert kinds == ["merge", "release"]
    assert ids_at(out, 7, "contact_estimated") == {2}
    assert ids_at(out, 12) == {1, 2}           # the new track 9 continues car 2
    est = [o for o in out if o.frame == 7 and o.state == "contact_estimated"][0]
    assert est.source_track_id == 1 and est.box[0] > 40  # placed on the right part of the merged box


def test_swap_when_carrier_follows_the_other_vehicle():
    frames = {}
    for f in range(5):
        frames[f] = [(1, box(0, 50)), (2, box(60, 50))]
    for f in range(5, 8):
        frames[f] = [(1, (0.0, 50.0, 100.0, 70.0))]
    for f in range(8, 11):
        frames[f] = [(1, box(60, 50)), (9, box(0, 50))]   # the tracker kept ID 1 on the right-hand car
    out, events = resolve_contacts(frames, fps=10)
    assert events[-1].detail["how"] == "swap"
    right = [o for o in out if o.frame == 9 and o.box[0] == 60][0]
    left = [o for o in out if o.frame == 9 and o.box[0] == 0][0]
    assert (right.track_id, left.track_id) == (2, 1)


def test_merged_box_with_new_id_is_marked_as_group():
    frames = {}
    for f in range(5):
        frames[f] = [(1, box(0, 50)), (2, box(45, 50))]
    for f in range(5, 8):
        frames[f] = [(5, (0.0, 50.0, 85.0, 70.0))]
    for f in range(8, 11):
        frames[f] = [(5, box(0, 50)), (6, box(45, 50))]
    out, events = resolve_contacts(frames, fps=10)
    assert ids_at(out, 6, "contact_group") == {5}
    assert ids_at(out, 6, "contact_estimated") == {1, 2}
    assert ids_at(out, 9) == {1, 2}


def test_no_release_means_estimates_stop_after_limit():
    frames = {}
    for f in range(3):
        frames[f] = [(1, box(0, 50)), (2, box(30, 50))]
    for f in range(3, 40):
        frames[f] = [(1, (0.0, 50.0, 70.0, 70.0))]
    out, events = resolve_contacts(frames, fps=10, params=ContactParameters(max_contact_seconds=1.0))
    est_frames = sorted(o.frame for o in out if o.state == "contact_estimated")
    assert est_frames[0] == 3 and est_frames[-1] == 13
    assert events[-1].kind == "unresolved"


def test_vehicles_passing_apart_are_untouched():
    frames = {f: [(1, box(f * 5, 10)), (2, box(200 - f * 5, 100))] for f in range(10)}
    out, events = resolve_contacts(frames, fps=10)
    assert events == () and {o.state for o in out} == {"observed"}


def test_moving_unresolved_group_leaves_a_gap():
    # a car hidden behind a passing truck that never re-appears: no invented boxes
    frames = {}
    for f in range(3):
        frames[f] = [(1, (f * 20.0, 50.0, f * 20.0 + 70, 70.0)), (2, (f * 20.0 + 30, 52.0, f * 20.0 + 60, 68.0))]
    for f in range(3, 30):
        frames[f] = [(1, (f * 20.0, 50.0, f * 20.0 + 70, 70.0))]
    out, events = resolve_contacts(frames, fps=10)
    assert not [o for o in out if o.state == "contact_estimated"]
    assert events[-1].kind == "unresolved" and events[-1].detail["stationary"] is False
