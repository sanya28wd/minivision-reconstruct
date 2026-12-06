"""P05-02a: automatic relative ground-plane calibration from vehicle motion (plans/p05-02a-auto-calibration.json).

Per camera, from straight vehicle paths (bottom-centre points of ground-truth boxes in stage A):
  VP1 = RANSAC intersection of the dominant family of straight-path lines; VP2 = the same on the remaining lines
  (crossing traffic). Principal point = image centre, square pixels; f = sqrt(-(v1 - c).(v2 - c)).
  Ground point of pixel x: ray d = K^-1 x, plane normal n = r1 x r2, X = d / (n.d), plane coordinates (r1.X, r2.X)
  -> metric up to one unknown scale.
Evaluation against the qualified CityFlow homographies (P05-03a): optimal similarity (Procrustes with scale) from
auto plane coordinates to reference metres; residual and pairwise distance-ratio error. Baseline: raw image coordinates
fitted the same way. Only text files and roi.jpg (for the image size) are read.
"""
from __future__ import annotations

import argparse, json, math, zipfile
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from phase_five_cityflow_reference import CENTRES, parse_calibration, to_metres


def straight_lines(tracks, min_len_px=80.0, max_rms_px=3.0, segment=None):
    """Whole tracks (stage A) or, with segment=(length, step) in points, overlapping straight segments (stage A2)."""
    pieces = []
    for pts in tracks.values():
        p = np.asarray(pts, float)
        if segment is None:
            pieces.append(p)
        else:
            L, step = segment
            pieces += [p[i:i + L] for i in range(0, max(len(p) - L, 0) + 1, step)]
    lines = []
    for p in pieces:
        if len(p) < 10:
            continue
        if np.linalg.norm(p[-1] - p[0]) < min_len_px:
            continue
        c = p.mean(0); u, s, vt = np.linalg.svd(p - c); d = vt[0]; nrm = np.array([-d[1], d[0]])
        if np.sqrt(np.mean(((p - c) @ nrm) ** 2)) > max_rms_px:
            continue
        lines.append((c, d, np.cross([*c, 1.0], [*(c + d), 1.0])))
    return lines


def angle_to_vp(line, vp):
    c, d, _ = line
    if abs(vp[2]) < 1e-9:  # point at infinity: direction
        v = vp[:2]
    else:
        v = vp[:2] / vp[2] - c
    n = np.linalg.norm(v)
    if n < 1e-9:
        return 90.0
    cosang = abs(float(np.dot(v / n, d)))
    return math.degrees(math.acos(min(1.0, cosang)))


def ransac_vp(lines, rng, iters=2000, tol_deg=2.0):
    best, inl = None, []
    for _ in range(iters):
        i, j = rng.choice(len(lines), 2, replace=False)
        vp = np.cross(lines[i][2], lines[j][2])
        if np.linalg.norm(vp) < 1e-12:
            continue
        vp = vp / np.linalg.norm(vp)
        cur = [k for k, l in enumerate(lines) if angle_to_vp(l, vp) < tol_deg]
        if len(cur) > len(inl):
            best, inl = vp, cur
    if best is None or len(inl) < 3:
        return None, []
    A = np.stack([lines[k][2] / np.linalg.norm(lines[k][2][:2]) for k in inl])  # least squares: min |A vp|
    vp = np.linalg.svd(A)[2][-1]
    return vp, inl


def ground_coords(px, K, r1, r2):
    n = np.cross(r1, r2)
    d = (np.linalg.inv(K) @ np.c_[px, np.ones(len(px))].T).T
    X = d / (d @ n)[:, None]
    return np.stack([X @ r1, X @ r2], 1)


def similarity_fit(src, dst):
    """Least-squares similarity (with reflection allowed) src->dst; returns residuals."""
    ms, md = src.mean(0), dst.mean(0); S, D = src - ms, dst - md
    best = None
    for flip in (1, -1):
        Sf = S * np.array([1, flip])
        U, s, Vt = np.linalg.svd(Sf.T @ D); R = U @ Vt
        if np.linalg.det(R) < 0:
            continue
        scale = s.sum() / (Sf ** 2).sum()
        res = np.linalg.norm(scale * Sf @ R - D, axis=1)
        if best is None or res.mean() < best.mean():
            best = res
    return best


