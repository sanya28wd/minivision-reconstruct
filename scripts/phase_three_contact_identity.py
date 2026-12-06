"""P03-06a: score the contact-aware identity pass (plans/p03-06a-contact-identity.json).

Crash part: per clip, YOLOv8n + BoT-SORT (fuse_score off) over impact-3 s .. impact+2 s, cached in --cache so the
contact pass can be re-scored without re-running detection; then participants kept across impact for
  tracker   - the tracker alone (as P03-05d)
  contact   - after resolve_contacts, observed + contact_estimated boxes
  contact_observed_only - after resolve_contacts, observed boxes only
UA part (--ua-root): rescoring of cached P03-05c botsort_nofuse UA-DETRAC tracks with the P03-02 identity scorer.
Only clips whose registry split equals --split and are development_allowed are opened.
"""
from __future__ import annotations

import argparse, csv, hashlib, json, sys
from collections import Counter
from math import comb
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from phase_three_crash_continuity import participant_metrics, run_tracks  # noqa: E402
from minivision_reconstruct.perception.configuration import load_detector_configuration  # noqa: E402
from minivision_reconstruct.perception.contact_identity import ContactParameters, resolve_contacts  # noqa: E402
from minivision_reconstruct.perception.detector import YoloDetector  # noqa: E402

TRACKER = "configs/botsort_p03_noreid_nofuse.json"


def mcnemar_one_sided(gained: int, lost: int) -> float:
    n = gained + lost
    return sum(comb(n, k) for k in range(gained, n + 1)) / 2 ** n if n else 1.0


def majority(frames: dict[int, list], gt: dict[int, tuple], lo: int, hi: int):
    from phase_three_crash_continuity import iou
    c = Counter()
    for f in range(lo, hi):
        best = max(((iou(b, gt[f]), t) for t, b in frames.get(f, [])), default=(0.0, None)) if f in gt else (0.0, None)
        if best[0] >= 0.5:
            c[best[1]] += 1
    return c.most_common(1)[0][0] if c else None


def score_clip(tracks: dict[int, list], gt: dict[int, dict], impact: int, fps: float, params: ContactParameters):
    lo, hi = impact - round(2 * fps), impact + round(2 * fps)
    out, events = resolve_contacts(tracks, fps, params)
    variants = {"tracker": tracks, "contact": {}, "contact_observed_only": {}}
    for o in out:
        if o.state in ("observed", "contact_estimated"):
            variants["contact"].setdefault(o.frame, []).append((o.track_id, o.box))
        if o.state == "observed":
            variants["contact_observed_only"].setdefault(o.frame, []).append((o.track_id, o.box))
    one = round(fps); ids = list(gt)
    res = {}
    for name, frames in variants.items():
        per = {str(p): participant_metrics(frames, {f: b for f, b in gt[p].items() if lo <= f <= hi}, impact, fps) for p in ids}
        before = {p: majority(frames, gt[p], impact - one, impact) for p in ids}
        after = {p: majority(frames, gt[p], impact + 1, impact + one + 1) for p in ids}
        for p in ids:
            partner = [q for q in ids if q != p][0]
            per[str(p)]["wrong_swap"] = after[p] is not None and after[p] == before[partner]
        res[name] = per
    return res, [{"kind": e.kind, "frame": e.frame, "carrier": e.carrier, "members": list(e.members), **e.detail} for e in events]


