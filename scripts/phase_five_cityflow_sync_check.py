"""P05-03a diagnostic: is the cross-camera disagreement calibration error or timing error?

For every camera pair sharing vehicles: (1) disagreement after scanning a global time shift of -3..+3 s (0.1 s steps);
(2) a timing-free path distance: each projected point of camera A to the nearest projected point of the same vehicle in camera B.
"""
from __future__ import annotations

import argparse, json, re, zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from phase_five_cityflow_reference import CENTRES, parse_calibration, to_metres


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--zip", type=Path, required=True); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    z = zipfile.ZipFile(a.zip); names = set(z.namelist())
    cams = sorted(n.split("/")[:3] for n in names if re.match(r"(train|validation)/S0\d/c\d{3}/gt/gt.txt$", n))
    offsets = {}
    for sc in {c[1] for c in cams}:
        for line in z.read(f"cam_timestamp/{sc}.txt").decode().split("\n"):
            if line.strip():
                k, v = line.split(); offsets[(sc, k)] = float(v)
    tracks = defaultdict(dict)  # (scene, vid) -> cam -> (times, xy)
    for split, sc, cam in cams:
        base = f"{split}/{sc}/{cam}"; cal = parse_calibration(z.read(f"{base}/calibration.txt").decode()); fps = 8.0 if cam == "c015" else 10.0
        rows = np.array([[float(v) for v in l.split(",")[:6]] for l in z.read(f"{base}/gt/gt.txt").decode().split("\n") if l.strip()])
        xy = to_metres(cal, np.stack([rows[:, 2] + rows[:, 4] / 2, rows[:, 3] + rows[:, 5]], 1), CENTRES[sc])
        t = offsets[(sc, cam)] + (rows[:, 0] - 1) / fps
        for vid in np.unique(rows[:, 1]).astype(int):
            m = rows[:, 1] == vid; tracks[(sc, vid)][cam] = (t[m], xy[m])
    shifts = np.round(np.arange(-3.0, 3.01, 0.1), 1)
    pairs = defaultdict(lambda: {"shift": defaultdict(list), "path": []})
    for (sc, vid), by in tracks.items():
        cs = sorted(by)
        for i, c1 in enumerate(cs):
            for c2 in cs[i + 1:]:
                (t1, p1), (t2, p2) = by[c1], by[c2]
                d = np.linalg.norm(p1[:, None, :] - p2[None, :, :], axis=2)
                pairs[(sc, c1, c2)]["path"].extend(d.min(1).tolist())
                k2 = {round(float(x), 1): j for j, x in enumerate(t2)}
                for s in shifts:
                    for j, x in enumerate(t1):
                        jj = k2.get(round(float(x) + s, 1))
                        if jj is not None:
                            pairs[(sc, c1, c2)]["shift"][float(s)].append(float(np.linalg.norm(p1[j] - p2[jj])))
    out = []
    for (sc, c1, c2), v in sorted(pairs.items()):
        sh = {s: np.median(x) for s, x in v["shift"].items() if len(x) >= 20}
        if not sh:
            continue
        best = min(sh, key=sh.get)
        out.append({"scenario": sc, "a": c1, "b": c2, "median_m_at_zero_shift": round(float(sh.get(0.0, np.nan)), 2),
                    "best_shift_s": best, "median_m_at_best_shift": round(float(sh[best]), 2),
                    "path_distance_median_m": round(float(np.median(v["path"])), 2), "path_samples": len(v["path"])})
    a.output.write_text(json.dumps(out, indent=1)); print(len(out))


if __name__ == "__main__":
    main()
