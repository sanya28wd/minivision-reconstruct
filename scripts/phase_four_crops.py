"""P04 pilot 002 stage 1-2: crop proposals and frozen crop features (plans/p04-pilot-002.json).

Runs one shard of sources. For every pilot-001 window: detect vehicles on the middle frame (no truth used),
build up to 2 pair crops + 8 fixed tiles, and encode each 16-frame 224x224 crop with frozen R3D-18 and MViT-V2-S.
Train/select crops with a label are also saved as uint8 clips for end-to-end fine-tuning (A3).
With --checkpoint, scores crops with a fine-tuned encoder instead of writing frozen features.
"""
from __future__ import annotations

import argparse, copy, hashlib, json, math, random
from pathlib import Path

import cv2
import numpy as np
import torch
from torchvision.models.video import MViT_V2_S_Weights, mvit_v2_s, r3d_18
from ultralytics import YOLO

SIDE, VEHICLES = 224, [2, 3, 5, 7]  # COCO car, motorcycle, bus, truck
NORM = {"r3d": ((0.43216, 0.394666, 0.37645), (0.22803, 0.22145, 0.216989)), "mvit": ((0.45, 0.45, 0.45), (0.225, 0.225, 0.225))}


def label_window(r, rule: str = "base"):
    """base: pilots 001/002. onset (pilot 003): windows ending 0-1 s before impact are also negative ('not yet')."""
    if r["kind"] in ("ua", "aicity") or r["impact_time"] is None:
        return 0
    s, t = r["start"], r["impact_time"]
    if s + 0.25 <= t <= s + 1.75:
        return 1
    if s + 2.0 <= t - 1.0:
        return 0
    if rule == "onset" and s + 2.0 < t < s + 3.0:
        return 0
    return None


def is_onset_band(r):
    return r["impact_time"] is not None and r["start"] + 2.0 < r["impact_time"] < r["start"] + 3.0


class Reader:
    """Forward-only video reader so long AI City videos are decoded once in bounded memory."""
    def __init__(self, path: Path):
        self.cap, self.i, self.buf = cv2.VideoCapture(str(path)), 0, {}

    def get(self, needed: set[int]):
        # windows overlap across chunks, so frames already read for the previous chunk are reused from the buffer
        out, last = {i: self.buf[i] for i in needed if i in self.buf}, max(needed)
        while self.i <= last:
            ok, img = self.cap.read()
            if not ok:
                break
            if self.i in needed:
                out[self.i] = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            self.i += 1
        if len(out) != len(needed):
            raise ValueError(f"decoded {len(out)} of {len(needed)} needed frames")
        self.buf = out
        return out


def square(cx, cy, side, w, h):
    side = int(min(max(side, 160), h, w))
    x1 = int(min(max(cx - side / 2, 0), w - side)); y1 = int(min(max(cy - side / 2, 0), h - side))
    return [x1, y1, x1 + side, y1 + side]


def proposals(boxes, w, h):
    crops = []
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
            crops.append(("pair", square((u[0] + u[2]) / 2, (u[1] + u[3]) / 2, 1.5 * max(u[2] - u[0], u[3] - u[1]), w, h)))
    else:
        for a in sorted(boxes, key=lambda q: -(q[2] - q[0]) * (q[3] - q[1]))[:2]:
            crops.append(("single", square((a[0] + a[2]) / 2, (a[1] + a[3]) / 2, 3 * max(a[2] - a[0], a[3] - a[1]), w, h)))
    s = h // 2
    for y in (0, h - s):
        for k in range(4):
            x = int(round(k * (w - s) / 3))
            crops.append(("tile", [x, y, x + s, y + s]))
    return crops


def contains_half(crop, box):
    ix = max(0.0, min(crop[2], box[2]) - max(crop[0], box[0])); iy = max(0.0, min(crop[3], box[3]) - max(crop[1], box[1]))
    area = (box[2] - box[0]) * (box[3] - box[1])
    return area > 0 and ix * iy >= 0.5 * area


