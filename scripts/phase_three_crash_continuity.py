"""P03-05a: do the trackers keep the crash vehicles' identities through the impact? (plans/p03-05a-crash-continuity.json)

One YOLOv8n pass per frame feeds every tracker arm, so detections are identical across arms.
Synthetic week8_dev clips: true participant boxes per frame (simulator IDs) -> coverage, switches, identity kept across impact.
Real real_dev clips: released impact box only -> impact-region proxy (distinct track IDs covering the region, persistence).
Held-out synthetic clips and real_test are refused.
"""
from __future__ import annotations

import argparse, csv, hashlib, json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from minivision_reconstruct.perception.bytetrack import ByteTrackConnector
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy; u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def covers_region(a, box):
    ix = max(0.0, min(a[2], box[2]) - max(a[0], box[0])); iy = max(0.0, min(a[3], box[3]) - max(a[1], box[1]))
    area = (box[2] - box[0]) * (box[3] - box[1])
    return area > 0 and ix * iy >= 0.10 * area


def run_tracks(repo, path, start, end, detector, arms, case):
    """Frames start..end inclusive -> {arm: {frame: [(track_id, box)]}} with observed/recovered states only."""
    trackers = {n: ByteTrackConnector(load_tracker_configuration(repo / c)) for n, c in arms.items()}
    out = {n: {} for n in arms}
    cap = cv2.VideoCapture(str(path)); fps = cap.get(cv2.CAP_PROP_FPS); cap.set(cv2.CAP_PROP_POS_FRAMES, start)
    for f in range(start, end + 1):
        ok, img = cap.read()
        if not ok:
            break
        dets, _ = detector.detect(img, case, f)
        for n, t in trackers.items():
            recs = t.update(dets, case, "p03-05a-" + n, f, f / fps, img)
            out[n][f] = [(r.track_id, (r.bbox_x1, r.bbox_y1, r.bbox_x2, r.bbox_y2)) for r in recs
                         if r.state in ("observed", "recovered") and r.bbox_x1 is not None]
    cap.release()
    return out, fps


