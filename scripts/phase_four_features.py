"""P04-02 pilot: frozen R3D-18 window features for the splits declared in plans/p04-pilot-001.json."""
from __future__ import annotations

import argparse, csv, hashlib, json, time
from pathlib import Path

import cv2
import numpy as np
import torch
from torchvision.models.video import r3d_18

MEAN = torch.tensor([0.43216, 0.394666, 0.37645]).view(1, 3, 1, 1, 1)
STD = torch.tensor([0.22803, 0.22145, 0.216989]).view(1, 3, 1, 1, 1)
H, W, FRAMES, LENGTH, RESERVED = 128, 228, 16, 2.0, {"MVI_39851", "MVI_40181", "MVI_40213", "MVI_41073", "MVI_63552", "MVI_63561"}


def video_frames(path: Path):
    cap = cv2.VideoCapture(str(path)); fps = cap.get(cv2.CAP_PROP_FPS); frames, times = [], []
    while True:
        ok, img = cap.read()
        if not ok:
            break
        times.append(len(times) / fps)  # constant-rate container timestamps (basis recorded)
        frames.append(cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), (W, H), interpolation=cv2.INTER_AREA))
    cap.release()
    return np.stack(frames), np.asarray(times), f"frame_index/{fps:.4f}fps"


def image_frames(folder: Path):
    paths = sorted(folder.glob("*.jpg"))
    frames = [cv2.resize(cv2.cvtColor(cv2.imread(str(p)), cv2.COLOR_BGR2RGB), (W, H), interpolation=cv2.INTER_AREA) for p in paths]
    return np.stack(frames), np.arange(len(paths)) / 25.0, "frame_index/25fps (UA-DETRAC)"


def windows(times: np.ndarray, stride: float):
    duration = times[-1] + (times[1] - times[0])
    starts = np.arange(0.0, max(duration - LENGTH, 0.0) + 1e-9, stride)
    for s in starts:
        stamps = s + np.arange(FRAMES) * LENGTH / FRAMES
        yield float(s), [int(np.abs(times - t).argmin()) for t in stamps]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository", type=Path, required=True)
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args(); repo = a.repository
    if a.output.exists():
        raise FileExistsError(a.output)
    torch.manual_seed(9)
    model = r3d_18(weights=None)
    weights = repo / "models/r3d_18-b3b3357e.pth"
    assert hashlib.sha256(weights.read_bytes()).hexdigest().startswith("b3b3357e")
    model.load_state_dict(torch.load(weights, map_location="cpu", weights_only=True))
    enc = torch.nn.Sequential(*list(model.children())[:-1], torch.nn.Flatten(1)).eval().to("mps")

    acq = json.loads((repo / "../outputs/accuracy-improvement/phase-1-002/P01-01/acquisition-manifest.json").read_text())["eligible_metadata_candidates"]
    meta = {Path(r["path"]).stem: r for r in csv.DictReader(open(repo / "data/accident/real/manifests/metadata-real.csv"))}
    registry = {r["local_video_id"]: r for r in csv.DictReader(open(repo / "data/registry.csv"))}
    stage = repo / "data/accident/real/acquisition-2026-11-23"
    groups = {r["sequence"]: r for r in json.loads((repo / "../outputs/accuracy-improvement/phase-1-003/P01-01/ua-camera-groups.json").read_text())["sequences"]}
    ua_root = repo / "data/ua_detrac/official/images/DETRAC-Images"

    def ua(blocks, annotated_ok):
        out = []
        for s, r in sorted(groups.items()):
            if s in RESERVED or r["role"] != "train_eligible_pending_terms" or s[4:7] not in blocks:
                continue
            if r["has_official_annotation"] and not annotated_ok:
                continue
            out.append(("ua", s, ua_root / s, None))
        return out

    jobs = {
        "train": [("accident", c["source_id"], stage / f"{c['source_id']}.mp4", float(meta[c["source_id"]]["accident_time"])) for c in acq if c["role"] == "train_candidate"]
                 + [(k, s, p, t) for k, s, p, t in ua({"200", "409"}, True)],
        "select": [("accident", c["source_id"], stage / f"{c['source_id']}.mp4", float(meta[c["source_id"]]["accident_time"])) for c in acq if c["role"] == "model_selection_candidate"]
                  + ua({"408"}, False),
        "dev": [],
        "eval_traffic": ua({"390", "392", "393", "394", "395"}, False),
    }
    for r in csv.DictReader(open(repo / "evaluation/real-footage/selection.csv")):
        if r["split"] == "real_dev":
            if registry[r["local_video_id"]]["development_allowed"] != "true":
                raise PermissionError(r["local_video_id"])
            jobs["dev"].append(("accident", r["local_video_id"], repo / "data/accident/real" / r["rgb_path"], float(r["accident_time"])))
    a.output.mkdir(parents=True)
    for split, items in jobs.items():
        feats, rows, started = [], [], time.perf_counter()
        for kind, sid, path, impact in items:
            if kind == "accident" and (meta[sid]["split_geo_aware"] != "train" and split != "dev"):
                raise PermissionError(sid)
            frames, times, basis = video_frames(path) if kind == "accident" else image_frames(path)
            stride = 2.0 if (split == "train" and kind == "ua") else 0.5
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if kind == "accident" else None
            batch, specs = [], []
            for s, idx in windows(times, stride):
                batch.append(frames[idx]); specs.append((s, idx))
            for i in range(0, len(batch), 16):
                x = torch.from_numpy(np.stack(batch[i:i + 16])).float().div(255).permute(0, 4, 1, 2, 3)  # N,C,T,H,W
                x = ((x - MEAN) / STD).to("mps")
                with torch.inference_mode():
                    y = enc(x).float().cpu().numpy()
                if not np.isfinite(y).all():
                    raise ValueError(f"non-finite features: {sid}")
                feats.append(y)
            for s, idx in specs:
                rows.append({"split": split, "kind": kind, "source": sid, "start": s, "end": s + LENGTH,
                             "frames": idx, "impact_time": impact, "time_basis": basis, "source_sha256": digest})
            print(json.dumps({"split": split, "source": sid, "windows": len(specs)}), flush=True)
        np.save(a.output / f"{split}.features.npy", np.concatenate(feats))
        with open(a.output / f"{split}.windows.jsonl", "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)
        print(json.dumps({"split_done": split, "windows": len(rows), "seconds": round(time.perf_counter() - started, 1)}), flush=True)
    (a.output / "receipt.json").write_text(json.dumps({"plan_sha256": hashlib.sha256(a.plan.read_bytes()).hexdigest(),
        "encoder_sha256": hashlib.sha256(weights.read_bytes()).hexdigest(), "device": "mps", "input": [H, W, FRAMES]}, indent=1))


if __name__ == "__main__":
    main()
