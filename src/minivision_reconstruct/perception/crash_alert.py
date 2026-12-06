"""P04-08 product step: crash-alert proposals from the A6 alert model plus the track-evidence verifier.

Adopted on 2026-12-06 (outputs/accuracy-improvement/phase-4-008/RESULTS.md). On 21.46 h of fresh highway traffic it gave
1.44 false alerts per camera-hour (A6 alone: 4.33), and on 40 development crash clips 29 on time / 7 early / 4 missed.

This module reproduces the evaluated research pipeline step by step; the configuration is
``configs/crash_alert_p04_08.json``:

1. **Windows.** 2.0 s windows of 16 frames every 0.5 s. Each sample time takes the nearest native frame, the lowest
   index on a tie. Time = frame index / the container frame rate (scripts/phase_four_features.py).
2. **A6 window score.** YOLOv8n finds vehicles on each window's middle frame. Up to 2 pair or single crops plus 8 fixed
   tiles become 16 x 224 x 224 clips. A6 (fine-tuned MViT-V2-S) scores every crop, and the window score is the highest
   crop probability (scripts/phase_four_crops.py with --checkpoint).
3. **Stage 1.** A run of windows scoring at least 0.823 is a candidate. Its time is the centre of its first window, and
   its hot box is the best crop of its peak window.
4. **Track evidence.** YOLOv8x at 1280 px with BoT-SORT (crash-window settings) tracks every native frame from 4 s
   before to 5 s after the candidate, with a fresh tracker for each candidate (p04_07_track.py).
5. **Verifier.** A frozen logistic regression on 9 track features and 13 score features. A candidate is confirmed if
   its probability is at least 0.3704.

Every candidate is written out with its features and verifier probability. Every confirmed candidate also becomes a
``collision_candidate`` proposal citing source time, source frame and hot box, with review status ``proposal``. It is
never a finding, never fault and never a confirmed crash. Missing input is reported as such, never as "no crash".
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import cv2
import numpy as np

from minivision_reconstruct.domain.errors import TrackingError, TrackingRunExistsError
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.tracking_workflow import _load_case_manifest, _verify_evidence_hash

CRASH_ALERT_SCHEMA = "1.0"
PRODUCER = "crash-alert-p04-08"
TRACK_FEATURES = ["n_relevant", "max_pair_iou", "min_pair_gap", "max_decel", "n_stopped_after", "max_turn", "max_shape_change", "vanished", "coverage"]
SCORE_FEATURES = ["peak", "run_len", "before_mean", "before_max", "after_mean", "after_max", "hot_crops", "hot_pair_frac", "hot_single_frac",
                  "hot_tile_frac", "top_iou_1s", "top_iou_2s", "rise"]
CHUNK = 120  # windows per decoding chunk (bounded memory, as the research reader)


class CrashAlertError(ValueError):
    """The crash-alert step cannot run as configured (missing or altered model file, unreadable clip)."""


# --------------------------------------------------------------------------------------------------------- configuration

@dataclass(frozen=True)
class CrashAlertConfiguration:
    raw: dict[str, Any]
    root: Path
    sha256: str

    def path(self, relative: str) -> Path:
        p = Path(relative)
        return p if p.is_absolute() else self.root / p

    @property
    def stage1_threshold(self) -> float:
        return float(self.raw["stage1_threshold"])

    @property
    def verifier_threshold(self) -> float:
        return float(self.raw["verifier"]["threshold"])

    @property
    def device(self) -> str:
        return str(self.raw.get("device", "cpu"))


def load_crash_alert_configuration(path: Path, root: Path | None = None) -> CrashAlertConfiguration:
    """Load and check the frozen configuration. Model files are verified by SHA-256 when the models are loaded."""
    data = path.read_bytes()
    raw = json.loads(data)
    v = raw["verifier"]
    if v["feature_names"] != TRACK_FEATURES + SCORE_FEATURES:
        raise CrashAlertError("The verifier's feature order differs from the evaluated one.")
    if not (len(v["weights"]) == len(v["mu"]) == len(v["sd"]) == 22):
        raise CrashAlertError("The verifier needs 22 weights, means and scales.")
    return CrashAlertConfiguration(raw, (root or path.resolve().parents[1]), hashlib.sha256(data).hexdigest())


def _checked(cfg: CrashAlertConfiguration, block: dict[str, Any]) -> Path:
    p = cfg.path(block["weights_path"])
    if not p.is_file():
        raise CrashAlertError(f"Model file missing: {p}")
    if sha256_file(p) != block["weights_sha256"]:
        raise CrashAlertError(f"Model file {p.name} differs from the evaluated one (SHA-256 mismatch).")
    return p


# ------------------------------------------------------------------------------------------------------------- windows

def video_frame_count(path: Path) -> tuple[int, float, tuple[int, int]]:
    """(decoded frame count, container frame rate, (width, height)). Decodes the whole clip once to count exactly."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise CrashAlertError(f"OpenCV could not open '{path}'.")
    fps = float(cap.get(cv2.CAP_PROP_FPS)); size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    n = 0
    while cap.grab():
        n += 1
    cap.release()
    if n < 2 or not fps > 0:
        raise CrashAlertError(f"'{path.name}' has no usable frames or frame rate.")
    return n, fps, size


