"""P05-05 (+ P05-03 ground contact): validate the frozen movement analysis on crash vehicles against simulator boxes.

Plan: evaluation/system-improvement-001/plans/p05-05-motion-validation.json. Pipeline under test: cached crash-window
detections -> BoT-SORT (configs/botsort_crash_window.json) -> interpolate_short_gaps -> bottom-centre Observation ->
smooth_tracks -> analyze_segment, with configs/movement.json unchanged and an identity (image-space) calibration.
"""
from __future__ import annotations

import argparse, hashlib, json, math, sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from phase_three_crash_window import load_clips  # noqa: E402
from minivision_reconstruct.domain.models import CalibrationDocument, RawDetection  # noqa: E402
from minivision_reconstruct.movement.motion import MotionContext, analyze_segment  # noqa: E402
from minivision_reconstruct.movement.pipeline import load_movement_config  # noqa: E402
from minivision_reconstruct.movement.smoothing import smooth_tracks  # noqa: E402
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector  # noqa: E402
from minivision_reconstruct.perception.track_states import interpolate_short_gaps  # noqa: E402
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration  # noqa: E402
from minivision_reconstruct.reconstruction.models import Observation  # noqa: E402

FLOOR = 0.05


def image_space_calibration(width: int, height: int) -> CalibrationDocument:
    return CalibrationDocument("1.0", "image-space", "p05-05", "0" * 64, width, height, "non_metric", "px", False, (), (),
                               ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), 0.0, 0.0, 0.0, 0.0, True, ())


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy; u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def foot(b):
    return ((b[0] + b[2]) / 2.0, b[3])


def run_pipeline(dets, fps, size, tracker_cfg, movement_cfg, calibration, contact_window=None):
    tracker = ByteTrackConnector(tracker_cfg); blank = np.zeros((size[1], size[0], 3), np.uint8); records = []
    for f in sorted(dets, key=int):
        raw = tuple(RawDetection(lbl, c, x1, y1, x2, y2) for x1, y1, x2, y2, c, lbl in dets[f] if c >= FLOOR)
        records += tracker.update(raw, "p05-05", "p05-05", int(f), int(f) / fps, blank)
    records = interpolate_short_gaps(tuple(records), tracker_cfg.interpolation_max_gap_frames)
    obs = []
    for r in records:
        if r.class_name not in ("person", "bicycle", "car", "motorcycle", "bus", "truck"):
            continue
        lost = r.state == "lost" or r.bbox_x1 is None
        bbox = None if lost else (r.bbox_x1, r.bbox_y1, r.bbox_x2, r.bbox_y2)
        obs.append(Observation(source_frame=r.frame_number, source_time=r.timestamp_seconds, track_id=r.track_id, class_name=r.class_name,
                               position=None if lost else foot(bbox), bbox=bbox, state=r.state, provenance="automatic",
                               detection_confidence=r.confidence))
    smoothed = smooth_tracks(tuple(obs), calibration, movement_cfg.smoothing, movement_cfg.uncertainty, "relative_units")
    context = MotionContext("p05-05", 1.0 / fps, "relative_units", True, "p05-05", contact_window)
    by_seg = defaultdict(list)
    for p in smoothed:
        if p.segment_id is not None:
            by_seg[(p.track_id, p.segment_id)].append(p)
    motion = {}
    for (tid, _), seg in by_seg.items():
        m = analyze_segment(tuple(seg), calibration, movement_cfg.motion, context)
        for p in seg:
            motion[(tid, p.source_frame)] = (m.states[p.source_frame], m.headings.get(p.source_frame))
    return records, smoothed, motion


def structural_checks(records, smoothed, fps, max_gap):
    """D3 / D4 on every point of every track (not only participants)."""
    rec = {(r.track_id, r.frame_number): r for r in records}
    issues = defaultdict(int); n = 0
    by_track = defaultdict(list)
    for p in smoothed:
        by_track[p.track_id].append(p)
    for tid, pts in by_track.items():
        pts.sort(key=lambda p: p.source_frame)
        for i, p in enumerate(pts):
            n += 1
            r = rec[(tid, p.source_frame)]
            if abs(p.source_time - p.source_frame / fps) > 1e-6:
                issues["D4_time_mismatch"] += 1
            if r.state == "lost" and p.smoothed_position is not None:
                issues["D3_position_on_lost_frame"] += 1
            if p.state == "interpolated":
                lo = i
                while lo > 0 and pts[lo - 1].state == "interpolated":
                    lo -= 1
                hi = i
                while hi + 1 < len(pts) and pts[hi + 1].state == "interpolated":
                    hi += 1
                closed = lo > 0 and hi + 1 < len(pts) and pts[lo - 1].state in ("observed", "recovered") and pts[hi + 1].state in ("observed", "recovered")
                if not closed or hi - lo + 1 > max_gap:
                    issues["D3_interpolation_not_in_short_closed_gap"] += 1
        segs = defaultdict(list)
        for p in pts:
            if p.segment_id is not None:
                segs[p.segment_id].append(p.source_frame)
        for frames in segs.values():
            if frames != list(range(frames[0], frames[0] + len(frames))):
                issues["D3_smoothing_bridges_gap"] += 1
    return n, dict(issues)


