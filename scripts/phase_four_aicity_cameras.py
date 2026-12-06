"""P04 pilot 004 preflight: camera groups of the AI City 2021 Track 4 *training* videos.

Same visual rule as the UA-DETRAC grouping (phase-1-003): median background of 15 evenly spaced frames,
ORB 1500, ratio 0.75, RANSAC 4 px, linked at >= 60 homography inliers, union-find groups.
Roles: 'eval' = pilot-003 long false-alarm video; a group touching an eval video is 'eval_camera' (never trained on);
other non-anomaly videos are assigned to 'train' / 'select' by whole group. Test videos are never opened.
"""
from __future__ import annotations

import argparse, json, zipfile
from pathlib import Path

import cv2
import numpy as np

PREFIX = "AIC21-Track4-Anomaly-Detection/"


def background(path: Path):
    cap = cv2.VideoCapture(str(path)); n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)); out = []
    for i in np.linspace(0, max(n - 30, 0), 15).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i)); ok, img = cap.read()
        if ok:
            out.append(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    cap.release()
    return np.median(np.stack(out), axis=0).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", type=Path, required=True); ap.add_argument("--root", type=Path, required=True)
    a = ap.parse_args()
    z = zipfile.ZipFile(a.zip)
    anomalous = {int(l.split()[0]) for l in z.read(PREFIX + "train-anomaly-results.txt").decode().split("\n") if l.strip()}
    ids = sorted(int(Path(n).stem) for n in z.namelist() if n.startswith(PREFIX + "aic21-track4-train-data/") and n.endswith(".mp4"))
    evaluation = {i for i in ids if i not in anomalous and i % 4 == 1}
    out = a.root / "aicity"; out.mkdir(parents=True, exist_ok=True)
    orb = cv2.ORB_create(1500); feat = {}
    for vid in ids:
        dst = out / f"{vid}.mp4"
        if not dst.exists():
            dst.write_bytes(z.read(f"{PREFIX}aic21-track4-train-data/{vid}.mp4"))
        feat[vid] = orb.detectAndCompute(background(dst), None)
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING); links = []
    for i, x in enumerate(ids):
        for y in ids[i + 1:]:
            (ka, da), (kb, db) = feat[x], feat[y]
            if da is None or db is None:
                continue
            good = [m for m, n in (p for p in matcher.knnMatch(da, db, k=2) if len(p) == 2) if m.distance < 0.75 * n.distance]
            if len(good) < 25:
                continue
            pa = np.float32([ka[m.queryIdx].pt for m in good]); pb = np.float32([kb[m.trainIdx].pt for m in good])
            _, mask = cv2.findHomography(pa, pb, cv2.RANSAC, 4.0)
            inl = int(mask.sum()) if mask is not None else 0
            if inl >= 60:
                links.append((x, y, inl))
    parent = {v: v for v in ids}
    def find(v):
        while parent[v] != v:
            parent[v] = parent[parent[v]]; v = parent[v]
        return v
    for x, y, _ in links:
        parent[find(x)] = find(y)
    groups = {}
    for v in ids:
        groups.setdefault(find(v), []).append(v)
    groups = sorted(groups.values())
    # groups free of eval videos, ordered by smallest id; every 4th such group (by order) goes to selection
    free = [g for g in groups if not (set(g) & evaluation)]
    records = []
    for gid, g in enumerate(groups):
        k = free.index(g) if g in free else None
        for v in g:
            role = ("eval" if v in evaluation else "eval_camera") if k is None else ("select" if k % 4 == 3 else "train")
            if v in anomalous:
                role = "excluded_anomaly" if k is not None else "excluded_anomaly_eval_camera"
            records.append({"video": v, "group": gid, "group_size": len(g), "anomaly_video": v in anomalous, "role": role})
    counts = {}
    for r in records:
        counts[r["role"]] = counts.get(r["role"], 0) + 1
    (a.root / "windows" / "aicity_camera_groups.json").write_text(json.dumps(
        {"format": "minivision.aicity-camera-groups/1", "rule": "ORB median-background match with >=60 RANSAC homography inliers (as phase-1-003 UA)",
         "groups": len(groups), "groups_free_of_eval": len(free), "counts": counts, "links": [{"a": x, "b": y, "inliers": n} for x, y, n in links],
         "videos": records}, indent=1))
    print(json.dumps({"groups": len(groups), "free_groups": len(free), "counts": counts, "links": len(links)}))


if __name__ == "__main__":
    main()