def window_plan(n_frames: int, fps: float, length: float = 2.0, frames: int = 16, stride: float = 0.5) -> list[tuple[float, list[int]]]:
    """(start seconds, 16 native frame indices) per window, exactly as scripts/phase_four_features.py."""
    times = np.arange(n_frames) / fps
    duration = times[-1] + (times[1] - times[0])
    starts = np.arange(0.0, max(duration - length, 0.0) + 1e-9, stride)
    return [(float(s), [int(np.abs(times - t).argmin()) for t in s + np.arange(frames) * length / frames]) for s in starts]


class _ForwardReader:
    """Forward-only RGB reader; frames shared by overlapping chunks are kept from the previous chunk."""

    def __init__(self, path: Path):
        self.cap, self.i, self.buf = cv2.VideoCapture(str(path)), 0, {}

    def get(self, needed: set[int]) -> dict[int, np.ndarray]:
        out, last = {i: self.buf[i] for i in needed if i in self.buf}, max(needed)
        while self.i <= last:
            ok, img = self.cap.read()
            if not ok:
                break
            if self.i in needed:
                out[self.i] = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            self.i += 1
        if len(out) != len(needed):
            raise CrashAlertError(f"decoded {len(out)} of {len(needed)} needed frames")
        self.buf = out
        return out

    def close(self) -> None:
        self.cap.release()


def _square(cx: float, cy: float, side: float, w: int, h: int) -> list[int]:
    side = int(min(max(side, 160), h, w))
    x1 = int(min(max(cx - side / 2, 0), w - side)); y1 = int(min(max(cy - side / 2, 0), h - side))
    return [x1, y1, x1 + side, y1 + side]


def crop_proposals(boxes: list[list[float]], w: int, h: int) -> list[tuple[str, list[int]]]:
    """Up to 2 pair crops (closest vehicle pairs) or 2 single crops, plus 8 fixed tiles (phase_four_crops.proposals)."""
    crops: list[tuple[str, list[int]]] = []
    if len(boxes) >= 2:
        pairs = []
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2])); dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
                hm = ((a[3] - a[1]) + (b[3] - b[1])) / 2
                pairs.append((math.hypot(dx, dy) / max(hm, 1.0), i, j))
        for _, i, j in sorted(pairs)[:2]:
            a, b = boxes[i], boxes[j]; u = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
            crops.append(("pair", _square((u[0] + u[2]) / 2, (u[1] + u[3]) / 2, 1.5 * max(u[2] - u[0], u[3] - u[1]), w, h)))
    else:
        for a in sorted(boxes, key=lambda q: -(q[2] - q[0]) * (q[3] - q[1]))[:2]:
            crops.append(("single", _square((a[0] + a[2]) / 2, (a[1] + a[3]) / 2, 3 * max(a[2] - a[0], a[3] - a[1]), w, h)))
    s = h // 2
    for y in (0, h - s):
        for k in range(4):
            x = int(round(k * (w - s) / 3))
            crops.append(("tile", [x, y, x + s, y + s]))
    return crops


