"""P05-02b secondary: score stage-B calibration (detected tracks + vehicle edges) on the 8 qualified CityFlow cameras.

Calibration comes from <extract>/<split>_<scene>_<cam>/ (scripts/phase_five_tracks_edges.py on the camera's video).
Reference points are the ground-truth box bottoms of every qualified instance of that physical camera (P05-02a
scoring: optimal similarity fit to the reference metres, pair-ratio error, baseline raw image coordinates). The rule
counts physical cameras (the S04 instance where both exist); S05 instances are reported.
"""
from __future__ import annotations

import argparse, hashlib, json, sys, zipfile
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from phase_five_auto_calibration import ground_coords, pair_ratio_error, similarity_fit  # noqa: E402
from phase_five_auto_calibration_b import calibrate  # noqa: E402
from phase_five_cityflow_reference import CENTRES, parse_calibration, to_metres  # noqa: E402

PHYSICAL = {("validation", "S05", "c022"): "train_S04_c022", ("validation", "S05", "c023"): "train_S04_c023",
            ("validation", "S05", "c035"): "train_S04_c035", ("validation", "S05", "c036"): "train_S04_c036"}


def load_extract(d: Path):
    tracks = defaultdict(list)
    for line in open(d / "tracks.jsonl"):
        r = json.loads(line); tracks[r["id"]].append(np.array(r["foot"], float))
    meta = json.loads((d / "meta.json").read_text())
    return dict(tracks), np.load(d / "edges.npy"), tuple(meta["size"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", type=Path, required=True); ap.add_argument("--extract", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True, help="p05-02b plan (method parameters)")
    ap.add_argument("--cameras-plan", type=Path, required=True, help="p05-02a plan (camera list)"); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    plan = json.loads(a.plan.read_text())["method_parameters"]; cams = json.loads(a.cameras_plan.read_text())["cameras"]
    z = zipfile.ZipFile(a.zip); rows = []; calib = {}
    for split, sc, cam in cams:
        base = f"{split}/{sc}/{cam}"; name = PHYSICAL.get((split, sc, cam), f"{split}_{sc}_{cam}")
        rng = np.random.default_rng(9)
        if name not in calib:
            tracks, edges, size = load_extract(a.extract / name)
            calib[name] = calibrate(tracks, edges, size, np.random.default_rng(9), plan)
        c = calib[name]
        cal = parse_calibration(z.read(f"{base}/calibration.txt").decode())
        gt = np.array([[float(v) for v in l.split(",")[:6]] for l in z.read(f"{base}/gt/gt.txt").decode().split("\n") if l.strip()])
        foot = np.stack([gt[:, 2] + gt[:, 4] / 2, gt[:, 3] + gt[:, 5]], 1); ref = to_metres(cal, foot, CENTRES[sc])
        rec = {"instance": base, "physical_camera": name, "counted": name == f"{split}_{sc}_{cam}",
               "baseline_image_space": {"median_residual_m": round(float(np.median(similarity_fit(foot, ref))), 2), "pair_ratio_error": round(pair_ratio_error(foot, ref, rng), 3)},
               **{k: v for k, v in c.items() if not k.startswith("_")}}
        if c["status"] == "calibrated":
            K, (r1, r2) = c["_K"], c["_r"]; g = ground_coords(foot, K, r1, r2)
            side = (np.linalg.inv(K) @ np.c_[foot, np.ones(len(foot))].T).T @ np.cross(r1, r2)   # sign of the normal is arbitrary
            if np.all(np.isfinite(g)) and (np.all(side > 0) or np.all(side < 0)):
                rec["auto"] = {"median_residual_m": round(float(np.median(similarity_fit(g, ref))), 2), "pair_ratio_error": round(pair_ratio_error(g, ref, rng), 3)}
            else:
                rec["status"] = "abstain: reference points beyond the horizon"
        rec["pass"] = bool(rec.get("auto") and rec["auto"]["pair_ratio_error"] <= 0.10 and rec["auto"]["pair_ratio_error"] < rec["baseline_image_space"]["pair_ratio_error"])
        rows.append(rec); print(json.dumps({k: rec.get(k) for k in ("instance", "status", "vp2_source", "auto", "baseline_image_space", "pass")}), flush=True)
    counted = [r for r in rows if r["counted"]]
    summary = {"physical_cameras": len(counted), "pass": sum(r["pass"] for r in counted), "rule": "pass on >= 5 of 8 physical cameras",
               "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest()}
    print(json.dumps(summary))
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1, default=str))


if __name__ == "__main__":
    main()
