"""P05-01 validation of camera-profile fingerprints (plans/p05-01-camera-profiles.json).

--extract  (HPC): fingerprints for segments A/B (+ synthetic moves of B) of Brno views and CityFlow cameras -> JSON
--score    : pairwise similarities; threshold from development pairs; rule on evaluation pairs
"""
from __future__ import annotations

import argparse, io, itertools, json, sys, tempfile, zipfile
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from minivision_reconstruct.camera_profiles import ViewFingerprint, fingerprint_from_frames, view_alignment  # noqa: E402

SEALED = {("S03", None), ("S06", None), ("S05", "c010")}
MOVES = {"shift3": lambda w, h: np.float32([[1, 0, 0.03 * w], [0, 1, 0]]),
         "zoom5": lambda w, h: cv2.getRotationMatrix2D((w / 2, h / 2), 0, 1.05),
         "rot2": lambda w, h: cv2.getRotationMatrix2D((w / 2, h / 2), 2, 1.0)}


def segment_frames(path: str, start_s: float, length_s: float = 120.0, n: int = 25):
    cap = cv2.VideoCapture(path); fps = cap.get(cv2.CAP_PROP_FPS) or 25.0; total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    out = []
    for k in range(n):
        f = int((start_s + k * length_s / n) * fps)
        if f >= total:
            break
        cap.set(cv2.CAP_PROP_POS_FRAMES, f); ok, img = cap.read()
        if ok:
            out.append(img)
    cap.release()
    return out, total / fps


def fingerprints(path: str, tail_start: float | None = None) -> dict:
    cap = cv2.VideoCapture(path); fps = cap.get(cv2.CAP_PROP_FPS) or 25.0; dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps; cap.release()
    a, _ = segment_frames(path, 0.0)
    b, _ = segment_frames(path, tail_start if tail_start is not None else max(0.0, dur - 120.0))
    out = {"A": asdict(fingerprint_from_frames(a)), "B": asdict(fingerprint_from_frames(b)), "duration_s": round(dur, 1)}
    h, w = b[0].shape[:2]
    for name, m in MOVES.items():
        out["B_" + name] = asdict(fingerprint_from_frames([cv2.warpAffine(img, m(w, h), (w, h), borderMode=cv2.BORDER_REPLICATE) for img in b]))
    return out


def extract(a):
    result = {"brno": {}, "cityflow": {}}
    for view in sorted(p.name for p in (a.brno / "dataset").iterdir() if p.is_dir()):
        result["brno"][view] = fingerprints(str(a.brno / "dataset" / view / "video.avi"), tail_start=50 * 60.0); print(view, flush=True)
    z = zipfile.ZipFile(a.zip)
    for name in sorted(n for n in z.namelist() if n.endswith("/vdo.avi")):
        split, sc, cam, _ = name.split("/")
        if (sc, None) in SEALED or (sc, cam) in SEALED or sc not in ("S01", "S02", "S04", "S05"):
            continue
        if sc == "S05" and cam not in ("c022", "c023", "c035", "c036"):
            continue
        with tempfile.NamedTemporaryFile(suffix=".avi") as tmp:
            tmp.write(z.read(name)); tmp.flush()
            result["cityflow"][f"{sc}_{cam}"] = fingerprints(tmp.name)
        print(sc, cam, flush=True)
    a.output.write_text(json.dumps(result))


def fp(d):
    return ViewFingerprint(**d)


