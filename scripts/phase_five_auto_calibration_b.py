"""P05-02b stage 2: calibration from detected-vehicle tracks and in-box edges; scored on BrnoCompSpeed surveyed distances.

Inputs per view: <extract>/<view>/tracks.jsonl, edges.npy, meta.json (scripts/phase_five_tracks_edges.py) and
data/brnocompspeed/dataset/<view>/gt_data.pkl. Parameters are fixed by plans/p05-02b-auto-calibration.json.
"""
from __future__ import annotations

import argparse, hashlib, json, math, sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from brno_gt import load_gt  # noqa: E402
from phase_five_auto_calibration import angle_to_vp, ground_coords, ransac_vp, straight_lines  # noqa: E402

DEV_VIEWS = ["session0_left", "session0_center", "session0_right"]
EVAL_VIEWS = [f"session{s}_{p}" for s in range(1, 7) for p in ("left", "center", "right")]


def vp_direction_angle(c, d, vp):
    return angle_to_vp((c, d, None), vp)


def edge_lines(edges, vp1, min_off_vp1=15.0, min_off_vertical=15.0):
    out = []
    for x1, y1, x2, y2, _ in edges:
        p, q = np.array([x1, y1]), np.array([x2, y2]); d = q - p; L = np.linalg.norm(d)
        if L < 12:
            continue
        d = d / L; c = (p + q) / 2
        if math.degrees(math.acos(min(1.0, abs(d[1])))) < min_off_vertical:  # near-vertical: VP3 family
            continue
        if vp_direction_angle(c, d, vp1) < min_off_vp1:
            continue
        out.append((c, d, np.cross([*c, 1.0], [*(c + d), 1.0])))
    return out