def _load_a6(cfg: CrashAlertConfiguration, device: str):
    import torch
    from torchvision.models.video import mvit_v2_s

    block = cfg.raw["alert_model"]
    ck = torch.load(_checked(cfg, block), map_location="cpu", weights_only=True)
    if ck.get("encoder") != "mvit":
        raise CrashAlertError("The alert-model checkpoint is not the evaluated MViT encoder.")
    model = mvit_v2_s(weights=None); model.head = torch.nn.Identity()
    model.load_state_dict(ck["encoder_state"])
    head = torch.nn.Linear(int(ck["dim"]), 1); head.load_state_dict(ck["head_state"])
    return torch.nn.Sequential(copy.deepcopy(model), head).eval().to(device)


def score_windows(video: Path, plan: list[tuple[float, list[int]]], cfg: CrashAlertConfiguration, device: str) -> list[dict[str, Any]]:
    """Per window: start, score (max crop probability) and crops [(probability, type, box)]."""
    import torch
    from ultralytics import YOLO

    a6 = _load_a6(cfg, device)
    prop = cfg.raw["crop_proposals"]; det = YOLO(str(_checked(cfg, prop)))
    side = int(cfg.raw["alert_model"]["crop_side"])
    norm = cfg.raw["alert_model"]["normalisation"]
    mean = torch.tensor(norm["mean"]).view(1, 3, 1, 1, 1); std = torch.tensor(norm["std"]).view(1, 3, 1, 1, 1)
    reader = _ForwardReader(video); out: list[dict[str, Any]] = []
    try:
        for c0 in range(0, len(plan), CHUNK):
            chunk = plan[c0:c0 + CHUNK]
            frames = reader.get({i for _, fr in chunk for i in fr})
            h, w = next(iter(frames.values())).shape[:2]
            res = det.predict([np.ascontiguousarray(frames[fr[8]][:, :, ::-1]) for _, fr in chunk], imgsz=prop["inference_image_size"],
                              conf=prop["confidence_threshold"], classes=prop["classes"], device=device, verbose=False)
            for (start, fr), pr in zip(chunk, res):
                vb = pr.boxes.xyxy.cpu().numpy().tolist() if pr.boxes is not None else []
                props = crop_proposals(vb, w, h)
                batch = np.stack([np.stack([cv2.resize(frames[i][c[1]:c[3], c[0]:c[2]], (side, side), interpolation=cv2.INTER_AREA) for i in fr])
                                  for _, c in props])
                x = torch.from_numpy(batch).float().div(255).permute(0, 4, 1, 2, 3)
                with torch.inference_mode():
                    logit = a6(((x - mean) / std).to(device)).float().cpu().numpy()[:, 0]
                p = 1 / (1 + np.exp(-logit.astype(np.float16).astype(np.float32)))  # research stored float16 logits
                crops = [(float(s), t, c) for s, (t, c) in zip(p, props)]
                out.append({"start": start, "frames": fr, "score": max((c[0] for c in crops), default=0.0), "crops": crops})
    finally:
        reader.close()
    return out


# ------------------------------------------------------------------------------------------------- stage 1 and features

def stage1_runs(items: list[dict[str, Any]], thr: float) -> list[list[int]]:
    out, run = [], None
    for k, it in enumerate(items):
        if it["score"] >= thr:
            run = [k] if run is None else run + [k]
        elif run is not None:
            out.append(run); run = None
    if run is not None:
        out.append(run)
    return out


def hot_box(items: list[dict[str, Any]], run: list[int]) -> list[int] | None:
    peak = max(run, key=lambda k: items[k]["score"]); crops = items[peak]["crops"]
    return max(crops, key=lambda c: c[0])[2] if crops else None


