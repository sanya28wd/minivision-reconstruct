"""P03-06a: keep vehicle identities through contact when the detector merges two vehicles into one box.

Offline pass over finished tracker output; the tracker itself is unchanged. Two patterns are handled:

* relink: a track ends and, within a few frames, a new track starts whose box covers the old track's last box
  (the tracker gave the same vehicle a new ID). The new track takes the old identity.
  An absorbed vehicle is one whose track ends for good near the carrier; if the tracker later finds it again under
  its own ID, it is not absorbed and nothing is changed.
* contact group: one box (the carrier) covers the last boxes of two or more vehicles, at least one of which has
  just ended. While they are merged, each hidden vehicle gets an *estimated* box that keeps its position relative
  to the carrier box at the moment of merging. When a new track appears out of the carrier, the separated boxes are
  assigned to the vehicles by overlap with their estimates. A released vehicle's boxes during contact are then
  interpolated between its last own box and its box at release; if no release comes, estimates are kept only when the
  merged box stood still (vehicles stopped together), otherwise the vehicle is left as a gap.

Every output box keeps its source track and a state, so estimates are never confused with observations:
``observed`` (a real detection), ``contact_estimated`` (a hidden vehicle placed relative to its carrier) and
``contact_group`` (a merged box that belongs to no single vehicle). Every decision is listed as an event.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class ContactParameters:
    cover_fraction: float = 0.6       # share of a vehicle's last box that must lie inside the carrier box
    absorb_gap_frames: int = 2        # a vehicle counts as absorbed if it ended at most this many frames before
    max_contact_seconds: float = 2.0  # estimates stop after this long without a release
    release_iou: float = 0.3          # a new track is a release if it overlaps a hidden vehicle's estimate this much
    swap_margin: float = 0.2          # an existing carrier swaps identity only if the swap fits better by this much
    stationary_widths_per_second: float = 0.3  # an unresolved group keeps estimates only if its carrier moves less than this


@dataclass(frozen=True)
class OutputBox:
    frame: int
    track_id: int          # identity after this pass
    box: Box
    state: str             # observed | contact_estimated | contact_group
    source_track_id: int   # tracker ID the box came from (the carrier for estimates)


@dataclass(frozen=True)
class ContactEvent:
    kind: str              # relink | merge | release | unresolved
    frame: int
    carrier: int
    members: tuple[int, ...]
    detail: dict = field(default_factory=dict)


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inter(a: Box, b: Box) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def iou(a: Box, b: Box) -> float:
    i = _inter(a, b); u = _area(a) + _area(b) - i
    return i / u if u > 0 else 0.0


def covered(outer: Box, inner: Box) -> float:
    """Share of ``inner`` that lies inside ``outer``."""
    a = _area(inner)
    return _inter(outer, inner) / a if a > 0 else 0.0


def _relative(box: Box, ref: Box) -> Box:
    w, h = max(ref[2] - ref[0], 1e-6), max(ref[3] - ref[1], 1e-6)
    return ((box[0] - ref[0]) / w, (box[1] - ref[1]) / h, (box[2] - ref[0]) / w, (box[3] - ref[1]) / h)


def _place(rel: Box, ref: Box) -> Box:
    w, h = ref[2] - ref[0], ref[3] - ref[1]
    return (ref[0] + rel[0] * w, ref[1] + rel[1] * h, ref[0] + rel[2] * w, ref[1] + rel[3] * h)


def resolve_contacts(frames: dict[int, list[tuple[int, Box]]], fps: float,
                     params: ContactParameters = ContactParameters()) -> tuple[tuple[OutputBox, ...], tuple[ContactEvent, ...]]:
    """frames: {frame: [(tracker_id, box)]} with observed boxes only. Returns relabelled boxes plus estimates, and events."""
    tracks: dict[int, dict[int, Box]] = {}
    for f, rows in frames.items():
        for tid, box in rows:
            tracks.setdefault(tid, {})[f] = tuple(map(float, box))
    start = {t: min(v) for t, v in tracks.items()}
    end = {t: max(v) for t, v in tracks.items()}
    last_frame = max(frames) if frames else 0
    max_frames = max(1, round(params.max_contact_seconds * fps))

    segments: dict[int, list[tuple[int, int]]] = {}   # raw id -> [(from_frame, raw id it now continues)]
    group_frames: dict[int, set[int]] = {}             # carrier id -> frames where its box is a contact_group
    estimates: list[OutputBox] = []
    events: list[ContactEvent] = []
    consumed: set[int] = set()                         # tracks already explained (absorbed or used as a release)

    def relabel(tid: int, from_frame: int, target: int) -> None:
        segments.setdefault(tid, []).append((from_frame, target))

    def ended_near(f0: int) -> list[int]:
        return [t for t in tracks if f0 - params.absorb_gap_frames <= end[t] <= f0 - 1 and end[t] < last_frame and t not in consumed]

    for f0 in sorted(frames):
        for carrier, cbox0 in sorted(frames[f0]):
            if carrier in consumed:
                continue
            absorbed = [m for m in ended_near(f0) if m != carrier and covered(cbox0, tracks[m][end[m]]) >= params.cover_fraction]
            if not absorbed:
                continue
            pre_existing = start[carrier] < f0 and any(f0 - 1 - params.absorb_gap_frames <= f < f0 for f in tracks[carrier])
            if not pre_existing and len(absorbed) == 1 and start[carrier] == f0:
                # the same vehicle got a new ID: continue the old identity
                m = absorbed[0]; relabel(carrier, f0, m); consumed.add(m)
                events.append(ContactEvent("relink", f0, carrier, (m,), {"cover": round(covered(cbox0, tracks[m][end[m]]), 3)}))
                continue
            if not pre_existing and start[carrier] != f0:
                continue
            members: dict[int, Box] = {m: _relative(tracks[m][end[m]], cbox0) for m in absorbed}
            if pre_existing:
                prev = max(f for f in tracks[carrier] if f < f0)
                members[carrier] = _relative(tracks[carrier][prev], cbox0)
            if len(members) < 2:
                continue
            consumed.update(absorbed)
            events.append(ContactEvent("merge", f0, carrier, tuple(sorted(members)), {"carrier_new": not pre_existing}))
            hidden = set(absorbed) if pre_existing else set(members)
            released = False
            pending: dict[int, list[tuple[int, Box]]] = {}   # hidden vehicle -> [(frame, carrier-relative estimate)]
            assign: dict[int, int] = {}
            for f in range(f0, min(f0 + max_frames, last_frame) + 1):
                cbox = tracks[carrier].get(f)
                if cbox is None:
                    if f - max(g for g in tracks[carrier] if g < f) > params.absorb_gap_frames:
                        break
                    continue
                # release: a new track coming out of the carrier
                prev_c = tracks[carrier].get(f - 1, cbox)
                newcomers = [(n, b) for n, b in frames.get(f, []) if start[n] == f and n != carrier and n not in consumed
                             and (covered(prev_c, b) >= params.cover_fraction
                                  or max((iou(b, _place(members[m], prev_c)) for m in hidden), default=0.0) >= params.release_iou)]
                if newcomers and hidden:
                    # estimates come from the last merged box: at release the carrier box has already shrunk
                    est = {m: _place(members[m], prev_c) for m in members}
                    n, nbox = max(newcomers, key=lambda nb: max(iou(nb[1], est[m]) for m in members))
                    if pre_existing and len(members) == 2:
                        (other,) = [m for m in members if m != carrier]
                        straight = iou(cbox, est[carrier]) + iou(nbox, est[other])
                        swap = iou(cbox, est[other]) + iou(nbox, est[carrier])
                        if swap - straight >= params.swap_margin:
                            relabel(carrier, f, other); relabel(n, f, carrier); kind = "swap"
                        else:
                            relabel(n, f, other); kind = "straight"
                        assign = {carrier: n if kind == "swap" else carrier, other: carrier if kind == "swap" else n}
                    else:
                        pairs = sorted(((iou(b, est[m]), m, t) for m in members for t, b in ((carrier, cbox), (n, nbox))), reverse=True)
                        assign, used = {}, set()
                        for _, m, t in pairs:
                            if m not in assign and t not in used:
                                assign[m] = t; used.add(t)
                        for m, t in assign.items():
                            relabel(t, f, m)
                        kind = "assigned"
                    consumed.add(n); released = True
                    events.append(ContactEvent("release", f, carrier, tuple(sorted(members)), {"new_track": n, "how": kind,
                                               "assignment": {str(m): t for m, t in assign.items()}}))
                    # released: each hidden vehicle moves in a straight line from its last own box to its box at release
                    for m, est_frames in pending.items():
                        if m not in assign:
                            continue
                        b0, f_a = tracks[m][end[m]], end[m]
                        b1 = cbox if assign[m] == carrier else nbox
                        for g, _ in est_frames:
                            w = (g - f_a) / (f - f_a)
                            estimates.append(OutputBox(g, m, tuple(x + w * (y - x) for x, y in zip(b0, b1)), "contact_estimated", carrier))
                    break
                if not pre_existing:
                    group_frames.setdefault(carrier, set()).add(f)
                for m in sorted(hidden):
                    if m != carrier:
                        pending.setdefault(m, []).append((f, _place(members[m], cbox)))
            if not released:
                # unresolved: keep carrier-relative estimates only if the carrier stood still (vehicles stopped together)
                seen = [tracks[carrier][g] for g in sorted(tracks[carrier]) if f0 <= g <= f0 + max_frames]
                cx = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in seen]
                width = float(np.median([b[2] - b[0] for b in seen]))
                drift = max(np.hypot(x - cx[0][0], y - cx[0][1]) for x, y in cx)
                secs = max(len(seen) / fps, 1 / fps)
                still = drift <= params.stationary_widths_per_second * width * max(secs, 1.0)
                if still:
                    estimates.extend(OutputBox(g, m, b, "contact_estimated", carrier) for m, rows in pending.items() for g, b in rows)
                events.append(ContactEvent("unresolved", f0, carrier, tuple(sorted(members)), {"stationary": bool(still)}))

    def identity(tid: int, f: int, depth: int = 0) -> int:
        seg = [(fr, t) for fr, t in segments.get(tid, []) if fr <= f]
        if not seg or seg[-1][1] == tid or depth > 50:
            return tid
        fr, target = seg[-1]
        return identity(target, fr - 1, depth + 1)   # the identity the target carried just before the handover

    out = [OutputBox(f, identity(t, f), b, "contact_group" if f in group_frames.get(t, ()) else "observed", t)
           for t, v in tracks.items() for f, b in v.items()]
    out += [OutputBox(e.frame, identity(e.track_id, e.frame), e.box, e.state, e.source_track_id) for e in estimates]
    return tuple(sorted(out, key=lambda o: (o.frame, o.track_id, o.state))), tuple(events)
