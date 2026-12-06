"""P05-07: when should the build fall back to image coordinates? Simulated reviewer calibrations on BrnoCompSpeed.

Plan: evaluation/system-improvement-001/plans/p05-07-projection-fallback.json. Ground truth: BrnoCompSpeed published
optimal calibrations scaled by surveyed distances (Sochor et al., IEEE T-ITS 2018, ieeexplore 8356199).
--views dev selects the rule on session0; --views eval scores the frozen rule once on sessions 1-6.
"""
from __future__ import annotations

import argparse, hashlib, json, math, sys
from pathlib import Path

import cv2
import numpy as np
from shapely.geometry import MultiPoint, Point

sys.path.insert(0, str(Path(__file__).parent))
from brno_gt import load_gt  # noqa: E402
from phase_five_auto_calibration import ground_coords  # noqa: E402
from phase_five_auto_calibration_b import DEV_VIEWS, EVAL_VIEWS, from_published, pair_errors  # noqa: E402

N_SIM, CLIP_S, GATE_M, UNRELIABLE_M = 200, 120.0, 1.0, 2.0
M_GRID, O_GRID, Q_GRID = [1.5, 2, 3, 4, 6, 8], [0.25, 0.5, 1, 2, 3], [0.01, 0.02, 0.05, 0.1, 0.2]


def truth_map(view_cal, pairs):
    K, (r1, r2) = from_published(view_cal)
    raw = lambda p: ground_coords(np.asarray(p, float), K, r1, r2)
    p1 = np.array([d["p1"][:2] / d["p1"][2] for d in pairs]); p2 = np.array([d["p2"][:2] / d["p2"][2] for d in pairs])
    s = float(np.median(np.array([d["distance"] for d in pairs]) / np.linalg.norm(raw(p1) - raw(p2), axis=1)))
    return (lambda p: raw(p) * s), pair_errors(pairs, lambda p: raw(p) * s)


def apply_h(H, p):
    q = np.c_[p, np.ones(len(p))] @ H.T
    return q[:, :2] / q[:, 2:3], q[:, 2]


def magnification(H, p):
    w = p @ H[2, :2] + H[2, 2]
    return np.sqrt(abs(np.linalg.det(H)) / np.abs(w) ** 3)


def tri_area(a, b, c):
    return abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])) / 2


