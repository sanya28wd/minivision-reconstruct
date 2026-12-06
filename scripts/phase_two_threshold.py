"""P02-07: choose a detector confidence threshold on the model-selection sequences, then confirm on validation."""
from __future__ import annotations
import argparse, hashlib, json
from pathlib import Path
import cv2
from minivision_reconstruct.domain.models import RawDetection
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.phase_one_baseline import (FrameEvidence, detection_records, evaluate_boxes,
                                                                   scored_predictions, source_truth)
RESERVED = {"MVI_39851", "MVI_40181", "MVI_40213", "MVI_41073", "MVI_63552", "MVI_63561"}

def sweep(rows, truths, thresholds):
    out = []
    for th in thresholds:
        frames = [FrameEvidence(truths[s][0][n], scored_predictions(detection_records(tuple(d), s, n, th), truths[s][0][n], truths[s][1], 0.5))
                  for s, n, d in rows if n in truths[s][0]]
        c = evaluate_boxes(tuple(frames), 0.5)
        out.append({"threshold": th, "precision": c.precision, "recall": c.recall, "f1": c.f1,
                    "fp": c.false_positives, "fn": c.false_negatives})
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--repository", type=Path); ap.add_argument("--plan", type=Path)
    ap.add_argument("--validation-predictions", type=Path, help="P02-01 output folder containing <model>/<seq>.predictions.jsonl")
    ap.add_argument("--output", type=Path); a = ap.parse_args()
    repo, plan = a.repository, json.loads(a.plan.read_text())
    if a.output.exists(): raise FileExistsError(a.output)
    imgs, xmls = repo / "data/ua_detrac/official/images/DETRAC-Images", repo / "data/ua_detrac/official/annotations_xml"
    def truths_for(seqs):
        assert not set(seqs) & RESERVED
        return {s: source_truth(xmls / f"{s}.xml", s, len(list((imgs / s).glob("*.jpg")))) for s in seqs}
    sel_truth = truths_for(plan["selection_sequences"]); val_truth = truths_for(["MVI_39781", "MVI_40732"])
    result = {"plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(), "detectors": {}}
    for name, cfg in plan["detectors"].items():
        det = YoloDetector(load_detector_configuration(repo / cfg)); rows = []
        for s in plan["selection_sequences"]:
            for i, p in enumerate(sorted((imgs / s).glob("*.jpg"))):
                found, _ = det.detect(cv2.imread(str(p)), "p02-07-" + s, i); rows.append((s, i, found))
        sel = sweep(rows, sel_truth, plan["thresholds"])
        chosen = max(sel, key=lambda r: (r["f1"], r["threshold"]))["threshold"]
        vrows = []
        for s in val_truth:
            for line in open(a.validation_predictions / name / f"{s}.predictions.jsonl"):
                r = json.loads(line); vrows.append((s, r["source_frame"], [RawDetection(**d) for d in r["detections"]]))
        val = sweep(vrows, val_truth, [0.25, chosen])
        result["detectors"][name] = {"selection_sweep": sel, "chosen_threshold": chosen, "validation_at_0.25_and_chosen": val}
        print(name, "chosen", chosen, "| selection F1 at chosen %.4f" % max(r["f1"] for r in sel),
              "| validation F1 0.25 -> chosen: %.4f -> %.4f" % (val[0]["f1"], val[1]["f1"]), flush=True)
    a.output.mkdir(parents=True); (a.output / "results.json").write_text(json.dumps(result, indent=1))

if __name__ == "__main__":
    main()