def _iou(a, b) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1); u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def score_features(items: list[dict[str, Any]], run: list[int], thr: float) -> list[float]:
    """The 13 score-pattern features (p04_06_verifier.features)."""
    t0 = items[run[0]]["start"] + 1.0
    peak = items[max(run, key=lambda k: items[k]["score"])]

    def ws(lo, hi):
        return [it["score"] for it in items if lo <= it["start"] + 1.0 - t0 <= hi]
    before, after, prev2 = ws(-3, -1), ws(1, 3), ws(-2, -0.5)
    hot = [c for c in peak["crops"] if c[0] >= thr]
    top = max(peak["crops"], key=lambda c: c[0])[2] if peak["crops"] else None

    def top_iou(dt):
        tgt = peak["start"] + dt
        later = [it for it in items if abs(it["start"] - tgt) < 0.26 and it["crops"]]
        if top is None or not later:
            return 0.0
        return _iou(top, max(later[0]["crops"], key=lambda c: c[0])[2])
    n_hot = max(len(hot), 1)
    return [float(v) for v in (
        peak["score"], len(run), np.mean(before) if before else 0.0, max(before, default=0.0), np.mean(after) if after else 0.0,
        max(after, default=0.0), len(hot), sum(c[1] == "pair" for c in hot) / n_hot, sum(c[1] == "single" for c in hot) / n_hot,
        sum(c[1] == "tile" for c in hot) / n_hot, top_iou(1.0), top_iou(2.0), peak["score"] - (np.mean(prev2) if prev2 else 0.0))]


def track_features(rec: dict[str, Any]) -> list[float]:
    """The 9 track-evidence features (p04_07_verifier.track_features)."""
    fps, t = rec["fps"], rec["time"]
    W, H = rec["image_size"] or (1, 1)
    hb = rec["hot_box"]; bw, bh = hb[2] - hb[0], hb[3] - hb[1]
    region = (hb[0] - 0.25 * bw, hb[1] - 0.25 * bh, hb[2] + 0.25 * bw, hb[3] + 0.25 * bh)
    tracks: dict[int, list] = defaultdict(list)
    for f, tid, _cl, _cf, *box in rec["tracks"]:
        tracks[tid].append((f / fps - t, box))
    for v in tracks.values():
        v.sort(key=lambda q: q[0])

    def bc(b):
        return ((b[0] + b[2]) / 2, b[3])

    def inside(p):
        return region[0] <= p[0] <= region[2] and region[1] <= p[1] <= region[3]
    rel = {k: v for k, v in tracks.items() if any(-1 <= s <= 2 and inside(bc(b)) for s, b in v)}

    def height(v):
        return float(np.median([b[3] - b[1] for _, b in v])) or 1.0

    def seg(v, lo, hi):
        return [(s, b) for s, b in v if lo <= s <= hi]

    def speed(pts, h):
        if len(pts) < 2:
            return None
        d = [math.dist(bc(b1), bc(b0)) / max(s1 - s0, 1e-6) for (s0, b0), (s1, b1) in zip(pts, pts[1:])]
        return float(np.median(d)) / h

    def direction(pts):
        (x0, y0), (x1, y1) = bc(pts[0][1]), bc(pts[-1][1])
        return math.atan2(y1 - y0, x1 - x0) if (x1 - x0) or (y1 - y0) else None

    def aspect(pts):
        return float(np.median([(b[2] - b[0]) / max(b[3] - b[1], 1e-6) for _, b in pts]))
    max_iou, min_gap = 0.0, 10.0
    by_frame: dict[int, list] = defaultdict(list)
    for k, v in rel.items():
        h = height(v)
        for s, b in v:
            if -1 <= s <= 2:
                by_frame[round(s * fps)].append((k, b, h))
    for items in by_frame.values():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (_, a, ha), (_, b, hb_) = items[i], items[j]
                max_iou = max(max_iou, _iou(a, b)); min_gap = min(min_gap, math.dist(bc(a), bc(b)) / ((ha + hb_) / 2))
    max_decel = max_turn = max_shape = 0.0; stopped = vanished = 0
    for v in rel.values():
        h = height(v); before = seg(v, -2, 0)
        if len(before) < 5:
            continue
        vb = speed(before, h)
        if vb is None or vb < 0.5:
            continue
        after = seg(v, 0.5, 2.5); va = speed(after, h) if after else None
        max_decel = max(max_decel, (vb - (va or 0.0)) / vb)
        late = seg(v, 2, 5)
        if len(late) >= 10 and (speed(late, h) or 0.0) < 0.15:
            stopped += 1
        if va is not None and va >= 0.3:
            d0, d1 = direction(before), direction(after)
            if d0 is not None and d1 is not None:
                max_turn = max(max_turn, math.degrees(abs((d1 - d0 + math.pi) % (2 * math.pi) - math.pi)))
        if after:
            max_shape = max(max_shape, abs(math.log(max(aspect(after), 1e-6) / max(aspect(before), 1e-6))))
        last_s, last_b = v[-1]
        if 0 <= last_s <= 2 and min(last_b[0], last_b[1], W - last_b[2], H - last_b[3]) > 0.05 * min(W, H):
            vanished += 1
    coverage = rec["frames_present"] / round(9.0 * fps)
    return [float(v) for v in (len(rel), max_iou, min_gap, min(max_decel, 1.0), stopped, max_turn, max_shape, vanished, min(coverage, 1.0))]


