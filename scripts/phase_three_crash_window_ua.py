"""P03-06d ordinary-traffic check: baseline vs crash-window setting on UA-DETRAC subset B, first 750 frames each.

Each arm = "<name>=<weights>@<imgsz>:<floor>:<track_high>:<new_track>:<track_low>"; BoT-SORT fuse_score off otherwise as
configs/botsort_p03_noreid_nofuse.json. Same device for every arm. Scored with the P03-02 scorer (phase_one_baseline).
"""
from __future__ import annotations

import argparse, hashlib, json, sys
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from minivision_reconstruct.domain.models import RawDetection  # noqa: E402
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector  # noqa: E402
from minivision_reconstruct.perception.phase_one_baseline import (FrameEvidence, PhaseOnePlan, evaluate_boxes,  # noqa: E402
                                                                   evaluate_identities, scored_predictions, source_truth)
from minivision_reconstruct.perception.tracking_configuration import load_tracker_configuration  # noqa: E402

SUBSET_B = ["MVI_39781", "MVI_39931", "MVI_40732", "MVI_40871", "MVI_40962", "MVI_40963", "MVI_40981", "MVI_40991", "MVI_40992"]
SUPPORTED = {"person", "bicycle", "car", "motorcycle", "bus", "truck"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True); ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--arms", nargs="+", required=True); ap.add_argument("--frames", type=int, default=750)
    ap.add_argument("--device", default="mps"); ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args(); repo = a.repository
    if a.output.exists():
        raise FileExistsError(a.output)
    from ultralytics import YOLO
    ua = PhaseOnePlan.model_validate_json((repo / "evaluation/system-improvement-001/plans/p03-02-trackers-ua.json").read_bytes())
    base_cfg = load_tracker_configuration(repo / "configs/botsort_p03_noreid_nofuse.json")
    arms = {}
    for spec in a.arms:
        name, rest = spec.split("="); det, floor, high, new, low = rest.split(":"); weights, size = det.split("@")
        arms[name] = {"weights": weights, "size": int(size), "floor": float(floor),
                      "tracker": replace(base_cfg, track_high_thresh=float(high), new_track_thresh=float(new), track_low_thresh=float(low))}
    models = {w: YOLO(str(repo / "models" / f"{w}.pt")) for w in {v["weights"] for v in arms.values()}}
    pooled = {n: {"boxes": [], "ids": []} for n in arms}; per = []
    for seq in SUBSET_B:
        if seq in ua.reserved_sequences:
            raise PermissionError(seq)
        images = sorted((repo / ua.ua_images / seq).glob("*.jpg"))
        truth, ignored = source_truth(repo / ua.ua_annotations / f"{seq}.xml", seq, len(images))
        trackers = {n: ByteTrackConnector(v["tracker"]) for n, v in arms.items()}; frames = {n: [] for n in arms}
        cache = {}
        for k, path in enumerate(images[: a.frames]):
            img = cv2.imread(str(path))
            if img is None:
                img = cv2.cvtColor(np.asarray(Image.open(path).convert("RGB")), cv2.COLOR_RGB2BGR)
            for n, v in arms.items():
                key = (v["weights"], v["size"])
                if key not in cache or cache[key][0] != k:
                    r = models[v["weights"]](img, conf=0.05, imgsz=v["size"], device=a.device, verbose=False)[0]
                    names = models[v["weights"]].names
                    cache[key] = (k, [(names[int(c)], float(s), *b) for b, s, c in zip(r.boxes.xyxy.tolist(), r.boxes.conf.tolist(), r.boxes.cls.tolist()) if names[int(c)] in SUPPORTED])
                dets = tuple(RawDetection(l, s, x1, y1, x2, y2) for l, s, x1, y1, x2, y2 in cache[key][1] if s >= v["floor"])
                recs = trackers[n].update(dets, "ua", n, k, k / 25.0, img)
                if k in truth:
                    frames[n].append(FrameEvidence(truth[k], scored_predictions(recs, truth[k], ignored, ua.matching_iou)))
        row = {"sequence": seq, "frames": min(a.frames, len(images))}
        for n in arms:
            b = evaluate_boxes(tuple(frames[n]), ua.matching_iou); i = evaluate_identities(tuple(frames[n]), ua.matching_iou)
            row[n] = {"precision": b.precision, "recall": b.recall, "idf1": i.idf1, "switches": i.identity_switches_last_matched}
            pooled[n]["boxes"].append(b); pooled[n]["ids"].append(i)
        per.append(row); print(json.dumps(row), flush=True)
    agg = {}
    for n in arms:
        tp = sum(b.true_positives for b in pooled[n]["boxes"]); pr = sum(b.predicted_boxes for b in pooled[n]["boxes"]); rf = sum(b.reference_boxes for b in pooled[n]["boxes"])
        it = sum(i.id_true_positives for i in pooled[n]["ids"]); ifp = sum(i.id_false_positives for i in pooled[n]["ids"]); ifn = sum(i.id_false_negatives for i in pooled[n]["ids"])
        agg[n] = {"precision": round(tp / pr, 4) if pr else None, "recall": round(tp / rf, 4), "idf1": round(2 * it / (2 * it + ifp + ifn), 4),
                  "switches": sum(i.identity_switches_last_matched for i in pooled[n]["ids"])}
    print(json.dumps(agg, indent=1))
    a.output.mkdir(parents=True)
    (a.output / "results.json").write_text(json.dumps({"plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(), "arms": a.arms, "device": a.device,
                                                       "aggregate": agg, "sequences": per}, indent=1, default=str))


if __name__ == "__main__":
    main()
