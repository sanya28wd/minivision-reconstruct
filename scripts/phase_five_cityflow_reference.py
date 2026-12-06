"""P05-03a: qualify the AI City 2022 Track 1 (CityFlow) manual calibrations as a geometry reference (plans/p05-03a-cityflow-reference.json).

Reads only text files from the release zip (calibration.txt, gt/gt.txt, cam_timestamp, cam_framenum) for the train and
validation scenarios; no video and no test-scenario file is opened. For each camera:
  * image -> GPS with the inverse of the released homography (after undistorting with K/dist when provided),
    GPS -> local metres (equirectangular about the scenario centre);
  * speed plausibility of ground-truth vehicle bottom-centre points (1 s displacement), an internal reference check only;
  * cross-camera agreement: the same global vehicle ID seen by two cameras of one scenario at the same global time
    (cam_timestamp offset + frame / fps) should project to the same ground position.
"""
from __future__ import annotations

import argparse, hashlib, json, math, re, zipfile
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

CENTRES = {"S01": (42.525678, -90.723601), "S02": (42.491916, -90.723723), "S03": (42.498780, -90.686393),
           "S04": (42.498780, -90.686393), "S05": (42.498780, -90.686393)}


def parse_calibration(text: str):
    nums = lambda line: [float(v) for v in re.findall(r"-?\d+\.?\d*(?:[eE][-+]?\d+)?", line.split(":", 1)[1])]
    out = {}
    for line in text.splitlines():
        if line.startswith("Homography matrix"):
            out["H"] = np.array(nums(line)).reshape(3, 3)
        elif line.startswith("Intrinsic parameter matrix"):
            out["K"] = np.array(nums(line)).reshape(3, 3)
        elif line.startswith("Distortion coefficients"):
            out["dist"] = np.array(nums(line))
        elif line.startswith("Reprojection error"):
            out["reprojection_px"] = nums(line)[0]
    return out


def to_metres(cal, pts, centre):
    pts = np.asarray(pts, float).reshape(-1, 1, 2)
    if "K" in cal and "dist" in cal:
        pts = cv2.undistortPoints(pts, cal["K"], cal["dist"], P=cal["K"])
    g = cv2.perspectiveTransform(pts, np.linalg.inv(cal["H"])).reshape(-1, 2)  # (lat, lon)
    lat0, lon0 = centre
    x = (g[:, 1] - lon0) * math.cos(math.radians(lat0)) * 111_320.0
    y = (g[:, 0] - lat0) * 110_540.0
    return np.stack([x, y], 1)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--zip", type=Path, required=True); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    z = zipfile.ZipFile(a.zip); names = set(z.namelist())
    cams = sorted(n.split("/")[:3] for n in names if re.match(r"(train|validation)/S0\d/c\d{3}/calibration.txt$", n))
    offsets = {}
    for sc in {c[1] for c in cams}:
        for line in z.read(f"cam_timestamp/{sc}.txt").decode().split("\n"):
            if line.strip():
                k, v = line.split(); offsets[(sc, k)] = float(v)
    per_cam, positions = [], defaultdict(dict)  # positions[(scene, vehicle)][cam] = {global_time_rounded: (x, y)}
    for split, sc, cam in cams:
        base = f"{split}/{sc}/{cam}"
        cal = parse_calibration(z.read(f"{base}/calibration.txt").decode())
        fps = 8.0 if cam == "c015" else 10.0
        rec = {"split": split, "scenario": sc, "camera": cam, "fps": fps, "reprojection_px": cal.get("reprojection_px"),
               "undistorted": "K" in cal, "calibration_sha256": hashlib.sha256(z.read(f"{base}/calibration.txt")).hexdigest()}
        gt = f"{base}/gt/gt.txt"
        if gt not in names:
            rec["status"] = "no_ground_truth"; per_cam.append(rec); continue
        rows = np.array([[float(v) for v in l.split(",")[:6]] for l in z.read(gt).decode().split("\n") if l.strip()])
        foot = np.stack([rows[:, 2] + rows[:, 4] / 2, rows[:, 3] + rows[:, 5]], 1)
        xy = to_metres(cal, foot, CENTRES[sc])
        tracks = defaultdict(list)
        for (f, vid), p in zip(rows[:, :2].astype(int), xy):
            tracks[vid].append((f, p))
            positions[(sc, vid)].setdefault(cam, {})[round(offsets[(sc, cam)] + (f - 1) / fps, 1)] = p
        speeds = []
        lag = int(round(fps))
        for vid, items in tracks.items():
            d = dict(items)
            for f, p in items:
                if f + lag in d:
                    speeds.append(float(np.linalg.norm(d[f + lag] - p)) * fps / lag)
        s = np.array(speeds) if speeds else np.zeros(1)
        rec.update({"status": "ok", "gt_boxes": int(len(rows)), "vehicles": len(tracks), "speed_samples": int(len(speeds)),
                    "speed_mps_median": round(float(np.median(s)), 2), "speed_mps_p95": round(float(np.percentile(s, 95)), 2),
                    "speed_over_40mps_fraction": round(float((s > 40).mean()), 4),
                    "ground_extent_m": [round(float(v), 1) for v in (xy.min(0).tolist() + xy.max(0).tolist())]})
        per_cam.append(rec)
    pairs = defaultdict(list)
    for (sc, vid), by in positions.items():
        cs = sorted(by)
        for i, c1 in enumerate(cs):
            for c2 in cs[i + 1:]:
                common = set(by[c1]) & set(by[c2])
                for t in common:
                    pairs[(sc, c1, c2)].append(float(np.linalg.norm(by[c1][t] - by[c2][t])))
    pair_rows = [{"scenario": sc, "a": c1, "b": c2, "samples": len(v), "median_m": round(float(np.median(v)), 2),
                  "p90_m": round(float(np.percentile(v, 90)), 2)} for (sc, c1, c2), v in sorted(pairs.items()) if len(v) >= 20]
    cam_agree = defaultdict(list)
    for r in pair_rows:
        cam_agree[(r["scenario"], r["a"])].append(r["median_m"]); cam_agree[(r["scenario"], r["b"])].append(r["median_m"])
    for rec in per_cam:
        v = cam_agree.get((rec["scenario"], rec["camera"]))
        rec["cross_camera_median_m"] = round(float(np.median(v)), 2) if v else None
        rec["cross_camera_pairs"] = len(v) if v else 0
    a.output.mkdir(parents=True)
    (a.output / "cameras.json").write_text(json.dumps(per_cam, indent=1))
    (a.output / "camera_pairs.json").write_text(json.dumps(pair_rows, indent=1))
    print(json.dumps({"cameras": len(per_cam), "with_gt": sum(r["status"] == "ok" for r in per_cam), "pairs": len(pair_rows)}))


if __name__ == "__main__":
    main()