def load_frames(path: Path, kind: str, needed: set[int]):
    out = {}
    if kind == "ua":
        files = sorted(path.glob("*.jpg"))
        for i in needed:
            out[i] = cv2.cvtColor(cv2.imread(str(files[i])), cv2.COLOR_BGR2RGB)
        return out, len(files)
    cap = cv2.VideoCapture(str(path)); i = 0; last = max(needed)
    while i <= last:
        ok, img = cap.read()
        if not ok:
            break
        if i in needed:
            out[i] = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        i += 1
    cap.release()
    if len(out) != len(needed):
        raise ValueError(f"{path}: decoded {len(out)} of {len(needed)} needed frames")
    return out, i


def encoders(windows_dir: Path, device: str):
    m = r3d_18(weights=None)
    w = windows_dir / "r3d_18-b3b3357e.pth"
    assert hashlib.sha256(w.read_bytes()).hexdigest().startswith("b3b3357e")
    m.load_state_dict(torch.load(w, map_location="cpu", weights_only=True)); m.fc = torch.nn.Identity()
    v = mvit_v2_s(weights=MViT_V2_S_Weights.KINETICS400_V1); v.head = torch.nn.Identity()
    return {"r3d": m.eval().to(device), "mvit": v.eval().to(device)}


def to_tensor(clip: np.ndarray, enc: str, device: str):
    x = torch.from_numpy(clip).float().div(255).permute(0, 4, 1, 2, 3)  # N,C,T,H,W
    mean, std = (torch.tensor(v).view(1, 3, 1, 1, 1) for v in NORM[enc])
    return ((x - mean) / std).to(device)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True); ap.add_argument("--shard", type=int, required=True)
    ap.add_argument("--shards", type=int, required=True); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--checkpoint", action="append", default=[], help="PATH or NAME=PATH (repeatable); scores crops with fine-tuned models")
    ap.add_argument("--negative-keep", type=float, default=0.25)
    ap.add_argument("--onset-keep", type=float, default=None, help="keep probability for onset-band negatives (default: --negative-keep)")
    ap.add_argument("--aicity-keep", type=float, default=None, help="keep probability for AI City training/selection negatives (default: --negative-keep)")
    ap.add_argument("--label-rule", choices=["base", "onset"], default="base")
    ap.add_argument("--splits", default="train,select,dev,eval_traffic")
    ap.add_argument("--no-features", action="store_true", help="only write labelled train/select clips (no encoder run)")
    a = ap.parse_args()
    torch.manual_seed(9); random.seed(9 + a.shard)
    onset_keep = a.negative_keep if a.onset_keep is None else a.onset_keep
    aicity_keep = a.negative_keep if a.aicity_keep is None else a.aicity_keep
    wdir = a.root / "windows"; boxes = json.loads((wdir / "impact_boxes.json").read_text())
    sources = []
    for split in a.splits.split(","):
        rows = [json.loads(l) for l in open(wdir / f"{split}.windows.jsonl")]
        for i, r in enumerate(rows):
            r["split"], r["window_index"] = split, i
        for src in dict.fromkeys(r["source"] for r in rows):
            sources.append((split, src, [r for r in rows if r["source"] == src]))
    mine = [s for k, s in enumerate(sources) if k % a.shards == a.shard]
    det = YOLO(str(wdir / "yolov8n.pt"))
    nets = {}
    if a.checkpoint:
        base = None
        for spec in a.checkpoint:
            name, path = spec.split("=", 1) if "=" in spec else ("finetuned", spec)
            ck = torch.load(path, map_location="cpu", weights_only=False); enc_name = ck["encoder"]
            if base is None:
                base = encoders(wdir, "cpu")
            model = copy.deepcopy(base[enc_name]); head = torch.nn.Linear(ck["dim"], 1)
            model.load_state_dict(ck["encoder_state"]); head.load_state_dict(ck["head_state"])
            nets[name] = (enc_name, torch.nn.Sequential(model, head).eval().to(a.device))
    elif not a.no_features:
        nets = {k: (k, v) for k, v in encoders(wdir, a.device).items()}
    keep_clips = not a.checkpoint
    a.output.mkdir(parents=True, exist_ok=True)
    feats = {k: [] for k in nets}; meta, clips, clip_meta = [], [], []
    for split, src, rows in mine:
        kind = rows[0]["kind"]
        if kind == "ua":
            path = a.root / "data/data/ua_detrac/official/images/DETRAC-Images" / src
        elif kind == "aicity":
            path = a.root / "aicity" / f"{src}.mp4"
        else:
            path = next(p for p in (a.root / f"data/data/accident/real/acquisition-2026-11-23/{src}.mp4", a.root / f"data/data/accident/real/real_videos/{src}.mp4") if p.exists())
        reader = Reader(path) if kind == "aicity" else None
        chunks = [rows[k:k + 120] for k in range(0, len(rows), 120)] if kind == "aicity" else [rows]
        total = 0
        for crow in chunks:
            needed = {i for r in crow for i in r["frames"]}
            if reader:
                frames = reader.get(needed); total = reader.i
            else:
                frames, total = load_frames(path, kind, needed)
            any_f = next(iter(frames.values())); h, w = any_f.shape[:2]
            mids = [r["frames"][8] for r in crow]
            res = det.predict([np.ascontiguousarray(frames[m][:, :, ::-1]) for m in mids], imgsz=1280, conf=0.15, classes=VEHICLES, device=a.device, verbose=False)
            impact = boxes.get(src)
            for r, pr in zip(crow, res):
                vb = pr.boxes.xyxy.cpu().numpy().tolist() if pr.boxes is not None else []
                wl = label_window(r, a.label_rule)
                window_clips, window_meta = [], []
                for cid, (ctype, c) in enumerate(proposals(vb, w, h)):
                    clip = np.stack([cv2.resize(frames[i][c[1]:c[3], c[0]:c[2]], (SIDE, SIDE), interpolation=cv2.INTER_AREA) for i in r["frames"]])
                    if wl == 1:
                        cl = 1 if (impact and contains_half(c, [impact[0] * w, impact[1] * h, impact[2] * w, impact[3] * h])) else None
                    else:
                        cl = wl
                    window_clips.append(clip)
                    window_meta.append({"split": split, "source": src, "window_index": r["window_index"], "crop": cid, "type": ctype, "box": c,
                                        "crop_label": cl, "window_label": wl, "label_rule": a.label_rule, "onset_band": is_onset_band(r),
                                        "start": r["start"], "impact_time": r["impact_time"], "kind": kind})
                if nets:
                    batch = np.stack(window_clips)
                    for name, (enc, net) in nets.items():
                        with torch.inference_mode():
                            y = net(to_tensor(batch, enc, a.device)).float().cpu().numpy()
                        feats[name].extend(y.astype(np.float16))
                meta.extend(window_meta)
                if keep_clips and split in ("train", "select", "aicity_train", "aicity_select"):
                    for clip, m in zip(window_clips, window_meta):
                        cl = m["crop_label"]
                        keep = 1.0 if cl == 1 else (onset_keep if m["onset_band"] else (aicity_keep if kind == "aicity" else a.negative_keep))
                        if cl is not None and (cl == 1 or random.random() < keep):
                            clips.append(clip); clip_meta.append(m)
        print(json.dumps({"split": split, "source": src, "windows": len(rows), "frames_decoded": total, "crops_so_far": len(meta)}), flush=True)
    tag = f"shard{a.shard:03d}"
    for name, f in feats.items():
        np.save(a.output / f"{tag}.{name}.npy", np.stack(f) if f else np.zeros((0, 1), np.float16))
    with open(a.output / f"{tag}.crops.jsonl", "w") as fh:
        fh.writelines(json.dumps(m) + "\n" for m in meta)
    if clips:
        np.save(a.output / f"{tag}.trainclips.npy", np.stack(clips))
        with open(a.output / f"{tag}.trainclips.jsonl", "w") as fh:
            fh.writelines(json.dumps(m) + "\n" for m in clip_meta)


if __name__ == "__main__":
    main()