def verifier_probability(cfg: CrashAlertConfiguration, x: list[float]) -> float:
    v = cfg.raw["verifier"]
    z = (np.array(x, float) - np.array(v["mu"])) / np.array(v["sd"])
    return float(1 / (1 + np.exp(-(z @ np.array(v["weights"]) + v["bias"]))))


# ------------------------------------------------------------------------------------------------------------ tracking

def _tracker_yaml(config: Path, path: Path) -> None:
    c = json.loads(config.read_text())
    keys = ["tracker_type", "track_high_thresh", "track_low_thresh", "new_track_thresh", "track_buffer", "match_thresh", "fuse_score",
            "gmc_method", "proximity_thresh", "appearance_thresh", "with_reid"]
    lines = [f"{k}: {json.dumps(c[k]) if not isinstance(c[k], str) else c[k]}" for k in keys] + ["model: auto"]
    path.write_text("\n".join(lines).replace("gmc_method: none", "gmc_method: None").replace(": false", ": False").replace(": true", ": True") + "\n")


def track_candidates(video: Path, fps: float, candidates: list[dict[str, Any]], cfg: CrashAlertConfiguration, device: str,
                     workdir: Path) -> list[dict[str, Any]]:
    """Track [t-4 s, t+5 s] around each candidate, a fresh tracker each time; records in the P04-07 format."""
    from ultralytics import YOLO

    tr = cfg.raw["tracking"]
    model = YOLO(str(_checked(cfg, tr)))
    yaml = workdir / "botsort_crash_window.yaml"; _tracker_yaml(cfg.path(tr["tracker_configuration"]), yaml)
    before, after = float(tr["before_seconds"]), float(tr["after_seconds"])
    spans = [(max(0, int((c["time"] - before) * fps)), int((c["time"] + after) * fps) + 1) for c in candidates]
    cap, i, buf, records = cv2.VideoCapture(str(video)), 0, {}, []
    try:
        for c, (lo, hi) in sorted(zip(candidates, spans), key=lambda q: q[1][0]):
            buf = {k: f for k, f in buf.items() if k >= lo}
            while i < hi:
                ok, img = cap.read()
                if not ok:
                    break
                if i >= lo:
                    buf[i] = img
                i += 1
            if getattr(model, "predictor", None) is not None and hasattr(model.predictor, "trackers"):
                for t in model.predictor.trackers:
                    t.reset()
            rows, size, present = [], None, 0
            for f in range(lo, hi):
                if f not in buf:
                    continue
                img = buf[f]; size = [img.shape[1], img.shape[0]]; present += 1
                r = model.track(img, persist=True, tracker=str(yaml), imgsz=tr["inference_image_size"], conf=tr["confidence_threshold"],
                                classes=tr["classes"], half=device != "cpu", device=device, verbose=False)[0]
                if r.boxes is not None and r.boxes.id is not None:
                    for tid, cl, cf, b in zip(r.boxes.id.int().tolist(), r.boxes.cls.int().tolist(), r.boxes.conf.tolist(), r.boxes.xyxy.tolist()):
                        rows.append([f, tid, cl, round(cf, 3)] + [round(v, 1) for v in b])
            records.append({"time": c["time"], "fps": fps, "first_frame": lo, "last_frame": hi - 1, "frames_present": present,
                            "image_size": size, "hot_box": c["hot_box"], "tracks": rows})
    finally:
        cap.release()
    order = {c["time"]: k for k, c in enumerate(candidates)}
    return sorted(records, key=lambda r: order[r["time"]])