def simulate(view, feet_by_time, truth, size, rng):
    W, Hh = size; img_area = W * Hh
    times = np.array(sorted(feet_by_time)); t_end = times[-1]
    out = []
    while len(out) < N_SIM:
        t0 = rng.uniform(0, max(t_end - CLIP_S, 1e-6))
        clip = np.array([f for t in times[(times >= t0) & (times < t0 + CLIP_S)] for f in feet_by_time[t]])
        if len(clip) < 50:
            continue
        for _ in range(200):
            idx = rng.choice(len(clip), 7, replace=False); ctrl = clip[idx[:4]]
            hull = MultiPoint([tuple(p) for p in ctrl]).convex_hull
            if hull.area >= 0.01 * img_area and min(tri_area(*ctrl[[i for i in range(4) if i != k]]) for k in range(4)) >= 0.001 * img_area:
                break
        else:
            continue
        val = clip[idx[4:]]
        s_img, s_w = rng.choice([1.0, 2.0, 4.0]), rng.choice([0.05, 0.2, 0.5])
        world_c = truth(ctrl) + rng.normal(0, s_w, (4, 2)); world_v = truth(val) + rng.normal(0, s_w, (3, 2))
        H, _ = cv2.findHomography((ctrl + rng.normal(0, s_img, (4, 2))).astype(np.float64), world_c.astype(np.float64), 0)
        if H is None:
            continue
        pv, _ = apply_h(H, val + rng.normal(0, s_img, (3, 2)))
        if float(np.max(np.linalg.norm(pv - world_v, axis=1))) > GATE_M:
            out.append(None); continue          # the app refuses it; counted separately
        proj, w = apply_h(H, clip); _, wc = apply_h(H, ctrl)
        side = np.sign(np.median(wc)); beyond = float(np.mean(np.sign(w) != side))
        err = np.linalg.norm(proj - truth(clip), axis=1); err[np.sign(w) != side] = np.inf
        unreliable = bool(beyond > 0 or np.quantile(err, 0.9) > UNRELIABLE_M)
        mag = magnification(H, clip) / magnification(H, ctrl).max()
        radius = float(np.mean([math.dist(hull.centroid.coords[0], tuple(p)) for p in ctrl]))
        outside = np.array([hull.exterior.distance(Point(*p)) / radius if not hull.covers(Point(*p)) else 0.0 for p in clip[:: max(1, len(clip) // 2000)]])
        out.append({"unreliable": unreliable, "beyond": beyond, "p90_error_m": round(float(np.quantile(err, 0.9)), 3) if beyond == 0 else None,
                    "mag": {str(R): float(np.mean(mag > R)) for R in M_GRID}, "out": {str(R): float(np.mean(outside > R)) for R in O_GRID},
                    "noise": [s_img, s_w]})
    return out


def fires(r, family, R, q):
    return r["beyond"] > 0 or r[family][str(R)] > q


def wilson(k, n):
    if n == 0:
        return [None, None]
    p, z = k / n, 1.96; c = (p + z * z / (2 * n)) / (1 + z * z / n); h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(c - h, 3), round(c + h, 3)]


def score(rows, family, R, q):
    bad = [r for r in rows if r["unreliable"]]; good = [r for r in rows if not r["unreliable"]]
    tp = sum(fires(r, family, R, q) for r in bad); fp = sum(fires(r, family, R, q) for r in good)
    return {"unreliable": len(bad), "reliable": len(good), "recall": round(tp / len(bad), 3) if bad else None,
            "recall_95ci": wilson(tp, len(bad)), "false_fallback": round(fp / len(good), 3) if good else None, "false_fallback_95ci": wilson(fp, len(good))}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--extract", type=Path, required=True); ap.add_argument("--brno", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True); ap.add_argument("--views", choices=["dev", "eval"], required=True)
    ap.add_argument("--frozen", type=Path, help="dev results.json (eval only)"); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    published = json.loads((a.brno / "published-calibrations.json").read_text())
    views = DEV_VIEWS if a.views == "dev" else EVAL_VIEWS
    all_rows, per_view = [], []
    for k, view in enumerate(views):
        gt = load_gt(a.brno / "dataset" / view / "gt_data.pkl")
        truth, truth_err = truth_map(published[view]["system_dubska_optimal_calib"], gt["distanceMeasurement"])
        rec = {"view": view, "truth_pair_ratio_error": truth_err}
        if truth_err["pair_ratio_error"] > 0.05:
            per_view.append({**rec, "status": "excluded: truth error > 0.05"}); continue
        meta = json.loads((a.extract / view / "meta.json").read_text())
        feet: dict[float, list] = {}
        for line in open(a.extract / view / "tracks.jsonl"):
            t = json.loads(line); feet.setdefault(t["time"], []).append(t["foot"])
        sims = simulate(view, feet, truth, meta["size"], np.random.default_rng(7 + (DEV_VIEWS + EVAL_VIEWS).index(view)))
        rows = [r for r in sims if r is not None]
        rec.update({"refused_by_app_gate": sum(r is None for r in sims), "counted": len(rows), "unreliable": sum(r["unreliable"] for r in rows),
                    "beyond_any": sum(r["beyond"] > 0 for r in rows)})
        per_view.append(rec); all_rows += [{**r, "view": view} for r in rows]
        print(json.dumps(rec), flush=True)
    out = {"format": "minivision.p05-07-result/1", "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(), "views": per_view}
    if a.views == "dev":
        grid = [{"family": f, "R": R, "q": q, **score(all_rows, f, R, q)} for f, Rs in (("mag", M_GRID), ("out", O_GRID)) for R in Rs for q in Q_GRID]
        for g in grid:
            g["youden"] = round((g["recall"] or 0) - (g["false_fallback"] or 0), 3)
        best = max(grid, key=lambda g: (g["youden"], -(g["false_fallback"] or 0), g["R"], g["q"]))
        out.update({"grid": grid, "selected": {k: best[k] for k in ("family", "R", "q")}, "dev_score": best})
        bad = [r for r in all_rows if r["unreliable"]]; good = [r for r in all_rows if not r["unreliable"]]
        out["horizon_only"] = {"recall": round(sum(r["beyond"] > 0 for r in bad) / max(1, len(bad)), 3),
                               "false_fallback": round(sum(r["beyond"] > 0 for r in good) / max(1, len(good)), 3)}
        print(json.dumps({"selected": out["selected"], "dev": best, "horizon_only": out["horizon_only"]}))
    else:
        sel = json.loads(a.frozen.read_text())["selected"]
        f, R, q = sel["family"], sel["R"], sel["q"]
        res = score(all_rows, f, R, q)
        bad = [r for r in all_rows if r["unreliable"]]; good = [r for r in all_rows if not r["unreliable"]]
        hz = {"recall": round(sum(r["beyond"] > 0 for r in bad) / max(1, len(bad)), 3), "false_fallback": round(sum(r["beyond"] > 0 for r in good) / max(1, len(good)), 3)}
        for v in per_view:
            rows = [r for r in all_rows if r["view"] == v["view"]]
            if rows:
                v["score"] = score(rows, f, R, q)
        out.update({"selected": sel, "evaluation": res, "horizon_only": hz,
                    "pass": bool(res["recall"] is not None and res["recall"] >= 0.85 and res["false_fallback"] is not None and res["false_fallback"] <= 0.20)})
        print(json.dumps({"evaluation": res, "horizon_only": hz, "pass": out["pass"]}))
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