def angle(a, b):
    d = abs((a - b + 180.0) % 360.0 - 180.0)
    return d


def evaluate_clip(c, d, tracker_cfg, movement_cfg, guard=False):
    fps = float(d["fps"]); size = d["image_size"]; cal = image_space_calibration(*size)
    window = (c["impact"] / fps - 0.5, c["impact"] / fps + 0.5) if guard else None
    records, smoothed, motion = run_pipeline(d["frames"], fps, size, tracker_cfg, movement_cfg, cal, window)
    n, issues = structural_checks(records, smoothed, fps, tracker_cfg.interpolation_max_gap_frames)
    sp = {(p.track_id, p.source_frame): p for p in smoothed}
    boxes = defaultdict(list)
    for r in records:
        if r.state != "lost" and r.bbox_x1 is not None:
            boxes[r.frame_number].append((r.track_id, (r.bbox_x1, r.bbox_y1, r.bbox_x2, r.bbox_y2), r.state))
    half = movement_cfg.motion.heading_half_window_frames; win = max(1, round(movement_cfg.motion.stationary_window_seconds * fps / 2))
    lo_f, hi_f = int(d["start"]), int(d["end"]); impact = c["impact"]; rows = []
    for pid, gt in c["gt"].items():
        for f in range(lo_f, hi_f + 1):
            if f not in gt:
                continue
            g = gt[f]; t = (f - impact) / fps
            phase = "before" if -3.0 <= t < -0.5 else "contact" if -0.5 <= t <= 0.5 else "after" if 0.5 < t <= 2.0 else None
            best = max(((iou(b, g), tid, st) for tid, b, st in boxes.get(f, [])), default=(0.0, None, None))
            if best[0] < 0.5 or phase is None:
                continue
            tid, st = best[1], best[2]; p = sp.get((tid, f))
            if p is None or p.smoothed_position is None:
                continue
            row = {"clip": c["clip"], "type": c["type"], "participant": pid, "frame": f, "phase": phase, "track_state": st}
            # reference motion
            if f - half in gt and f + half in gt:
                a, b = foot(gt[f - half]), foot(gt[f + half]); dx, dy = b[0] - a[0], b[1] - a[1]
                row["ref_disp"] = math.hypot(dx, dy); row["ref_heading"] = math.degrees(math.atan2(dy, dx))
            window = [foot(gt[k]) for k in range(f - win, f + win + 1) if k in gt]
            if len(window) == 2 * win + 1:
                arr = np.asarray(window); h = g[3] - g[1]
                row["ref_at_rest"] = bool(np.hypot(*(arr - arr.mean(0)).T).max() <= max(2.0, 0.05 * h))
            state, heading = motion.get((tid, f), ("unavailable", None))
            row["state"] = state; row["heading"] = None if heading is None else heading[0]
            # ground contact (observed frames only, raw footpoint)
            if st in ("observed", "recovered"):
                rf = foot(g); tf = p.raw_position
                row["contact_err_px"] = math.hypot(tf[0] - rf[0], tf[1] - rf[1]); row["box_h"] = g[3] - g[1]
                row["unc_radius"] = p.relative_uncertainty
            rows.append(row)
    return rows, n, issues