# ------------------------------------------------------------------------------------------------------------- analysis

@dataclass(frozen=True)
class CrashAlertAnalysis:
    fps: float
    frames: int
    image_size: tuple[int, int]
    windows: list[dict[str, Any]]
    candidates: list[dict[str, Any]]


def analyse_video(video: Path, cfg: CrashAlertConfiguration, workdir: Path, device: str | None = None) -> CrashAlertAnalysis:
    """Run the whole evaluated pipeline on one clip. Candidates carry features, verifier probability and the decision."""
    device = device or cfg.device
    n, fps, size = video_frame_count(video)
    am = cfg.raw["alert_model"]
    plan = window_plan(n, fps, am["window_seconds"], am["window_frames"], am["stride_seconds"])
    if not plan:
        raise CrashAlertError(f"'{video.name}' is shorter than one {am['window_seconds']} s window.")
    windows = score_windows(video, plan, cfg, device)
    thr = cfg.stage1_threshold
    cands = []
    for run in stage1_runs(windows, thr):
        cands.append({"time": windows[run[0]]["start"] + 1.0, "run": run, "hot_box": hot_box(windows, run),
                      "peak_score": max(windows[k]["score"] for k in run), "score_features": score_features(windows, run, thr)})
    for c, rec in zip(cands, track_candidates(video, fps, cands, cfg, device, workdir) if cands else []):
        c["track_features"] = track_features(rec)
        c["frames_tracked"] = rec["frames_present"]; c["track_rows"] = len(rec["tracks"])
        c["verifier_probability"] = verifier_probability(cfg, c["track_features"] + c["score_features"])
        c["confirmed"] = c["verifier_probability"] >= cfg.verifier_threshold
    return CrashAlertAnalysis(fps, n, size, windows, cands)


def proposals(analysis: CrashAlertAnalysis, cfg: CrashAlertConfiguration) -> list[dict[str, Any]]:
    """Confirmed candidates as collision_candidate proposals (never findings, never fault)."""
    out = []
    for k, c in enumerate(c for c in analysis.candidates if c.get("confirmed")):
        out.append({"proposal_id": f"crash-alert-{k + 1:03d}", "event_type": "collision_candidate", "producer": PRODUCER,
                    "review_status": "proposal", "source_time_seconds": round(c["time"], 3),
                    "source_frame": int(round(c["time"] * analysis.fps)), "hot_box": c["hot_box"], "image_size": list(analysis.image_size),
                    "verifier_probability": round(c["verifier_probability"], 4), "alert_score": round(c["peak_score"], 4),
                    "evidence": dict(zip(TRACK_FEATURES + SCORE_FEATURES, (round(v, 4) for v in c["track_features"] + c["score_features"]))),
                    "meaning": "The alert model and its track check both point to a possible collision at this source time. "
                               "An officer must review the footage; this is not a finding and says nothing about fault."})
    return out


@dataclass(frozen=True)
class CrashAlertResult:
    run_directory: Path
    windows: int
    candidates: int
    proposals: int
    processing_seconds: float


