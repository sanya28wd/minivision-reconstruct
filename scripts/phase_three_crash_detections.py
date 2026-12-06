"""P03-06d step 1: cache raw detections in the crash window for several detector settings.

For each permitted clip (registry split == --split, development_allowed) and each setting "<weights>@<imgsz>",
every frame from impact-3 s to impact+2 s is run once at confidence 0.05 and the supported road-user boxes are
written to <cache>/<setting>/<clip>.<video sha12>.json. Tracker settings are then compared on these files without
running detection again (scripts/phase_three_crash_window.py).
"""
from __future__ import annotations

import argparse, csv, hashlib, json, time
from pathlib import Path

import cv2

SUPPORTED = {"person", "bicycle", "car", "motorcycle", "bus", "truck"}


def clip_rows(repo: Path, participants: Path, subset: Path, split: str):
    registry = {r["local_video_id"]: r for r in csv.DictReader(open(repo / "data/registry.csv"))}
    sub = {r["local_video_id"]: r for r in csv.DictReader(open(repo / subset))}
    for clip in json.loads(participants.read_text())["clips"]:
        vid = clip["clip"]
        if vid not in sub or sub[vid]["split"] != split:
            continue
        if registry.get(vid, {}).get("split") != split or registry.get(vid, {}).get("development_allowed") != "true":
            raise PermissionError(vid)
        yield vid, sub[vid], clip


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True); ap.add_argument("--participants", type=Path, required=True)
    ap.add_argument("--subset", type=Path, required=True); ap.add_argument("--split", required=True)
    ap.add_argument("--cache", type=Path, required=True); ap.add_argument("--settings", nargs="+", required=True, help="e.g. yolov8n@640 yolov8x@1280")
    ap.add_argument("--device", default="mps"); ap.add_argument("--before", type=float, default=3.0); ap.add_argument("--after", type=float, default=2.0)
    a = ap.parse_args(); repo = a.repository
    from ultralytics import YOLO
    for setting in a.settings:
        weights, size = setting.split("@"); size = int(size)
        model = YOLO(str(repo / "models" / f"{weights}.pt")); names = model.names
        out_dir = a.cache / setting; out_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.time(); n = 0
        for vid, row, clip in clip_rows(repo, a.participants, a.subset, a.split):
            path = repo / "data/accident/synthetic" / row["rgb_path"]; sha = hashlib.sha256(path.read_bytes()).hexdigest()
            out = out_dir / f"{vid}.{sha[:12]}.json"
            if out.exists():
                continue
            impact = int(clip["impact_frame"]); cap = cv2.VideoCapture(str(path)); fps = cap.get(cv2.CAP_PROP_FPS)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            start, end = max(0, impact - round(a.before * fps)), min(total - 1, impact + round(a.after * fps))
            cap.set(cv2.CAP_PROP_POS_FRAMES, start); frames = {}
            for f in range(start, end + 1):
                ok, img = cap.read()
                if not ok:
                    break
                r = model(img, conf=0.05, imgsz=size, device=a.device, verbose=False)[0]
                frames[str(f)] = [[round(x, 2) for x in b] + [round(float(c), 4), names[int(k)]]
                                  for b, c, k in zip(r.boxes.xyxy.tolist(), r.boxes.conf.tolist(), r.boxes.cls.tolist()) if names[int(k)] in SUPPORTED]
                n += 1
            cap.release()
            out.write_text(json.dumps({"clip": vid, "video_sha256": sha, "setting": setting, "device": a.device, "fps": fps,
                                       "image_size": [img.shape[1], img.shape[0]], "start": start, "end": end, "frames": frames}))
        print(setting, "frames", n, "seconds", round(time.time() - t0, 1), flush=True)


if __name__ == "__main__":
    main()