def calibrate(tracks, edges, size, rng, plan):
    w, h = size; pp = np.array([w / 2, h / 2]); rec = {}
    lines = straight_lines(tracks, plan["min_len_px"], plan["max_rms_px"], (plan["segment_points"], plan["segment_points"] // 2))
    rec["track_segments"] = len(lines)
    vp1, in1 = ransac_vp(lines, rng) if len(lines) >= 3 else (None, [])
    if vp1 is None or abs(vp1[2]) < 1e-9:
        return {**rec, "status": "abstain: no main traffic direction"}
    rec["vp1_inliers"] = len(in1)
    v1 = vp1[:2] / vp1[2]
    rest = [l for k, l in enumerate(lines) if k not in set(in1) and vp_direction_angle(l[0], l[1], vp1) >= 20.0]
    vp2, in2 = ransac_vp(rest, rng) if len(rest) >= 3 else (None, [])
    source = "motion"
    ok2 = vp2 is not None and len(in2) >= 20 and abs(vp2[2]) > 1e-9 and float(np.dot(v1 - pp, vp2[:2] / vp2[2] - pp)) < 0
    if not ok2:
        el = edge_lines(edges, vp1)
        rec["edge_segments"] = len(el)
        vp2, in2 = (None, [])
        if len(el) >= 3:
            # RANSAC restricted to candidates on the opposite side of pp from VP1 (orthogonality)
            best, inl = None, []
            for _ in range(4000):
                i, j = rng.choice(len(el), 2, replace=False)
                vp = np.cross(el[i][2], el[j][2])
                if np.linalg.norm(vp) < 1e-12 or abs(vp[2]) < 1e-12:
                    continue
                vp = vp / np.linalg.norm(vp)
                if float(np.dot(v1 - pp, vp[:2] / vp[2] - pp)) >= 0:
                    continue
                cur = [k for k, l in enumerate(el) if angle_to_vp(l, vp) < 2.0]
                if len(cur) > len(inl):
                    best, inl = vp, cur
            if best is not None and len(inl) >= 3:
                A = np.stack([el[k][2] / np.linalg.norm(el[k][2][:2]) for k in inl]); vp2 = np.linalg.svd(A)[2][-1]; in2 = inl
        source = "edges"
    rec.update({"vp2_source": source, "vp2_inliers": len(in2)})
    if vp2 is None or abs(vp2[2]) < 1e-9:
        return {**rec, "status": "abstain: no second direction"}
    v2 = vp2[:2] / vp2[2]
    f2 = -float(np.dot(v1 - pp, v2 - pp))
    if f2 <= 0:
        return {**rec, "status": "abstain: vanishing points inconsistent with orthogonal directions"}
    f = math.sqrt(f2); K = np.array([[f, 0, pp[0]], [0, f, pp[1]], [0, 0, 1.0]])
    r1 = np.linalg.inv(K) @ [*v1, 1]; r1 /= np.linalg.norm(r1); r2 = np.linalg.inv(K) @ [*v2, 1]; r2 -= r1 * (r1 @ r2); r2 /= np.linalg.norm(r2)
    return {**rec, "status": "calibrated", "focal_px": round(f, 1), "vp1": [round(float(x), 1) for x in v1], "vp2": [round(float(x), 1) for x in v2],
            "_K": K, "_r": (r1, r2)}


def from_published(cal):
    """Brno convention: vp1, vp2, pp in pixels."""
    v1, v2, pp = np.array(cal["vp1"], float), np.array(cal["vp2"], float), np.array(cal["pp"], float)
    f2 = -float(np.dot(v1 - pp, v2 - pp))
    if f2 <= 0:
        return None
    f = math.sqrt(f2); K = np.array([[f, 0, pp[0]], [0, f, pp[1]], [0, 0, 1.0]])
    r1 = np.linalg.inv(K) @ [*v1, 1]; r1 /= np.linalg.norm(r1); r2 = np.linalg.inv(K) @ [*v2, 1]; r2 -= r1 * (r1 @ r2); r2 /= np.linalg.norm(r2)
    return K, (r1, r2)


def pair_errors(pairs, fn):
    """fn maps Nx2 pixels -> Nx2 plane coords (or None). Returns normalised pair-ratio error overall/along/across."""
    p1 = np.array([d["p1"][:2] / d["p1"][2] for d in pairs]); p2 = np.array([d["p2"][:2] / d["p2"][2] for d in pairs])
    g1, g2 = fn(p1), fn(p2)
    if g1 is None or not (np.all(np.isfinite(g1)) and np.all(np.isfinite(g2))):
        return None
    pred = np.linalg.norm(g1 - g2, axis=1); true = np.array([d["distance"] for d in pairs]); along = np.array([bool(d["toVP1"]) for d in pairs])
    r = pred / true; r = r / np.median(r); e = np.abs(r - 1)
    return {"pair_ratio_error": round(float(np.median(e)), 3), "along": round(float(np.median(e[along])), 3) if along.any() else None,
            "across": round(float(np.median(e[~along])), 3) if (~along).any() else None, "max": round(float(e.max()), 3), "pairs": len(pairs)}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--extract", type=Path, required=True); ap.add_argument("--brno", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True); ap.add_argument("--views", choices=["dev", "eval"], required=True); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args(); plan = json.loads(a.plan.read_text())["method_parameters"]
    if a.output.exists():
        raise FileExistsError(a.output)
    published = json.loads((a.brno / "published-calibrations.json").read_text())
    rows = []
    for view in DEV_VIEWS if a.views == "dev" else EVAL_VIEWS:
        rng = np.random.default_rng(9)
        gt = load_gt(a.brno / "dataset" / view / "gt_data.pkl"); pairs = gt["distanceMeasurement"]
        rec = {"view": view, "image_space": pair_errors(pairs, lambda p: p)}
        pub = published.get(view, {}).get("system_dubska_bmvc14")
        if pub and (m := from_published(pub)):
            rec["dubska_bmvc14"] = pair_errors(pairs, lambda p, m=m: ground_coords(p, m[0], *m[1]))
        d = a.extract / view
        if not (d / "tracks.jsonl").exists():
            rows.append({**rec, "status": "abstain: no extraction"}); continue
        meta = json.loads((d / "meta.json").read_text()); tracks = defaultdict(list)
        for l in open(d / "tracks.jsonl"):
            t = json.loads(l); tracks[t["id"]].append(t["foot"])
        edges = np.load(d / "edges.npy")
        cal = calibrate(tracks, edges, meta["size"], rng, plan)
        if cal["status"] == "calibrated":
            K, (r1, r2) = cal.pop("_K"), cal.pop("_r")
            pts = np.array([d[k][:2] / d[k][2] for d in pairs for k in ("p1", "p2")])
            side = (np.linalg.inv(K) @ np.c_[pts, np.ones(len(pts))].T).T @ np.cross(r1, r2)   # all points on one side of the horizon
            cal["auto"] = pair_errors(pairs, lambda p: ground_coords(p, K, r1, r2)) if (np.all(side > 0) or np.all(side < 0)) else None
            if cal["auto"] is None:
                cal["status"] = "abstain: reference points beyond the horizon"
        rec.update(cal); rec["tracks"] = len(tracks); rec["edges"] = int(len(edges))
        rec["pass"] = bool(rec["status"] == "calibrated" and rec["auto"]["pair_ratio_error"] <= 0.10 and rec["auto"]["pair_ratio_error"] < rec["image_space"]["pair_ratio_error"])
        rows.append(rec); print(json.dumps({k: rec.get(k) for k in ("view", "status", "vp2_source", "auto", "image_space", "dubska_bmvc14", "pass")}), flush=True)
    summary = {"views": len(rows), "calibrated": sum(r.get("status") == "calibrated" for r in rows), "pass": sum(r.get("pass", False) for r in rows),
               "rule": "eval: pass on >= 12 of 18 views", "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest()}
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps({"summary": summary, "views": rows}, indent=1))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