def crash_part(a, repo, plan, params):
    registry = {r["local_video_id"]: r for r in csv.DictReader(open(repo / "data/registry.csv"))}
    sub = {r["local_video_id"]: r for r in csv.DictReader(open(repo / a.subset))}
    detector = None; clips = []
    a.cache.mkdir(parents=True, exist_ok=True)
    for clip in json.loads(a.participants.read_text())["clips"]:
        vid = clip["clip"]
        if vid not in sub or sub[vid]["split"] != a.split:
            continue
        if registry.get(vid, {}).get("split") != a.split or registry.get(vid, {}).get("development_allowed") != "true":
            raise PermissionError(vid)
        row = sub[vid]; ids = [int(i) for i in clip["participant_ids"]]
        if len(ids) != 2:
            continue
        ann = json.loads((repo / "data/accident/synthetic/synthetic_videos/annotations" / f"{vid}.json").read_text())
        first = ann["base"][0]["iteration"]; gt = {p: {} for p in ids}
        for b in ann["base"]:
            for o in b["objects"]:
                if int(o["id"]) in gt:
                    (x1, y1), (x2, y2) = o["2d_bbox"]; gt[int(o["id"])][b["iteration"] - first] = (x1, y1, x2, y2)
        path = repo / "data/accident/synthetic" / row["rgb_path"]; impact = int(clip["impact_frame"])
        sha = hashlib.sha256(path.read_bytes()).hexdigest(); cache = a.cache / f"{vid}.{sha[:12]}.json"
        if cache.exists():
            c = json.loads(cache.read_text()); tracks = {int(f): [(t, tuple(b)) for t, b in v] for f, v in c["frames"].items()}; fps = c["fps"]
        else:
            detector = detector or YoloDetector(load_detector_configuration(repo / plan["detector_config"]))
            fps0 = float(row["no_frames"]) / float(row["duration"])
            start = max(0, impact - round(3 * fps0)); end = min(int(row["no_frames"]) - 1, impact + round(2 * fps0))
            raw, fps = run_tracks(repo, path, start, end, detector, {"t": TRACKER}, "p03-06a-" + vid)
            tracks = raw["t"]
            cache.write_text(json.dumps({"clip": vid, "video_sha256": sha, "tracker": TRACKER, "fps": fps,
                                         "frames": {str(f): [[t, list(b)] for t, b in v] for f, v in tracks.items()}}))
        scored, events = score_clip(tracks, gt, impact, fps, params)
        clips.append({"clip": vid, "type": row["type"], "weather": row["weather"], "impact_frame": impact, "variants": scored, "events": events})
        print(vid, {k: sum(p["kept_across_impact"] for p in v.values()) for k, v in scored.items()}, Counter(e["kind"] for e in events), flush=True)
    agg = {}
    for name in ("tracker", "contact", "contact_observed_only"):
        parts = [p for c in clips for p in c["variants"][name].values()]
        agg[name] = {"clips": len(clips), "participants": len(parts), "kept_across_impact": sum(p["kept_across_impact"] for p in parts),
                     "clips_both_kept": sum(all(p["kept_across_impact"] for p in c["variants"][name].values()) for c in clips),
                     "wrong_swaps": sum(p["wrong_swap"] for p in parts), "switches": sum(p["switches"] for p in parts),
                     "mean_coverage": round(float(np.mean([p["coverage"] for p in parts])), 3) if parts else None}
    pairs = [(c["variants"]["tracker"][k]["kept_across_impact"], c["variants"]["contact"][k]["kept_across_impact"]) for c in clips for k in c["variants"]["tracker"]]
    gained = sum(1 for b, x in pairs if x and not b); lost = sum(1 for b, x in pairs if b and not x)
    n = max(len(pairs), 1)
    agg["comparison"] = {"gained": gained, "lost": lost, "kept_gain_pp": round(100 * (gained - lost) / n, 1), "mcnemar_one_sided_p": mcnemar_one_sided(gained, lost),
                         "wrong_swap_change": agg["contact"]["wrong_swaps"] - agg["tracker"]["wrong_swaps"],
                         "events": dict(Counter(e["kind"] for c in clips for e in c["events"]))}
    return {"aggregate": agg, "clips": clips}