def score(a):
    """P05-01 amendment 1: a pair is "matched" iff match_profile would return "match" (aligned agreement >= scene
    threshold and no warp improves it by >= the move gain). Thresholds are development midpoints."""
    data = json.loads(a.fingerprints.read_text()); plan_path = a.plan
    cf, br = data["cityflow"], data["brno"]
    cache = {}

    def feats(x, y):
        key = (id(x), id(y))
        if key not in cache:
            u, b, w = view_alignment(fp(x), fp(y)); cache[key] = (u, b, w)
        return cache[key]

    def pairs(group, keys):
        same = [(k, feats(group[k]["A"], group[k]["B"])) for k in keys]
        diff = [((k1, k2), feats(group[k1]["A"], group[k2]["A"])) for k1, k2 in itertools.combinations(keys, 2)
                if (group[k1]["A"]["width"], group[k1]["A"]["height"]) == (group[k2]["A"]["width"], group[k2]["A"]["height"])]
        moved = [((k, m), feats(group[k]["A"], group[k]["B_" + m])) for k in keys for m in MOVES]
        return same, diff, moved

    dev_keys = sorted(k for k in cf if not k.startswith("S05"))
    d_same, d_diff, d_moved = pairs(cf, dev_keys)
    scene_lo = min(f[1] for _, f in d_same + d_moved); scene_hi = max(f[1] for _, f in d_diff)
    gain_hi = max(f[1] - f[0] for _, f in d_same); gain_lo = min(f[1] - f[0] for _, f in d_moved)
    thr = round((scene_lo + scene_hi) / 2, 2); gain = round((gain_lo + gain_hi) / 2, 2)
    dev = {"scene_threshold": thr, "move_gain": gain, "separated": bool(scene_lo > scene_hi and gain_lo > gain_hi),
           "same_or_moved_aligned_min": round(scene_lo, 3), "different_aligned_max": round(scene_hi, 3),
           "same_gain_max": round(gain_hi, 3), "moved_gain_min": round(gain_lo, 3),
           "same_pairs": len(d_same), "different_pairs": len(d_diff), "moved_pairs": len(d_moved)}
    print("development", json.dumps(dev))
    result = {"development": dev}
    matched = lambda f, t, g: f[1] >= t and f[1] - f[0] < g   # noqa: E731
    if a.evaluate:
        plan = json.loads(plan_path.read_text())
        chosen = plan.get("amendment_1", {}).get("chosen", {})
        if chosen.get("scene_threshold") != thr or chosen.get("move_gain") != gain:
            raise SystemExit(f"record amendment_1.chosen = scene_threshold {thr}, move_gain {gain} in the plan before evaluating")
        e_same, e_diff, e_moved = pairs(br, sorted(br))
        cross = [((f"S04_{c}", f"S05_{c}"), feats(cf[f"S04_{c}"]["A"], cf[f"S05_{c}"]["A"])) for c in ("c022", "c023", "c035", "c036")]
        same_all = e_same + cross
        ok = lambda rows: [matched(f, thr, gain) for _, f in rows]   # noqa: E731
        show = lambda rows: [(k, round(f[0], 3), round(f[1], 3), f[2]) for k, f in rows]   # noqa: E731
        ev = {"same_camera_matched": f"{sum(ok(same_all))}/{len(same_all)}",
              "different_camera_matched": f"{sum(ok(e_diff))}/{len(e_diff)}",
              "moved_flagged": f"{len(e_moved) - sum(ok(e_moved))}/{len(e_moved)}",
              "same_recall": round(float(np.mean(ok(same_all))), 4),
              "different_false_match": round(float(np.mean(ok(e_diff)))  if e_diff else 0.0, 4),
              "moved_flag_rate": round(1 - float(np.mean(ok(e_moved))), 4),
              "same_not_matched": show([r for r in same_all if not matched(r[1], thr, gain)]),
              "different_matched": show([r for r in e_diff if matched(r[1], thr, gain)]),
              "moved_not_flagged": show([r for r in e_moved if matched(r[1], thr, gain)]),
              "highest_different": show(sorted(e_diff, key=lambda q: -q[1][1])[:5])}
        ev["pass"] = ev["same_recall"] >= 0.95 and ev["different_false_match"] <= 0.01 and ev["moved_flag_rate"] >= 0.90
        result["evaluation"] = ev; print("evaluation", json.dumps(ev, default=str))
    a.output.write_text(json.dumps(result, indent=1, default=str))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", action="store_true"); ap.add_argument("--brno", type=Path); ap.add_argument("--zip", type=Path)
    ap.add_argument("--score", action="store_true"); ap.add_argument("--fingerprints", type=Path); ap.add_argument("--plan", type=Path)
    ap.add_argument("--evaluate", action="store_true"); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    extract(a) if a.extract else score(a)


if __name__ == "__main__":
    main()