def run_crash_alert(cases_root: Path, case_id: str, run_id: str, cfg: CrashAlertConfiguration, device: str | None = None) -> CrashAlertResult:
    """Write analysis/crash_alert/<run_id>/ for a preserved case clip: windows, candidates, proposals and a manifest."""
    case_directory = cases_root / case_id
    manifest = _load_case_manifest(case_directory, case_id)
    evidence_path = case_directory / manifest.preserved_relative_path.split("/", 1)[1]
    _verify_evidence_hash(evidence_path, manifest, case_id)
    run_directory = case_directory / "analysis" / "crash_alert" / run_id
    if run_directory.exists():
        raise TrackingRunExistsError(f"Crash-alert run '{run_id}' already exists for case '{case_id}'.")
    run_directory.parent.mkdir(parents=True, exist_ok=True)
    started = perf_counter()
    with TemporaryDirectory(prefix=".crash-alert-", dir=run_directory.parent) as temporary:
        staged = Path(temporary)
        try:
            analysis = analyse_video(evidence_path, cfg, staged, device)
        except CrashAlertError as error:
            raise TrackingError(str(error)) from error
        (staged / "botsort_crash_window.yaml").unlink(missing_ok=True)
        with (staged / "windows.jsonl").open("x", encoding="utf-8") as stream:
            for w in analysis.windows:
                stream.write(json.dumps({"start_seconds": w["start"], "frames": w["frames"], "score": round(w["score"], 6),
                                         "crops": [[round(s, 6), t, b] for s, t, b in w["crops"]]}) + "\n")
        cands = [{"source_time_seconds": c["time"], "windows": [c["run"][0], c["run"][-1]], "hot_box": c["hot_box"], "peak_score": c["peak_score"],
                  "score_features": c["score_features"], "track_features": c.get("track_features"), "frames_tracked": c.get("frames_tracked"),
                  "verifier_probability": c.get("verifier_probability"), "confirmed": c.get("confirmed", False)} for c in analysis.candidates]
        (staged / "candidates.json").write_text(json.dumps({"feature_names": TRACK_FEATURES + SCORE_FEATURES, "candidates": cands}, indent=2) + "\n")
        props = proposals(analysis, cfg)
        (staged / "proposals.json").write_text(json.dumps({"schema_version": CRASH_ALERT_SCHEMA, "producer": PRODUCER, "proposals": props,
                                                           "rule": cfg.raw["output_rule"]}, indent=2) + "\n")
        duration = analysis.frames / analysis.fps
        run_manifest = {"schema_version": CRASH_ALERT_SCHEMA, "kind": "crash_alert", "case_id": case_id, "run_id": run_id, "producer": PRODUCER,
                        "evidence_sha256": manifest.preserved_sha256, "configuration_sha256": cfg.sha256, "plan_sha256": cfg.raw["plan_sha256"],
                        "device": device or cfg.device, "frame_rate": analysis.fps, "frames": analysis.frames, "duration_seconds": round(duration, 3),
                        "image_size": list(analysis.image_size), "windows": len(analysis.windows), "covered_seconds": [0.0, round(analysis.windows[-1]["start"] + 2.0, 3)],
                        "stage1_threshold": cfg.stage1_threshold, "verifier_threshold": cfg.verifier_threshold,
                        "stage1_candidates": len(cands), "proposals": len(props), "measured": cfg.raw["measured"],
                        "windows_sha256": sha256_file(staged / "windows.jsonl"), "candidates_sha256": sha256_file(staged / "candidates.json"),
                        "proposals_sha256": sha256_file(staged / "proposals.json"), "processing_seconds": round(perf_counter() - started, 2),
                        "no_proposal_means": "the alert model and its track check found nothing to propose in the covered seconds; it does not show that no crash happened"}
        (staged / "run_manifest.json").write_text(json.dumps(run_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        _verify_evidence_hash(evidence_path, manifest, case_id)
        staged.rename(run_directory)
    return CrashAlertResult(run_directory, len(analysis.windows), len(cands), len(props), perf_counter() - started)
