"""P04-03/04 pilot: train the declared logistic head on cached features and evaluate whole-clip alerts."""
from __future__ import annotations

import argparse, hashlib, json
from pathlib import Path

import numpy as np
import torch


def load(folder: Path, split: str):
    x = np.load(folder / f"{split}.features.npy")
    rows = [json.loads(l) for l in open(folder / f"{split}.windows.jsonl")]
    assert len(rows) == len(x), split
    return x, rows


def label(r) -> int | None:
    if r["kind"] == "ua":
        return 0
    s, t = r["start"], r["impact_time"]
    if s + 0.25 <= t <= s + 1.75:
        return 1
    if s + 2.0 <= t - 1.0:
        return 0
    return None


def average_precision(y, p):
    order = np.argsort(-p); y = y[order]; tp = np.cumsum(y); prec = tp / np.arange(1, len(y) + 1)
    return float((prec * y).sum() / max(y.sum(), 1))


def auroc(y, p):
    pos, neg = p[y == 1], p[y == 0]
    if not len(pos) or not len(neg):
        return None
    ranks = np.argsort(np.argsort(np.r_[pos, neg])) + 1
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def fit(x, y, l2):
    torch.manual_seed(9)
    X, Y = torch.tensor(x, dtype=torch.float64), torch.tensor(y, dtype=torch.float64)
    w = torch.zeros(X.shape[1], dtype=torch.float64, requires_grad=True); b = torch.zeros(1, dtype=torch.float64, requires_grad=True)
    pw = (Y == 0).sum() / (Y == 1).sum()
    opt = torch.optim.LBFGS([w, b], max_iter=200, line_search_fn="strong_wolfe")
    def closure():
        opt.zero_grad()
        z = X @ w + b
        loss = torch.nn.functional.binary_cross_entropy_with_logits(z, Y, pos_weight=pw) + l2 * (w ** 2).sum()
        loss.backward(); return loss
    opt.step(closure)
    return w.detach().numpy(), float(b.detach())


def scores(x, w, b):
    return 1 / (1 + np.exp(-(x @ w + b)))