def pair_ratio_error(src, dst, rng, n=2000):
    i = rng.integers(0, len(src), n); j = rng.integers(0, len(src), n); m = i != j
    ds = np.linalg.norm(src[i[m]] - src[j[m]], axis=1); dd = np.linalg.norm(dst[i[m]] - dst[j[m]], axis=1)
    ok = dd > 2.0
    r = ds[ok] / dd[ok]; r = r / np.median(r)
    return float(np.median(np.abs(r - 1)))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--zip", type=Path, required=True); ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args(); plan = json.loads(a.plan.read_text())
    if a.output.exists():
        raise FileExistsError(a.output)
    z = zipfile.ZipFile(a.zip); rng = np.random.default_rng(9); rows = []
    for split, sc, cam in plan["cameras"]:
        base = f"{split}/{sc}/{cam}"
        roi = cv2.imdecode(np.frombuffer(z.read(f"{base}/roi.jpg"), np.uint8), cv2.IMREAD_GRAYSCALE); h, w = roi.shape
        cal = parse_calibration(z.read(f"{base}/calibration.txt").decode())
        gt = np.array([[float(v) for v in l.split(",")[:6]] for l in z.read(f"{base}/gt/gt.txt").decode().split("\n") if l.strip()])
        foot = np.stack([gt[:, 2] + gt[:, 4] / 2, gt[:, 3] + gt[:, 5]], 1)
        tracks = defaultdict(list)
        for (f, vid), p in sorted(zip(map(tuple, gt[:, :2].astype(int)), foot), key=lambda q: q[0]):
            tracks[vid].append(p)
        seg = plan.get("segment_points"); lines = straight_lines(tracks, plan.get("min_len_px", 80.0), plan.get("max_rms_px", 3.0),
                                                              (seg, seg // 2) if seg else None)
        rec = {"scenario": sc, "camera": cam, "size": [w, h], "tracks": len(tracks), "straight_lines": len(lines), "distorted_reference": "K" in cal}
        ref = to_metres(cal, foot, CENTRES[sc])
        rec["baseline_image_space"] = {"median_residual_m": round(float(np.median(similarity_fit(foot, ref))), 2),
                                       "pair_ratio_error": round(pair_ratio_error(foot, ref, rng), 3)}
        vp1, in1 = ransac_vp(lines, rng) if len(lines) >= 3 else (None, [])
        rest = [l for k, l in enumerate(lines) if k not in set(in1)]
        vp2, in2 = ransac_vp(rest, rng) if len(rest) >= 3 else (None, [])
        rec.update({"vp1_inliers": len(in1), "vp2_inliers": len(in2)})
        if vp1 is None or vp2 is None or abs(vp1[2]) < 1e-9 or abs(vp2[2]) < 1e-9:
            rec["status"] = "abstain: fewer than two vanishing directions"; rows.append(rec); continue
        c = np.array([w / 2, h / 2]); v1, v2 = vp1[:2] / vp1[2], vp2[:2] / vp2[2]
        f2 = -float(np.dot(v1 - c, v2 - c))
        if f2 <= 0:
            rec["status"] = "abstain: vanishing points inconsistent with orthogonal roads"; rows.append(rec); continue
        f = math.sqrt(f2); K = np.array([[f, 0, c[0]], [0, f, c[1]], [0, 0, 1.0]])
        r1 = np.linalg.inv(K) @ [*v1, 1]; r1 /= np.linalg.norm(r1); r2 = np.linalg.inv(K) @ [*v2, 1]; r2 -= r1 * (r1 @ r2); r2 /= np.linalg.norm(r2)
        g = ground_coords(foot, K, r1, r2)
        if not np.all(np.isfinite(g)):
            rec["status"] = "abstain: points beyond the horizon"; rows.append(rec); continue
        rec.update({"status": "calibrated", "focal_px": round(f, 1), "vp1": [round(float(x), 1) for x in v1], "vp2": [round(float(x), 1) for x in v2],
                    "auto": {"median_residual_m": round(float(np.median(similarity_fit(g, ref))), 2), "pair_ratio_error": round(pair_ratio_error(g, ref, rng), 3)},
                    "reference_extent_m": round(float(np.linalg.norm(ref.max(0) - ref.min(0))), 1)})
        rows.append(rec)
        print(json.dumps({k: rec[k] for k in ("scenario", "camera", "status", "auto", "baseline_image_space")}), flush=True)
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
