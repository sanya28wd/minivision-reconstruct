"""P04 pilot 003: long false-alarm windows from AI City 2021 Track 4 training videos (plans/p04-pilot-003.json).

Selects training videos with no entry in the official train-anomaly-results.txt and an ID congruent to 1 mod 4,
extracts them from the release zip, counts frames exactly, and writes 2.0 s / 16-frame / 0.5 s-stride windows.
Test videos and anomaly videos are never extracted.
"""
from __future__ import annotations

import argparse, hashlib, json, zipfile
from pathlib import Path

import cv2
import numpy as np

PREFIX = "AIC21-Track4-Anomaly-Detection/"
FRAMES, LENGTH = 16, 2.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", type=Path, required=True); ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--split", default="aicity_traffic", help="aicity_traffic (pilot 003 rule) or a camera-group role split: aicity_train / aicity_select")
    ap.add_argument("--stride", type=float, default=0.5)
    a = ap.parse_args()
    STRIDE = a.stride
    z = zipfile.ZipFile(a.zip)
    anomalous = {int(l.split()[0]) for l in z.read(PREFIX + "train-anomaly-results.txt").decode().split("\n") if l.strip()}
    ids = sorted(int(Path(n).stem) for n in z.namelist() if n.startswith(PREFIX + "aic21-track4-train-data/") and n.endswith(".mp4"))
    if a.split == "aicity_traffic":
        chosen = [i for i in ids if i not in anomalous and i % 4 == 1]
    else:
        roles = json.loads((a.root / "windows" / "aicity_camera_groups.json").read_text())["videos"]
        chosen = sorted(r["video"] for r in roles if r["role"] == a.split.removeprefix("aicity_") and not r["anomaly_video"])
    out = a.root / "aicity"; out.mkdir(parents=True, exist_ok=True)
    rows, manifest = [], []
    for vid in chosen:
        dst = out / f"{vid}.mp4"
        if not dst.exists():
            dst.write_bytes(z.read(f"{PREFIX}aic21-track4-train-data/{vid}.mp4"))
        cap = cv2.VideoCapture(str(dst)); fps = cap.get(cv2.CAP_PROP_FPS); n = 0
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        while cap.grab():
            n += 1
        cap.release()
        times = np.arange(n) / fps
        starts = np.arange(0.0, max(n / fps - LENGTH, 0.0) + 1e-9, STRIDE)
        for s in starts:
            frames = [int(np.abs(times - t).argmin()) for t in s + np.arange(FRAMES) * LENGTH / FRAMES]
            rows.append({"split": a.split, "kind": "aicity", "source": str(vid), "start": float(s), "end": float(s) + LENGTH,
                         "frames": frames, "impact_time": None, "time_basis": f"frame_index/{fps:.4f}fps (AI City 2021 Track 4 train)",
                         "source_sha256": hashlib.sha256(dst.read_bytes()).hexdigest() if s == 0 else None})
        manifest.append({"video": vid, "fps": fps, "frames": n, "seconds": round(n / fps, 2), "size": [w, h], "windows": len(starts)})
        print(json.dumps(manifest[-1]), flush=True)
    with open(a.root / "windows" / f"{a.split}.windows.jsonl", "w") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    (a.root / "windows" / f"{a.split}.manifest.json").write_text(json.dumps(
        {"split": a.split, "stride": STRIDE, "anomalous_train_videos_excluded": sorted(anomalous),
         "rule": "train video, not in train-anomaly-results.txt, id % 4 == 1" if a.split == "aicity_traffic" else "camera-group role from aicity_camera_groups.json, anomaly videos excluded",
         "videos": manifest, "hours": round(sum(m["seconds"] for m in manifest) / 3600, 2), "windows": len(rows)}, indent=1))


if __name__ == "__main__":
    main()
