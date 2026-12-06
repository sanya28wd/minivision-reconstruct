"""P02-03b: impact-region detection proxy on real_dev crash clips (plan p02-03b-impact-region.json)."""
from __future__ import annotations

import argparse, csv, hashlib, json
from pathlib import Path

import cv2

from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector

VEHICLES = {"car", "bus", "truck", "motorcycle"}


def qualifies(det, box) -> bool:
    ix = max(0.0, min(det.x2, box[2]) - max(det.x1, box[0]))
    iy = max(0.0, min(det.y2, box[3]) - max(det.y1, box[1]))
    area = (box[2] - box[0]) * (box[3] - box[1])
    return area > 0 and ix * iy >= 0.10 * area


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    repo = a.repository
    plan = json.loads(a.plan.read_text())
    if a.output.exists():
        raise FileExistsError(a.output)
    registry = {r["local_video_id"]: r for r in csv.DictReader(open(repo / "data/registry.csv"))}
    clips = []
    for r in csv.DictReader(open(repo / "evaluation/real-footage/selection.csv")):
        if r["split"] != "real_dev":
            continue
        if registry.get(r["local_video_id"], {}).get("development_allowed") != "true":
            raise PermissionError(r["local_video_id"])
        clips.append(r)
    assert len(clips) == 40
    detectors = {}
    for name, cfg in plan["detectors"].items():
        detectors[name] = YoloDetector(load_detector_configuration(repo / cfg))
    threshold = plan["inference"]["confidence"]
    rows, excluded = [], []
    for c in clips:
        vid = c["local_video_id"]
        path = repo / "data/accident/real" / c["rgb_path"]
        cap = cv2.VideoCapture(str(path))
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)); fps = cap.get(cv2.CAP_PROP_FPS)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        start = int(c["accident_frame"]); end = min(start + round(fps), n - 1)
        if start > n - 1:
            excluded.append({"clip": vid, "reason": f"impact frame {start} beyond last frame {n - 1}"}); continue
        box = (float(c["x1"]) * w, float(c["y1"]) * h, float(c["x2"]) * w, float(c["y2"]) * h)
        frames = []
        cap.set(cv2.CAP_PROP_POS_FRAMES, start)
        for f in range(start, end + 1):
            ok, img = cap.read()
            if not ok:
                break
            frames.append((f, img))
        cap.release()
        row = {"clip": vid, "type": c["type"], "rollover": c["rollover"] == "1", "window": [start, frames[-1][0]],
               "frames": len(frames), "video_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "detectors": {}}
        for name, det in detectors.items():
            any_n = two_n = 0
            for f, img in frames:
                found, _ = det.detect(img, "p02-03b-" + vid, f)
                q = sum(1 for d in found if d.label in VEHICLES and d.confidence >= threshold and qualifies(d, box))
                any_n += q >= 1; two_n += q >= 2
            row["detectors"][name] = {"coverage_any": any_n / len(frames), "coverage_two": two_n / len(frames)}
        rows.append(row)
        print(vid, {k: round(v["coverage_any"], 2) for k, v in row["detectors"].items()}, flush=True)
    a.output.mkdir(parents=True)
    summary = {}
    for name in detectors:
        def agg(sel):
            sel = list(sel)
            if not sel:
                return None
            multi = [r for r in sel if r["type"] != "single"]
            return {"clips": len(sel),
                    "mean_coverage_any": round(sum(r["detectors"][name]["coverage_any"] for r in sel) / len(sel), 4),
                    "clips_coverage_any_ge_0_5": sum(r["detectors"][name]["coverage_any"] >= 0.5 for r in sel),
                    "mean_coverage_two_multi_vehicle": round(sum(r["detectors"][name]["coverage_two"] for r in multi) / len(multi), 4) if multi else None}
        summary[name] = {"all": agg(rows), "rollover": agg(r for r in rows if r["rollover"]),
                         "no_rollover": agg(r for r in rows if not r["rollover"]),
                         "by_type": {t: agg(r for r in rows if r["type"] == t) for t in sorted({r["type"] for r in rows})}}
    (a.output / "results.json").write_text(json.dumps({"format": "minivision.p02-impact-region/1",
        "plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(), "excluded": excluded,
        "summary": summary, "clips": rows}, indent=1))
    print(json.dumps({k: v["all"] for k, v in summary.items()}, indent=1))


if __name__ == "__main__":
    main()