def participant_metrics(track_frames, gt, impact, fps):
    """gt: {frame: box}. Greedy best-IoU (>= 0.5) track per frame."""
    matched = {}
    for f, box in gt.items():
        cands = [(iou(b, box), tid) for tid, b in track_frames.get(f, [])]
        best = max(cands, default=(0.0, None))
        if best[0] >= 0.5:
            matched[f] = best[1]
    seq = [matched[f] for f in sorted(matched)]
    switches = sum(1 for x, y in zip(seq, seq[1:]) if x != y)
    one = round(fps)
    before = Counter(matched[f] for f in matched if impact - one <= f < impact)
    after = Counter(matched[f] for f in matched if impact < f <= impact + one)
    kept = bool(before and after and before.most_common(1)[0][0] == after.most_common(1)[0][0])
    return {"gt_frames": len(gt), "coverage": round(len(matched) / max(len(gt), 1), 3), "switches": switches,
            "kept_across_impact": kept, "matched_before": bool(before), "matched_after": bool(after)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True); ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--participants", type=Path, required=True); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--subset", type=Path, default=Path("data/accident/synthetic/manifests/week8-subset.csv"), help="selection CSV (repo-relative)")
    ap.add_argument("--split", default="week8_dev", help="the only split this run may open (P03-05d: p03_confirm)")
    ap.add_argument("--skip-real", action="store_true", help="synthetic part only (P03-05d)")
    a = ap.parse_args(); repo = a.repository; plan = json.loads(a.plan.read_text())
    if a.output.exists():
        raise FileExistsError(a.output)
    registry = {r["local_video_id"]: r for r in csv.DictReader(open(repo / "data/registry.csv"))}
    detector = YoloDetector(load_detector_configuration(repo / plan["detector_config"]))
    arms = plan["arms"]; result = {"synthetic": [], "real": []}
    # synthetic participants
    sub = {r["local_video_id"]: r for r in csv.DictReader(open(repo / a.subset))}
    for clip in json.loads(a.participants.read_text())["clips"]:
        vid = clip["clip"]; row = sub[vid]
        if row["split"] != a.split or registry.get(vid, {}).get("split") != a.split or registry.get(vid, {}).get("development_allowed") != "true":
            raise PermissionError(vid)
        ann = json.loads((repo / "data/accident/synthetic/synthetic_videos/annotations" / f"{vid}.json").read_text())
        first = ann["base"][0]["iteration"]; ids = [int(i) for i in clip["participant_ids"]]
        gt = {p: {} for p in ids}
        for b in ann["base"]:
            for o in b["objects"]:
                if int(o["id"]) in gt:
                    (x1, y1), (x2, y2) = o["2d_bbox"]; gt[int(o["id"])][b["iteration"] - first] = (x1, y1, x2, y2)
        path = repo / "data/accident/synthetic" / row["rgb_path"]
        impact = int(clip["impact_frame"]); fps0 = float(row["no_frames"]) / float(row["duration"])
        start = max(0, impact - round(3 * fps0)); end = min(int(row["no_frames"]) - 1, impact + round(2 * fps0))
        tracks, fps = run_tracks(repo, path, start, end, detector, arms, "p03-05a-" + vid)
        lo, hi = impact - round(2 * fps), impact + round(2 * fps)
        entry = {"clip": vid, "type": row["type"], "weather": row["weather"], "impact_frame": impact, "fps": fps,
                 "video_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "arms": {}}
        for n in arms:
            per = {str(p): participant_metrics(tracks[n], {f: b for f, b in gt[p].items() if lo <= f <= hi}, impact, fps) for p in ids}
            entry["arms"][n] = {"participants": per, "both_kept": all(v["kept_across_impact"] for v in per.values())}
        result["synthetic"].append(entry); print(vid, {n: entry["arms"][n]["both_kept"] for n in arms}, flush=True)
    # real impact-region proxy
    for c in ([] if a.skip_real else csv.DictReader(open(repo / "evaluation/real-footage/selection.csv"))):
        if c["split"] != "real_dev":
            continue
        vid = c["local_video_id"]
        if registry.get(vid, {}).get("development_allowed") != "true":
            raise PermissionError(vid)
        path = repo / "data/accident/real" / c["rgb_path"]
        cap = cv2.VideoCapture(str(path)); n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)); fps0 = cap.get(cv2.CAP_PROP_FPS)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)); cap.release()
        impact = int(c["accident_frame"])
        if impact > n_frames - 1:
            result["real"].append({"clip": vid, "excluded": "impact frame beyond last frame"}); continue
        box = (float(c["x1"]) * w, float(c["y1"]) * h, float(c["x2"]) * w, float(c["y2"]) * h)
        start = max(0, impact - round(3 * fps0)); end = min(n_frames - 1, impact + round(1 * fps0))
        tracks, fps = run_tracks(repo, path, start, end, detector, arms, "p03-05a-" + vid)
        one, half = round(fps), round(fps / 2)
        entry = {"clip": vid, "type": c["type"], "impact_frame": impact, "arms": {}}
        for n in arms:
            region = {f: {tid for tid, b in tracks[n].get(f, []) if covers_region(b, box)} for f in range(impact - one, impact + one + 1)}
            ids = set().union(*region.values()) if region else set()
            pre = set().union(*(region.get(f, set()) for f in range(impact - one, impact - half + 1)))
            post_alive = set().union(*(set(t for t, _ in tracks[n].get(f, [])) for f in range(impact + half, impact + one + 1)))
            entry["arms"][n] = {"distinct_region_ids": len(ids), "frames_with_region_track": sum(bool(v) for v in region.values()),
                                "window_frames": len(region), "pre_ids": len(pre), "pre_ids_alive_after": len(pre & post_alive)}
        result["real"].append(entry); print(vid, {n: entry["arms"][n]["distinct_region_ids"] for n in arms}, flush=True)
    # aggregates
    agg = {}
    for n in arms:
        parts = [p for e in result["synthetic"] for p in e["arms"][n]["participants"].values()]
        reals = [e["arms"][n] for e in result["real"] if "arms" in e]
        agg[n] = {"synthetic": {"clips": len(result["synthetic"]), "participants": len(parts),
                                "mean_coverage": round(float(np.mean([p["coverage"] for p in parts])), 3),
                                "switches": sum(p["switches"] for p in parts),
                                "participants_kept_across_impact": sum(p["kept_across_impact"] for p in parts),
                                "clips_both_kept": sum(e["arms"][n]["both_kept"] for e in result["synthetic"])},
                  "real_proxy": None if not reals else {"clips": len(reals), "mean_distinct_region_ids": round(float(np.mean([r["distinct_region_ids"] for r in reals])), 2),
                                 "pre_ids": sum(r["pre_ids"] for r in reals), "pre_ids_alive_after": sum(r["pre_ids_alive_after"] for r in reals),
                                 "region_frame_coverage": round(sum(r["frames_with_region_track"] for r in reals) / max(sum(r["window_frames"] for r in reals), 1), 3)}}
    a.output.mkdir(parents=True)
    (a.output / "results.json").write_text(json.dumps({"format": "minivision.p03-05a-result/1",
        "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(), "aggregate": agg, **result}, indent=1))
    print(json.dumps(agg, indent=1))


if __name__ == "__main__":
    main()
