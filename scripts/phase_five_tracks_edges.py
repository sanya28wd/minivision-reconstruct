"""P05-02b stage 1: vehicle tracks (bottom-centre) and in-box line segments from one video (plans/p05-02b-auto-calibration.json).

YOLOv8n + ultralytics BoT-SORT (ReID off, fuse_score off), confidence 0.25, vehicle classes only.
Every `--edge-every`-th processed frame: LSD segments (>= 12 px) inside boxes with confidence >= 0.5 and height >= 40 px.
Writes <output>/tracks.jsonl (frame, time, id, cls, conf, box, foot) and <output>/edges.npy (x1, y1, x2, y2, frame) and meta.json.
"""
from __future__ import annotations

import argparse, hashlib, json, tempfile
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

VEHICLES = [2, 3, 5, 7]  # COCO car, motorcycle, bus, truck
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", type=Path, required=True); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--weights", type=Path, required=True); ap.add_argument("--target-fps", type=float, required=True)
    ap.add_argument("--max-seconds", type=float, default=None); ap.add_argument("--edge-every", type=int, default=25)
    ap.add_argument("--mask", type=Path, default=None, help="optional valid-area mask (Brno video_mask.png); detections whose foot is outside are dropped")
    ap.add_argument("--device", default="cuda")
    a = ap.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    a.output.mkdir(parents=True)
    cfg = Path(tempfile.mkdtemp()) / "botsort_nofuse.yaml"; cfg.write_text(TRACKER)
    model = YOLO(str(a.weights))
    cap = cv2.VideoCapture(str(a.video)); fps = cap.get(cv2.CAP_PROP_FPS); w, h = int(cap.get(3)), int(cap.get(4))
    step = max(1, round(fps / a.target_fps)); limit = int(a.max_seconds * fps) if a.max_seconds else None
    mask = cv2.imread(str(a.mask), cv2.IMREAD_GRAYSCALE) if a.mask else None
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    edges, n_proc, idx = [], 0, -1
    with open(a.output / "tracks.jsonl", "w") as out:
        while True:
            ok = cap.grab(); idx += 1
            if not ok or (limit is not None and idx >= limit):
                break
            if idx % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            r = model.track(frame, persist=True, tracker=str(cfg), conf=0.25, classes=VEHICLES, verbose=False, device=a.device)[0]
            boxes = r.boxes
            if boxes is not None and len(boxes):
                xyxy = boxes.xyxy.cpu().numpy(); conf = boxes.conf.cpu().numpy(); cls = boxes.cls.cpu().numpy().astype(int)
                ids = boxes.id.cpu().numpy().astype(int) if boxes.id is not None else np.full(len(xyxy), -1)
                grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if n_proc % a.edge_every == 0 else None
                for b, c, k, t in zip(xyxy, conf, cls, ids):
                    foot = [float((b[0] + b[2]) / 2), float(b[3])]
                    if mask is not None:
                        fx, fy = min(int(foot[0]), w - 1), min(int(foot[1]), h - 1)
                        if mask[fy, fx] == 0:
                            continue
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
    np.save(a.output / "edges.npy", np.asarray(edges, np.float32).reshape(-1, 5))
    (a.output / "meta.json").write_text(json.dumps({"video": str(a.video), "fps": fps, "size": [w, h], "step": step, "frames_processed": n_proc,
                                                    "last_frame": idx, "edges": len(edges), "weights_sha256": hashlib.sha256(a.weights.read_bytes()).hexdigest(),
                                                    "tracker": TRACKER, "plan": "p05-02b-auto-calibration.json"}, indent=1))
    print(json.dumps({"video": a.video.name, "frames_processed": n_proc, "edges": len(edges)}), flush=True)


if __name__ == "__main__":
    main()
