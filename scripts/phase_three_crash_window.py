"""P03-06d step 2: compare detector settings x tracker thresholds on cached crash-window detections.

Reads <cache>/<setting>/<clip>.<sha12>.json (scripts/phase_three_crash_detections.py), runs BoT-SORT (fuse_score off,
thresholds overridden) on the cached boxes, and scores participants as P03-05a, plus wrong swaps and the P03-06a
contact pass. Only clips whose registry split equals --split and are development_allowed are read.
"""
from __future__ import annotations

import argparse, csv, hashlib, itertools, json, sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from phase_three_contact_identity import mcnemar_one_sided, score_clip  # noqa: E402
from minivision_reconstruct.domain.models import RawDetection  # noqa: E402
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector  # noqa: E402
from minivision_reconstruct.perception.contact_identity import ContactParameters  # noqa: E402
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration  # noqa: E402

BASE_TRACKER = "configs/botsort_p03_noreid_nofuse.json"
GRID = {"floor": [0.10, 0.05], "track_high_thresh": [0.25, 0.15], "new_track_thresh": [0.25, 0.15, 0.10], "track_low_thresh": [0.10, 0.05]}


def tracker_grid():
    for floor, high, new, low in itertools.product(*GRID.values()):
        if low > high or low < floor:   # low-score association below the detection floor would see nothing
            continue
        yield {"floor": floor, "track_high_thresh": high, "new_track_thresh": new, "track_low_thresh": low}


def load_clips(repo, participants, subset, split):
    registry = {r["local_video_id"]: r for r in csv.DictReader(open(repo / "data/registry.csv"))}
    sub = {r["local_video_id"]: r for r in csv.DictReader(open(repo / subset))}
    clips = []
    for clip in json.loads(participants.read_text())["clips"]:
        vid = clip["clip"]
        if vid not in sub or sub[vid]["split"] != split:
            continue
        if registry.get(vid, {}).get("split") != split or registry.get(vid, {}).get("development_allowed") != "true":
            raise PermissionError(vid)
        ids = [int(i) for i in clip["participant_ids"]]
        ann = json.loads((repo / "data/accident/synthetic/synthetic_videos/annotations" / f"{vid}.json").read_text())
        first = ann["base"][0]["iteration"]; gt = {p: {} for p in ids}
        for b in ann["base"]:
            for o in b["objects"]:
                if int(o["id"]) in gt:
                    (x1, y1), (x2, y2) = o["2d_bbox"]; gt[int(o["id"])][b["iteration"] - first] = (x1, y1, x2, y2)
        clips.append({"clip": vid, "type": sub[vid]["type"], "impact": int(clip["impact_frame"]), "gt": gt})
    return clips


def track(dets: dict, cfg, floor: float, size):
    tracker = ByteTrackConnector(cfg); blank = np.zeros((size[1], size[0], 3), np.uint8); frames = {}
    for f in sorted(dets, key=int):
        raw = tuple(RawDetection(lbl, c, x1, y1, x2, y2) for x1, y1, x2, y2, c, lbl in dets[f] if c >= floor)
        recs = tracker.update(raw, "p03-06d", "grid", int(f), int(f) / 20.0, blank)
        frames[int(f)] = [(r.track_id, (r.bbox_x1, r.bbox_y1, r.bbox_x2, r.bbox_y2)) for r in recs
                          if r.state in ("observed", "recovered") and r.bbox_x1 is not None]
    return frames


def evaluate(repo, cache, setting, clips, params_grid, contact):
    base = load_tracker_configuration(repo / BASE_TRACKER); rows = []
    files = {p.name.split(".")[0]: p for p in (cache / setting).glob("*.json")}
    for tp in params_grid:
        cfg = replace(base, **{k: v for k, v in tp.items() if k != "floor"})
        per_clip = []
        for c in clips:
            d = json.loads(files[c["clip"]].read_text())
            frames = track(d["frames"], cfg, tp["floor"], d["image_size"])
            scored, events = score_clip(frames, c["gt"], c["impact"], d["fps"], contact)
            per_clip.append({"clip": c["clip"], "type": c["type"], "variants": scored, "events": Counter(e["kind"] for e in events)})
        summary = {}
        for v in ("tracker", "contact"):
            parts = [p for pc in per_clip for p in pc["variants"][v].values()]
            summary[v] = {"kept": sum(p["kept_across_impact"] for p in parts), "participants": len(parts),
                          "wrong_swaps": sum(p["wrong_swap"] for p in parts), "switches": sum(p["switches"] for p in parts),
                          "coverage": round(float(np.mean([p["coverage"] for p in parts])), 3),
                          "both_kept": sum(all(p["kept_across_impact"] for p in pc["variants"][v].values()) for pc in per_clip)}
        rows.append({"setting": setting, "tracker": tp, "summary": summary, "clips": per_clip})
        print(setting, tp, {v: (s["kept"], s["wrong_swaps"], s["coverage"]) for v, s in summary.items()}, flush=True)
    return rows


def kept_vector(row, variant):
    return [p["kept_across_impact"] for pc in row["clips"] for _, p in sorted(pc["variants"][variant].items())]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True); ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--sets", nargs="+", required=True, help="participants.json:subset.csv:split")
    ap.add_argument("--settings", nargs="+", required=True)
    ap.add_argument("--only", help="JSON tracker params to run instead of the grid (evaluation)")
    a = ap.parse_args(); repo = a.repository; plan = json.loads(a.plan.read_text())
    if a.output.exists():
        raise FileExistsError(a.output)
    contact = ContactParameters(**json.loads((repo / "evaluation/system-improvement-001/plans/p03-06a-contact-identity.json").read_text())["parameters"])
    clips = []
    for s in a.sets:
        p, sub, split = s.split(":"); clips += load_clips(repo, Path(p), Path(sub), split)
    grid = [json.loads(a.only)] if a.only else list(tracker_grid())
    rows = []
    for setting in a.settings:
        rows += evaluate(repo, a.cache, setting, clips, grid, contact)
    a.output.mkdir(parents=True)
    (a.output / "results.json").write_text(json.dumps({"format": "minivision.p03-06d-result/1", "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(),
                                                       "clips": len(clips), "rows": rows}, indent=1, default=dict))
    table = sorted(({"setting": r["setting"], **r["tracker"], **{f"{v}_{k}": r["summary"][v][k] for v in ("tracker", "contact") for k in ("kept", "wrong_swaps", "coverage")}} for r in rows),
                   key=lambda t: (-t["tracker_kept"], t["tracker_wrong_swaps"]))
    (a.output / "table.json").write_text(json.dumps(table, indent=1))
    for t in table[:15]:
        print(t)


if __name__ == "__main__":
    main()
