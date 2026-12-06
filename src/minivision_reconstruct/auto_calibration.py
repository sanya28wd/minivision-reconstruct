"""Automatic relative road-plane calibration of a fixed camera from a long recording (P05-02b method, frozen).

Validated on BrnoCompSpeed highway views (Sochor et al., IEEE T-ITS 2018, ieeexplore 8356199): 16 of 18 views within
0.10 pair-ratio error, from the first 15 minutes of video at 12.5 fps. Not validated for intersections or short clips
(CityFlow 3 of 8). The result is relative geometry only: it never permits metric claims and is never applied
automatically. Method parameters are those of plans/p05-02b-auto-calibration.json; the code is the evaluated script's
(scripts/phase_five_auto_calibration*.py, scripts/phase_five_tracks_edges.py), checked equal by tests.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np

PARAMETERS = {"segment_points": 20, "max_rms_px": 6.0, "min_len_px": 60.0}
SAMPLE_SECONDS = 900.0          # validated: the first 15 minutes
TARGET_FPS = 12.5               # validated: 12.5 processed frames per second
EDGE_EVERY = 25
SEED = 9
VEHICLES = [2, 3, 5, 7]         # COCO car, motorcycle, bus, truck
TRACKER = """tracker_type: botsort
track_high_thresh: 0.25
track_low_thresh: 0.1
new_track_thresh: 0.25
track_buffer: 30
match_thresh: 0.8
fuse_score: False
gmc_method: none
proximity_thresh: 0.5
appearance_thresh: 0.25
with_reid: False
model: auto
"""
STATUS_LABEL = "automatically calibrated (relative) · validated on straight-road highway views only"


def straight_lines(tracks: dict[Any, list], min_len_px: float, max_rms_px: float, segment: tuple[int, int]) -> list:
    pieces = []
    for pts in tracks.values():
        p = np.asarray(pts, float)
        length, step = segment
        pieces += [p[i:i + length] for i in range(0, max(len(p) - length, 0) + 1, step)]
    lines = []
    for p in pieces:
        if len(p) < 10 or np.linalg.norm(p[-1] - p[0]) < min_len_px:
            continue
        c = p.mean(0); _u, _s, vt = np.linalg.svd(p - c); d = vt[0]; nrm = np.array([-d[1], d[0]])
        if np.sqrt(np.mean(((p - c) @ nrm) ** 2)) > max_rms_px:
            continue
        lines.append((c, d, np.cross([*c, 1.0], [*(c + d), 1.0])))
    return lines


def angle_to_vp(line: tuple, vp: np.ndarray) -> float:
    c, d, _ = line
    v = vp[:2] if abs(vp[2]) < 1e-9 else vp[:2] / vp[2] - c
    n = np.linalg.norm(v)
    if n < 1e-9:
        return 90.0
    return math.degrees(math.acos(min(1.0, abs(float(np.dot(v / n, d))))))


def ransac_vp(lines: list, rng: np.random.Generator, iters: int = 2000, tol_deg: float = 2.0) -> tuple[np.ndarray | None, list[int]]:
    best, inl = None, []
    for _ in range(iters):
        i, j = rng.choice(len(lines), 2, replace=False)
        vp = np.cross(lines[i][2], lines[j][2])
        if np.linalg.norm(vp) < 1e-12:
            continue
        vp = vp / np.linalg.norm(vp)
        cur = [k for k, line in enumerate(lines) if angle_to_vp(line, vp) < tol_deg]
        if len(cur) > len(inl):
            best, inl = vp, cur
    if best is None or len(inl) < 3:
        return None, []
    a = np.stack([lines[k][2] / np.linalg.norm(lines[k][2][:2]) for k in inl])
    return np.linalg.svd(a)[2][-1], inl


def edge_lines(edges: np.ndarray, vp1: np.ndarray, min_off_vp1: float = 15.0, min_off_vertical: float = 15.0) -> list:
    out = []
    for x1, y1, x2, y2, _ in edges:
        p, q = np.array([x1, y1]), np.array([x2, y2]); d = q - p; length = np.linalg.norm(d)
        if length < 12:
            continue
        d = d / length; c = (p + q) / 2
        if math.degrees(math.acos(min(1.0, abs(d[1])))) < min_off_vertical:
            continue
        if angle_to_vp((c, d, None), vp1) < min_off_vp1:
            continue
        out.append((c, d, np.cross([*c, 1.0], [*(c + d), 1.0])))
    return out


def calibrate(tracks: dict[Any, list], edges: np.ndarray, size: tuple[int, int], rng: np.random.Generator) -> dict[str, Any]:
    """VP1 from straight track segments, VP2 from crossing motion or vehicle edges, focal length from orthogonality."""
    w, h = size; pp = np.array([w / 2, h / 2]); rec: dict[str, Any] = {}
    seg = PARAMETERS["segment_points"]
    lines = straight_lines(tracks, PARAMETERS["min_len_px"], PARAMETERS["max_rms_px"], (seg, seg // 2))
    rec["track_segments"] = len(lines)
    vp1, in1 = ransac_vp(lines, rng) if len(lines) >= 3 else (None, [])
    if vp1 is None or abs(vp1[2]) < 1e-9:
        return {**rec, "status": "abstain: no main traffic direction"}
    rec["vp1_inliers"] = len(in1)
    v1 = vp1[:2] / vp1[2]
    rest = [line for k, line in enumerate(lines) if k not in set(in1) and angle_to_vp((line[0], line[1], None), vp1) >= 20.0]
    vp2, in2 = ransac_vp(rest, rng) if len(rest) >= 3 else (None, [])
    source = "motion"
    ok2 = vp2 is not None and len(in2) >= 20 and abs(vp2[2]) > 1e-9 and float(np.dot(v1 - pp, vp2[:2] / vp2[2] - pp)) < 0
    if not ok2:
        el = edge_lines(edges, vp1)
        rec["edge_segments"] = len(el)
        vp2, in2 = (None, [])
        if len(el) >= 3:
            best, inl = None, []
            for _ in range(4000):
                i, j = rng.choice(len(el), 2, replace=False)
                vp = np.cross(el[i][2], el[j][2])
                if np.linalg.norm(vp) < 1e-12 or abs(vp[2]) < 1e-12:
                    continue
                vp = vp / np.linalg.norm(vp)
                if float(np.dot(v1 - pp, vp[:2] / vp[2] - pp)) >= 0:
                    continue
                cur = [k for k, line in enumerate(el) if angle_to_vp(line, vp) < 2.0]
                if len(cur) > len(inl):
                    best, inl = vp, cur
            if best is not None and len(inl) >= 3:
                a = np.stack([el[k][2] / np.linalg.norm(el[k][2][:2]) for k in inl]); vp2 = np.linalg.svd(a)[2][-1]; in2 = inl
        source = "edges"
    rec.update({"vp2_source": source, "vp2_inliers": len(in2)})
    if vp2 is None or abs(vp2[2]) < 1e-9:
        return {**rec, "status": "abstain: no second direction"}
    v2 = vp2[:2] / vp2[2]
    f2 = -float(np.dot(v1 - pp, v2 - pp))
    if f2 <= 0:
        return {**rec, "status": "abstain: vanishing points inconsistent with orthogonal directions"}
    f = math.sqrt(f2)
    return {**rec, "status": "calibrated", "focal_px": round(f, 1), "vp1": [round(float(x), 1) for x in v1],
            "vp2": [round(float(x), 1) for x in v2], "principal_point": [float(pp[0]), float(pp[1])]}


def extract(video: Path, weights: Path, output: Path, device: str | None = None) -> dict[str, Any]:
    """Vehicle tracks (bottom-centre) and in-box line segments from the first 15 minutes at 12.5 fps (P05-02b stage 1)."""
    from ultralytics import YOLO

    output.mkdir(parents=True, exist_ok=False)
    cfg = output / "botsort_nofuse.yaml"; cfg.write_text(TRACKER)
    model = YOLO(str(weights))
    cap = cv2.VideoCapture(str(video)); fps = cap.get(cv2.CAP_PROP_FPS); w, h = int(cap.get(3)), int(cap.get(4))
    step = max(1, round(fps / TARGET_FPS)); limit = int(SAMPLE_SECONDS * fps)
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    edges: list[list[float]] = []; n_proc, idx = 0, -1
    kwargs = {"device": device} if device else {}
    with open(output / "tracks.jsonl", "w") as out:
        while True:
            ok = cap.grab(); idx += 1
            if not ok or idx >= limit:
                break
            if idx % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            r = model.track(frame, persist=True, tracker=str(cfg), conf=0.25, classes=VEHICLES, verbose=False, **kwargs)[0]
            boxes = r.boxes
            if boxes is not None and len(boxes):
                xyxy = boxes.xyxy.cpu().numpy(); conf = boxes.conf.cpu().numpy(); cls = boxes.cls.cpu().numpy().astype(int)
                ids = boxes.id.cpu().numpy().astype(int) if boxes.id is not None else np.full(len(xyxy), -1)
                grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if n_proc % EDGE_EVERY == 0 else None
                for b, c, k, t in zip(xyxy, conf, cls, ids):
                    foot = [float((b[0] + b[2]) / 2), float(b[3])]
                    if t >= 0:
                        out.write(json.dumps({"frame": idx, "time": round(idx / fps, 4), "id": int(t), "cls": int(k), "conf": round(float(c), 3),
                                              "box": [round(float(v), 1) for v in b], "foot": [round(v, 1) for v in foot]}) + "\n")
                    if grey is not None and c >= 0.5 and b[3] - b[1] >= 40:
                        x1, y1, x2, y2 = [int(round(v)) for v in b]; x1, y1 = max(x1, 0), max(y1, 0)
                        crop = grey[y1:y2, x1:x2]
                        if crop.size == 0:
                            continue
                        segs = lsd.detect(crop)[0]
                        if segs is None:
                            continue
                        for s in segs.reshape(-1, 4):
                            if np.hypot(s[2] - s[0], s[3] - s[1]) >= 12:
                                edges.append([s[0] + x1, s[1] + y1, s[2] + x1, s[3] + y1, idx])
            n_proc += 1
    cap.release()
    np.save(output / "edges.npy", np.asarray(edges, np.float32).reshape(-1, 5))
    meta = {"fps": fps, "size": [w, h], "step": step, "frames_processed": n_proc, "last_frame": idx, "edges": len(edges)}
    (output / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def calibrate_extract(folder: Path) -> dict[str, Any]:
    """Run the frozen calibration on an extract folder (tracks.jsonl, edges.npy, meta.json)."""
    meta = json.loads((folder / "meta.json").read_text())
    tracks: dict[int, list] = {}
    with open(folder / "tracks.jsonl") as handle:
        for line in handle:
            t = json.loads(line); tracks.setdefault(t["id"], []).append(t["foot"])
    result = calibrate(tracks, np.load(folder / "edges.npy"), tuple(meta["size"]), np.random.default_rng(SEED))
    result["tracks"] = len(tracks)
    return result