def summarise(rows, points, issues):
    out = {"structural": {"points_checked": points, "issues": issues, "D3_D4_pass": not issues}}
    mv = [r for r in rows if r.get("heading") is not None and r.get("ref_disp", 0) >= 3.0]
    errs = np.asarray([angle(r["heading"], r["ref_heading"]) for r in mv])
    moving_ref = [r for r in rows if r.get("ref_disp", 0) >= 3.0]
    out["D1_direction"] = {"frames": len(mv), "median_deg": round(float(np.median(errs)), 2) if len(errs) else None,
                           "p90_deg": round(float(np.percentile(errs, 90)), 2) if len(errs) else None,
                           "within_30_deg": round(float(np.mean(errs <= 30)), 4) if len(errs) else None,
                           "reversed_share": round(float(np.mean(errs > 135)), 4) if len(errs) else None,
                           "heading_available_on_ref_moving": round(len(mv) / max(1, len(moving_ref)), 4)}
    out["D1_direction"]["pass"] = bool(len(errs) and out["D1_direction"]["median_deg"] <= 15 and out["D1_direction"]["reversed_share"] <= 0.02)
    by = defaultdict(list)
    for r, e in zip(mv, errs):
        by[r["phase"]].append(e); by[r["type"]].append(e)
    out["D1_direction"]["median_by_group"] = {k: round(float(np.median(v)), 1) for k, v in sorted(by.items())}
    out["D1_direction"]["reversed_by_group"] = {k: round(float(np.mean(np.asarray(v) > 135)), 4) for k, v in sorted(by.items())}
    st = [r for r in rows if r["state"] == "stopped" and "ref_at_rest" in r]
    rest = [r for r in rows if r.get("ref_at_rest")]
    out["D2_stopped"] = {"frames_labelled_stopped": len(st), "truly_at_rest": round(float(np.mean([r["ref_at_rest"] for r in st])), 4) if st else None,
                         "recall_of_at_rest": round(float(np.mean([r["state"] == "stopped" for r in rest])), 4) if rest else None,
                         "state_on_at_rest": {s: sum(r["state"] == s for r in rest) for s in ("stopped", "moving", "turning", "unknown", "unavailable")}}
    out["D2_stopped"]["pass"] = bool(st) and out["D2_stopped"]["truly_at_rest"] >= 0.95
    mat = [r for r in st if "box_h" in r and r.get("ref_disp", 0) / r["box_h"] > 0.1]
    out["D2_stopped"]["material_error_share"] = round(len(mat) / len(st), 4) if st else None   # amendment 1 rule: <= 1%
    out["D2_stopped"]["material_pass"] = bool(st) and len(mat) / len(st) <= 0.01
    g = {}
    for ph in ("before", "contact", "after"):
        rr = [r for r in rows if r["phase"] == ph and "contact_err_px" in r]
        if rr:
            g[ph] = {"frames": len(rr), "covered": round(float(np.mean([r["contact_err_px"] <= r["unc_radius"] for r in rr])), 4),
                     "median_err_over_height": round(float(np.median([r["contact_err_px"] / r["box_h"] for r in rr])), 4),
                     "p90_err_over_height": round(float(np.percentile([r["contact_err_px"] / r["box_h"] for r in rr], 90)), 4)}
    out["G1_contact_point"] = {**g, "pass": bool(g) and all(v["covered"] >= 0.90 for v in g.values())}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True); ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--sets", nargs="+", required=True, help="participants.json:subset.csv:split:cache_dir")
    ap.add_argument("--movement-config", type=Path, default=Path("configs/movement.json")); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--contact-guard", action="store_true", help="amendment 1: known crash time, +-0.5 s contact window")
    a = ap.parse_args(); repo = a.repository
    if a.output.exists():
        raise FileExistsError(a.output)
    tracker_cfg = load_tracker_configuration(repo / "configs/botsort_crash_window.json")
    movement_cfg = load_movement_config(repo / a.movement_config)
    rows, points, issues = [], 0, defaultdict(int)
    for spec in a.sets:
        p, sub, split, cache = spec.split(":")
        files = {q.name.split(".")[0]: q for q in (Path(cache) / "yolov8x@1280").glob("*.json")}
        for c in load_clips(repo, Path(p), Path(sub), split):
            d = json.loads(files[c["clip"]].read_text())
            r, n, iss = evaluate_clip(c, d, tracker_cfg, movement_cfg, a.contact_guard)
            rows += r; points += n
            for k, v in iss.items():
                issues[k] += v
        print(split, "clips done", flush=True)
    summary = summarise(rows, points, dict(issues))
    print(json.dumps(summary, indent=1))
    a.output.mkdir(parents=True)
    (a.output / "summary.json").write_text(json.dumps({"plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(),
                                                       "movement_config_sha256": hashlib.sha256((repo / a.movement_config).read_bytes()).hexdigest(),
                                                       "sets": a.sets, "contact_guard": a.contact_guard, **summary}, indent=1))
    with (a.output / "frames.jsonl").open("w") as s:
        for r in rows:
            s.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