def ua_part(a, repo, params):
    from dataclasses import replace
    from minivision_reconstruct.domain.models import TrackRecord
    from minivision_reconstruct.perception.phase_one_baseline import FrameEvidence, PhaseOnePlan, evaluate_identities, scored_predictions, source_truth
    plan = PhaseOnePlan.model_validate_json((repo / a.ua_plan).read_bytes())
    per = []
    for path in sorted(a.ua_root.glob("*.predictions.jsonl")):
        name = path.name.split(".")[0]
        if name in plan.reserved_sequences:
            raise PermissionError(name)
        rows = [json.loads(l) for l in open(path)]
        truth, ignored = source_truth(repo / plan.ua_annotations / (name + ".xml"), name, len(rows))
        recs = {r["source_frame"]: [TrackRecord(**t) for t in r["tracks"] if t["state"] in ("observed", "recovered") and t["bbox_x1"] is not None] for r in rows}
        frames = {f: [(t.track_id, (t.bbox_x1, t.bbox_y1, t.bbox_x2, t.bbox_y2)) for t in v] for f, v in recs.items()}
        out, events = resolve_contacts(frames, 25.0, params)
        tmpl = {f: v[0] for f, v in recs.items() if v}
        by_src = {(t.frame_number, t.track_id): t for v in recs.values() for t in v}
        new = {}
        for o in out:
            if o.state == "contact_group":
                continue
            base = by_src.get((o.frame, o.source_track_id)) or tmpl.get(o.frame)
            if base is None:
                continue
            x1, y1, x2, y2 = o.box
            new.setdefault(o.frame, []).append(replace(base, track_id=o.track_id, bbox_x1=x1, bbox_y1=y1, bbox_x2=x2, bbox_y2=y2,
                                                       state="observed", class_name=base.class_name))
        b_frames, c_frames = [], []
        for f, targets in truth.items():
            b_frames.append(FrameEvidence(targets, scored_predictions(tuple(recs.get(f, [])), targets, ignored, plan.matching_iou)))
            c_frames.append(FrameEvidence(targets, scored_predictions(tuple(new.get(f, [])), targets, ignored, plan.matching_iou)))
        bi = evaluate_identities(tuple(b_frames), plan.matching_iou); ci = evaluate_identities(tuple(c_frames), plan.matching_iou)
        per.append({"sequence": name, "idf1_before": bi.idf1, "idf1_after": ci.idf1, "switches_before": bi.identity_switches_last_matched,
                    "switches_after": ci.identity_switches_last_matched,
                    "idtp_before": bi.id_true_positives, "idfp_before": bi.id_false_positives, "idfn_before": bi.id_false_negatives,
                    "idtp_after": ci.id_true_positives, "idfp_after": ci.id_false_positives, "idfn_after": ci.id_false_negatives, "events": dict(Counter(e.kind for e in events))})
        print(name, round(bi.idf1, 4), "->", round(ci.idf1, 4), dict(Counter(e.kind for e in events)), flush=True)
    tot = {}
    for key in ("before", "after"):
        tp = sum(r[f"idtp_{key}"] for r in per); fp = sum(r[f"idfp_{key}"] for r in per); fn = sum(r[f"idfn_{key}"] for r in per)
        tot[key] = {"idf1": 2 * tp / (2 * tp + fp + fn), "switches": sum(r[f"switches_{key}"] for r in per)}
    tot["idf1_change_points"] = round(100 * (tot["after"]["idf1"] - tot["before"]["idf1"]), 2)
    print(json.dumps(tot, indent=1))
    return {"pooled": tot, "sequences": per}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True); ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--participants", type=Path); ap.add_argument("--subset", type=Path); ap.add_argument("--split")
    ap.add_argument("--cache", type=Path); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--ua-root", type=Path); ap.add_argument("--ua-plan", type=Path, default=Path("evaluation/system-improvement-001/plans/p03-02-trackers-ua.json"))
    a = ap.parse_args(); repo = a.repository; plan = json.loads(a.plan.read_text())
    if a.output.exists():
        raise FileExistsError(a.output)
    params = ContactParameters(**plan["parameters"])
    result = {"format": "minivision.p03-06a-result/1", "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(), "parameters": plan["parameters"]}
    if a.participants:
        result["crash"] = crash_part(a, repo, plan | {"detector_config": "configs/yolov8n_tracking.json"}, params)
        print(json.dumps(result["crash"]["aggregate"], indent=1))
    if a.ua_root:
        result["ua"] = ua_part(a, repo, params)
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps(result, indent=1, default=str))


if __name__ == "__main__":
    main()
