"""P04 pilot 002 stage 3: crop-level head (frozen arms A1/A2) or fine-tuned scores (A3); window score = max crop score.

Metrics and selection rules are those of pilot 001 (scripts/phase_four_head.py), so the result rows are comparable.
"""
from __future__ import annotations

import argparse, hashlib, json, math
from collections import defaultdict
from pathlib import Path

import numpy as np

from phase_four_head import alerts, auroc, average_precision, fit, label


def load(folder: Path, name: str):
    feats, meta = [], []
    for f in sorted(folder.glob(f"shard*.{name}.npy")):
        x = np.load(f).astype(np.float32)
        rows = [json.loads(l) for l in open(f.with_name(f.name.replace(f".{name}.npy", ".crops.jsonl")))]
        assert len(rows) == len(x), f
        feats.append(x); meta.extend(rows)
    return np.concatenate(feats), meta


def onset_label(r):
    """pilot 003 onset rule: windows ending 0-1 s before impact are negative ('not yet')."""
    y = label(r)
    if y is None and r["kind"] == "accident" and r["start"] + 2.0 < r["impact_time"] < r["start"] + 3.0:
        return 0
    return y


def poisson_ci(k, z=0.95):
    """Exact (Garwood) two-sided interval for a Poisson count, by bisection on the CDF."""
    def cdf(k, mu):  # log space: exp(-mu) underflows for mu > ~745
        if mu <= 0:
            return 1.0
        logs = [i * math.log(mu) - mu - math.lgamma(i + 1) for i in range(k + 1)]
        top = max(logs)
        return min(1.0, math.exp(top) * sum(math.exp(v - top) for v in logs))
    def solve(f, lo, hi):
        for _ in range(200):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) else (lo, mid)
        return (lo + hi) / 2
    a = (1 - z) / 2
    lower = 0.0 if k == 0 else solve(lambda mu: 1 - cdf(k - 1, mu) < a, 0.0, k + 50.0)
    upper = solve(lambda mu: cdf(k, mu) > a, 0.0, 3 * k + 50.0)
    return lower, upper


def traffic(rows, ws, split, thr):
    p = [ws.get((split, i), 0.0) for i in range(len(rows))]
    secs = sum(max(r["end"] for r in rows if r["source"] == s) for s in {r["source"] for r in rows})
    n = len(alerts(rows, p, thr)); lo, hi = poisson_ci(n)
    return {"sources": len({r["source"] for r in rows}), "minutes": round(secs / 60, 2), "windows_scored": sum((split, i) in ws for i in range(len(rows))),
            "alerts": n, "alerts_per_hour": round(n / secs * 3600, 2), "alerts_per_hour_95ci": [round(lo / secs * 3600, 2), round(hi / secs * 3600, 2)]}


