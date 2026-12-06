"""P04 pilot 002 arm A3: end-to-end fine-tuning of the selected encoder on labelled crops (plans/p04-pilot-002.json)."""
from __future__ import annotations

import argparse, json, random, time
from pathlib import Path

import numpy as np
import torch

from phase_four_crops import encoders, to_tensor
from phase_four_head import average_precision


def clip_index(folder: Path):
    items, arrays = [], []
    for f in sorted(folder.glob("shard*.trainclips.npy")):
        arr = np.load(f, mmap_mode="r"); meta = [json.loads(l) for l in open(f.with_suffix("").with_suffix(".trainclips.jsonl"))]
        assert len(meta) == len(arr), f
        k = len(arrays); arrays.append(arr)
        items += [(k, i, m["split"], int(m["crop_label"]), m.get("onset_band", False)) for i, m in enumerate(meta)]
    return arrays, items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True); ap.add_argument("--features", type=Path, required=True)
    ap.add_argument("--encoder", choices=["r3d", "mvit"], required=True); ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--init", type=Path, help="start from this fine-tuned checkpoint (encoder + head) instead of Kinetics weights")
    ap.add_argument("--lr-encoder", type=float, default=1e-4); ap.add_argument("--lr-head", type=float, default=1e-3)
    ap.add_argument("--stop-metric", choices=["crop_ap", "group_mean_ap"], default="crop_ap",
                    help="group_mean_ap: mean of selection AP of positives vs (onset-band negatives, AI City negatives, other negatives)")
    ap.add_argument("--min-epochs", type=int, default=1)
    ap.add_argument("--device", default="cuda"); ap.add_argument("--smoke", action="store_true", help="tiny CPU check: 2 steps, 64 selection clips, 1 epoch")
    a = ap.parse_args()
    torch.manual_seed(9); random.seed(9); np.random.seed(9)
    autocast_dev = "cuda" if a.device.startswith("cuda") else "cpu"
    dev = a.device
    arrays, items = clip_index(a.features)
    train = [q for q in items if q[2] in ("train", "aicity_train")]; select = [q for q in items if q[2] in ("select", "aicity_select")]
    pos = [q for q in train if q[3] == 1]; neg = [q for q in train if q[3] == 0]
    print(json.dumps({"train_pos": len(pos), "train_neg": len(neg), "train_neg_aicity": sum(q[2] == "aicity_train" for q in neg),
                      "select": len(select), "select_pos": sum(q[3] for q in select), "select_aicity": sum(q[2] == "aicity_select" for q in select)}), flush=True)
    enc = encoders(a.root / "windows", "cpu")[a.encoder]
    dim = 512 if a.encoder == "r3d" else 768
    head = torch.nn.Linear(dim, 1)
    if a.init:
        ck = torch.load(a.init, map_location="cpu", weights_only=False)
        assert ck["encoder"] == a.encoder; enc.load_state_dict(ck["encoder_state"]); head.load_state_dict(ck["head_state"])
    model = torch.nn.Sequential(enc, head).to(dev)
    opt = torch.optim.AdamW([{"params": enc.parameters(), "lr": a.lr_encoder}, {"params": head.parameters(), "lr": a.lr_head}], weight_decay=0.05)
    scaler = torch.amp.GradScaler()
    def batch(qs, flip=False):
        x = np.stack([arrays[k][i] for k, i, *_ in qs])
        if flip:
            x = np.stack([c[:, :, ::-1] if random.random() < 0.5 else c for c in x])
        return to_tensor(np.ascontiguousarray(x), a.encoder, dev), torch.tensor([q[3] for q in qs], dtype=torch.float32, device=dev)
    def evaluate():
        model.eval(); scores = []
        with torch.inference_mode(), torch.autocast(autocast_dev, dtype=torch.bfloat16, enabled=autocast_dev == "cuda"):
            for i in range(0, len(select), 32):
                x, _ = batch(select[i:i + 32]); scores.append(model(x).float().squeeze(1).cpu().numpy())
        model.train()
        y, p = np.array([q[3] for q in select], float), np.concatenate(scores)
        pos = y == 1
        groups = {"onset": np.array([q[4] for q in select]), "aicity": np.array([q[2] == "aicity_select" for q in select])}
        groups["other"] = (y == 0) & ~groups["onset"] & ~groups["aicity"]
        aps = {g: average_precision(y[pos | (m & (y == 0))], p[pos | (m & (y == 0))]) for g, m in groups.items()}
        aps["crop_ap"] = average_precision(y, p); aps["group_mean_ap"] = float(np.mean([aps["onset"], aps["aicity"], aps["other"]]))
        return aps
    if a.smoke:
        rng = random.Random(0); select = rng.sample([q for q in select if q[3] == 1], 16) + rng.sample([q for q in select if q[4]], 16) + \
            rng.sample([q for q in select if q[2] == "aicity_select"], 16) + rng.sample([q for q in select if q[3] == 0 and not q[4] and q[2] == "select"], 16)
    best, bad, history = -1.0, 0, []
    def save(epoch, aps, value):
        a.output.mkdir(parents=True, exist_ok=True)
        torch.save({"encoder": a.encoder, "dim": dim, "encoder_state": enc.state_dict(), "head_state": head.state_dict(),
                    "epoch": epoch, "select_crop_ap": aps["crop_ap"], "stop_value": value, "init": str(a.init) if a.init else None}, a.output / "best.pt")
    if a.init:  # epoch 0 = the starting checkpoint; it stays the result unless training improves the stop metric
        aps = evaluate(); best = aps[a.stop_metric]; save(0, aps, best)
        history.append({"epoch": 0, "select_crop_ap": aps["crop_ap"], "select_aps": aps, "stop_metric": a.stop_metric, "seconds": 0.0})
        print(json.dumps(history[-1]), flush=True)
    steps = 2 if a.smoke else (len(pos) * 4) // 16
    for epoch in range(1 if a.smoke else 10):
        started = time.time(); model.train()
        for _ in range(steps):
            qs = random.sample(pos, 4) + random.sample(neg, 12)
            x, y = batch(qs, flip=True)
            with torch.autocast(autocast_dev, dtype=torch.bfloat16, enabled=autocast_dev == "cuda"):
                loss = torch.nn.functional.binary_cross_entropy_with_logits(model(x).float().squeeze(1), y)
            opt.zero_grad(set_to_none=True); scaler.scale(loss).backward(); scaler.step(opt); scaler.update()
        aps = evaluate(); ap_sel = aps[a.stop_metric]
        history.append({"epoch": epoch + 1, "select_crop_ap": aps["crop_ap"], "select_aps": aps, "stop_metric": a.stop_metric, "seconds": round(time.time() - started, 1)})
        print(json.dumps(history[-1]), flush=True)
        if ap_sel > best:
            best, bad = ap_sel, 0
            save(epoch + 1, aps, ap_sel)
        else:
            bad += 1
            if bad >= 3 and epoch + 1 >= a.min_epochs:
                break
    (a.output / "history.json").write_text(json.dumps({"history": history, "best_stop_value": best, "stop_metric": a.stop_metric}, indent=1))


if __name__ == "__main__":
    main()