def alerts(rows, p, thr):
    """Group consecutive above-threshold windows per source into alerts (start-centre time)."""
    out, by = [], {}
    for r, s in zip(rows, p):
        by.setdefault(r["source"], []).append((r["start"], s))
    for src, items in by.items():
        items.sort(); active = False
        for start, s in items:
            if s >= thr and not active:
                out.append((src, start + 1.0)); active = True
            elif s < thr:
                active = False
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--features", type=Path); ap.add_argument("--plan", type=Path)
    ap.add_argument("--impact-region", type=Path, help="P02-03b results.json for the no-detection subgroup"); ap.add_argument("--output", type=Path)
    a = ap.parse_args(); plan = json.loads(a.plan.read_text())
    if a.output.exists():
        raise FileExistsError(a.output)
    xt, rt = load(a.features, "train"); xs, rs = load(a.features, "select"); xd, rd = load(a.features, "dev"); xe, re_ = load(a.features, "eval_traffic")
    mu, sd = xt.mean(0), xt.std(0) + 1e-6
    z = lambda x: (x - mu) / sd
    def labelled(x, rows):
        keep = [(i, label(r)) for i, r in enumerate(rows) if label(r) is not None]
        return z(x[[i for i, _ in keep]]), np.array([l for _, l in keep], float), [rows[i] for i, _ in keep]
    Xt, Yt, _ = labelled(xt, rt); Xs, Ys, _ = labelled(xs, rs)
    grid = []
    for l2 in plan["head"]["l2_grid"]:
        w, b = fit(Xt, Yt, l2); grid.append({"l2": l2, "select_ap": average_precision(Ys, scores(Xs, w, b))})
    best = max(grid, key=lambda g: g["select_ap"]); w, b = fit(Xt, Yt, best["l2"])
    ps = scores(Xs, w, b); cands = np.unique(np.round(ps, 4))
    def f1(th):
        pred = ps >= th; tp = (pred & (Ys == 1)).sum(); return 2 * tp / (pred.sum() + (Ys == 1).sum())
    thr = float(max(cands, key=lambda t: (f1(t), t)))
    # dev evaluation
    pd_ = scores(z(xd), w, b); clips = {}
    for r, s in zip(rd, pd_):
        clips.setdefault(r["source"], {"t": r["impact_time"], "w": []})["w"].append((r["start"], float(s)))
    no_det = set()
    if a.impact_region and a.impact_region.exists():
        res = json.loads(a.impact_region.read_text())
        no_det = {c["clip"] for c in res["clips"] if all(v["coverage_any"] < 0.1 for k, v in c["detectors"].items() if k in ("yolov8n", "yolo26n"))}
    per = []
    for cid, c in clips.items():
        c["w"].sort(); t = c["t"]
        first = next((s + 1.0 for s, v in c["w"] if v >= thr), None)
        peak = max(c["w"], key=lambda q: q[1])[0] + 1.0
        outcome = "miss" if first is None or first > t + 2.0 else ("hit" if abs(first - t) <= 1.0 else ("early" if first < t - 1.0 else "late"))
        per.append({"clip": cid, "impact_time": t, "first_alert": first, "outcome": outcome, "peak_centre": peak,
                    "peak_hit": abs(peak - t) <= 1.0, "max_score": max(v for _, v in c["w"]), "no_detector_at_crash_spot": cid in no_det})
    yd = np.array([label(r) if label(r) is not None else -1 for r in rd]); m = yd >= 0
    traffic_seconds = sum(max(r["end"] for r in re_ if r["source"] == s) for s in {r["source"] for r in re_})
    fa = alerts(re_, scores(z(xe), w, b), thr)
    sel_traffic = [r for r in rs if r["kind"] == "ua"]; sel_idx = [i for i, r in enumerate(rs) if r["kind"] == "ua"]
    fa_sel = alerts(sel_traffic, scores(z(xs[sel_idx]), w, b), thr)
    sel_seconds = sum(max(r["end"] for r in sel_traffic if r["source"] == s) for s in {r["source"] for r in sel_traffic})
    def summary(rows):
        n = len(rows)
        return {"clips": n, **{k: sum(r["outcome"] == k for r in rows) for k in ("hit", "early", "late", "miss")},
                "peak_hit": sum(r["peak_hit"] for r in rows)} if n else None
    result = {"format": "minivision.p04-pilot-result/1", "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(),
              "train_windows": {"positive": int(Yt.sum()), "negative": int((Yt == 0).sum())},
              "select_windows": {"positive": int(Ys.sum()), "negative": int((Ys == 0).sum())},
              "l2_grid": grid, "chosen_l2": best["l2"], "threshold": thr, "select_window_f1": float(f1(thr)),
              "dev": {"all": summary(per), "no_detector_at_crash_spot": summary([r for r in per if r["no_detector_at_crash_spot"]]),
                      "window_auroc": auroc(yd[m], pd_[m])},
              "ordinary_traffic": {"evaluation_minutes": round(traffic_seconds / 60, 2), "evaluation_alerts": len(fa),
                                   "evaluation_alerts_per_hour": round(len(fa) / traffic_seconds * 3600, 2),
                                   "selection_minutes": round(sel_seconds / 60, 2), "selection_alerts": len(fa_sel)},
              "clips": sorted(per, key=lambda r: r["clip"])}
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps(result, indent=1))
    np.savez(a.output / "head.npz", w=w, b=b, mu=mu, sd=sd, threshold=thr)
    print(json.dumps({k: result[k] for k in ("train_windows", "select_windows", "chosen_l2", "threshold", "select_window_f1", "dev", "ordinary_traffic")}, indent=1))


if __name__ == "__main__":
    main()