def window_scores(meta, crop_scores):
    out = defaultdict(float)
    for m, s in zip(meta, crop_scores):
        k = (m["split"], m["window_index"])
        out[k] = max(out[k], float(s))
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--features", type=Path); ap.add_argument("--name", required=True)
    ap.add_argument("--plan", type=Path); ap.add_argument("--windows", type=Path); ap.add_argument("--impact-region", type=Path)
    ap.add_argument("--scores-only", action="store_true", help="features are fine-tuned logits (A3)"); ap.add_argument("--output", type=Path)
    ap.add_argument("--label-rule", choices=["base", "onset"], default="base", help="labels used for L2 and threshold selection")
    ap.add_argument("--extra-traffic", action="append", default=[], help="additional all-negative windows split (e.g. aicity_traffic)")
    ap.add_argument("--extra-select", action="append", default=[], help="all-negative windows split added to threshold selection (e.g. aicity_select)")
    ap.add_argument("--curve-traffic", default=None, help="traffic split for the descriptive dev-miss vs false-alert curve")
    a = ap.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    x, meta = load(a.features, a.name)
    sel_label = onset_label if a.label_rule == "onset" else label
    rows = {s: [json.loads(l) for l in open(a.windows / f"{s}.windows.jsonl")] for s in ("train", "select", "dev", "eval_traffic")}
    split = np.array([m["split"] for m in meta])
    if a.scores_only:
        crop_p = 1 / (1 + np.exp(-x[:, 0])); grid, best = [], {"l2": None}
    else:
        tr = (split == "train") & np.array([m["crop_label"] is not None for m in meta])
        mu, sd = x[tr].mean(0), x[tr].std(0) + 1e-6; z = (x - mu) / sd
        y = np.array([m["crop_label"] for m in meta], dtype=object)
        Xt, Yt = z[tr], y[tr].astype(float)
        grid = []
        for l2 in [0.01, 0.1, 1.0, 10.0, 100.0]:
            w, b = fit(Xt, Yt, l2); p = 1 / (1 + np.exp(-(z @ w + b))); ws = window_scores(meta, p)
            sel = [(sel_label(r), ws[("select", i)]) for i, r in enumerate(rows["select"]) if sel_label(r) is not None and ("select", i) in ws]
            grid.append({"l2": l2, "select_window_ap": average_precision(np.array([q[0] for q in sel], float), np.array([q[1] for q in sel]))})
        best = max(grid, key=lambda g: g["select_window_ap"]); w, b = fit(Xt, Yt, best["l2"])
        crop_p = 1 / (1 + np.exp(-(z @ w + b)))
    ws = window_scores(meta, crop_p)
    sel = [(sel_label(r), ws[("select", i)]) for i, r in enumerate(rows["select"]) if sel_label(r) is not None and ("select", i) in ws]
    for n in a.extra_select:
        er = [json.loads(l) for l in open(a.windows / f"{n}.windows.jsonl")]
        sel += [(0, ws[(n, i)]) for i in range(len(er)) if (n, i) in ws]
    ys, ps = np.array([q[0] for q in sel], float), np.array([q[1] for q in sel])
    def f1(th):
        pr = ps >= th; tp = (pr & (ys == 1)).sum(); return 2 * tp / (pr.sum() + (ys == 1).sum())
    thr = float(max(np.unique(np.round(ps, 4)), key=lambda t: (f1(t), t)))
    no_det = set()
    if a.impact_region and a.impact_region.exists():
        res = json.loads(a.impact_region.read_text())
        no_det = {c["clip"] for c in res["clips"] if all(v["coverage_any"] < 0.1 for k, v in c["detectors"].items() if k in ("yolov8n", "yolo26n"))}
    clips = defaultdict(list)
    for i, r in enumerate(rows["dev"]):
        clips[r["source"]].append((r["start"], ws.get(("dev", i), 0.0), r["impact_time"]))
    per = []
    for cid, items in clips.items():
        items.sort(); t = items[0][2]
        first = next((s + 1.0 for s, v, _ in items if v >= thr), None)
        peak = max(items, key=lambda q: q[1])[0] + 1.0
        outcome = "miss" if first is None or first > t + 2.0 else ("hit" if abs(first - t) <= 1.0 else ("early" if first < t - 1.0 else "late"))
        per.append({"clip": cid, "impact_time": t, "first_alert": first, "outcome": outcome, "peak_centre": peak,
                    "peak_hit": abs(peak - t) <= 1.0, "no_detector_at_crash_spot": cid in no_det})
    yd = np.array([label(r) if label(r) is not None else -1 for r in rows["dev"]]); pd_ = np.array([ws.get(("dev", i), 0.0) for i in range(len(rows["dev"]))])
    extra = {n: traffic([json.loads(l) for l in open(a.windows / f"{n}.windows.jsonl")], ws, n, thr) for n in a.extra_traffic}
    def summary(rs):
        return {"clips": len(rs), **{k: sum(r["outcome"] == k for r in rs) for k in ("hit", "early", "late", "miss")}, "peak_hit": sum(r["peak_hit"] for r in rs)} if rs else None
    curve = []
    if a.curve_traffic:
        tr_rows = [json.loads(l) for l in open(a.windows / f"{a.curve_traffic}.windows.jsonl")]
        for th in sorted({round(float(v), 5) for v in np.quantile(pd_, np.linspace(0.5, 1.0, 100))} | {thr}):
            outs = []
            for cid, items in clips.items():
                t = items[0][2]; first = next((s + 1.0 for s, v, _ in sorted(items) if v >= th), None)
                outs.append("miss" if first is None or first > t + 2.0 else ("hit" if abs(first - t) <= 1.0 else ("early" if first < t - 1.0 else "late")))
            tf = traffic(tr_rows, ws, a.curve_traffic, th)
            curve.append({"threshold": th, **{k: outs.count(k) for k in ("hit", "early", "late", "miss")}, "alerts_per_hour": tf["alerts_per_hour"]})
    out = {"format": "minivision.p04-pilot-002-result/1", "arm": a.name, "label_rule": a.label_rule, "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(),
           "crops": len(meta), "l2_grid": grid, "chosen_l2": best["l2"], "threshold": thr, "select_window_f1": float(f1(thr)),
           "select_window_ap": average_precision(ys, ps),
           "dev": {"all": summary(per), "no_detector_at_crash_spot": summary([r for r in per if r["no_detector_at_crash_spot"]]),
                   "window_auroc": auroc(yd[yd >= 0], pd_[yd >= 0])},
           "ordinary_traffic": traffic(rows["eval_traffic"], ws, "eval_traffic", thr), "long_false_alarm": extra, "extra_select": a.extra_select,
           "descriptive_curve_note": "thresholds swept on dev itself: describes the trade-off, not an operating point", "curve": curve,
           "clips": sorted(per, key=lambda r: r["clip"])}
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: out[k] for k in ("arm", "label_rule", "crops", "chosen_l2", "threshold", "select_window_ap", "dev", "ordinary_traffic", "long_false_alarm")}, indent=1))


if __name__ == "__main__":
    main()
