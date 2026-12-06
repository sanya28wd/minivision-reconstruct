"""Benchmark a frozen pretrained R3D-18 reference encoder on fifty audited source-time windows.

This uses the already installed torchvision stack. It measures R3D-18 feasibility,
not VideoMAE throughput or accident accuracy; neither encoder is selected for production.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from numpy.typing import NDArray
from torchvision.models.video import R3D_18_Weights, r3d_18

from minivision_reconstruct.domain.models import Frame
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.evidence.phase_zero import (
    PhaseZeroPlan,
    Record,
    TimingInputs,
    VideoWindow,
    write_json,
)
from minivision_reconstruct.video.reader import iter_frames


class WindowTiming(Record):
    clip_id: str
    source_sha256: str
    start_seconds: float
    end_seconds: float
    source_frames: tuple[int, ...]
    source_times: tuple[float, ...]
    preprocess_seconds: float
    inference_seconds: float


def sample_times(window: VideoWindow) -> tuple[float, ...]:
    return tuple(
        window.start_seconds
        + index * (window.end_seconds - window.start_seconds) / window.frames
        for index in range(window.frames)
    )


def sample_source(source: Path, windows: tuple[VideoWindow, ...]) -> dict[float, Frame]:
    """Choose nearest actual source frames with monotonic decoded timestamps and no frame-rate fallback."""
    targets: tuple[float, ...] = tuple(
        sorted({stamp for window in windows for stamp in sample_times(window)})
    )
    chosen: dict[float, Frame] = {}
    cursor: int = 0
    previous: Frame | None = None
    for frame in iter_frames(source, None):
        while cursor < len(targets) and targets[cursor] <= frame.timestamp_seconds:
            target: float = targets[cursor]
            selected: Frame = (
                frame
                if previous is None
                or abs(frame.timestamp_seconds - target)
                < abs(previous.timestamp_seconds - target)
                else previous
            )
            chosen[target] = selected
            cursor += 1
        previous = frame
    if cursor != len(targets):
        raise ValueError(
            f"{source}: only {cursor}/{len(targets)} requested source times were decoded."
        )
    return chosen


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output: Path = args.output.resolve()
    if output.exists():
        raise FileExistsError(output)
    plan: PhaseZeroPlan = PhaseZeroPlan.model_validate_json(
        (args.audit / "plan.json").read_bytes()
    )
    inputs: TimingInputs = TimingInputs.model_validate_json(
        (args.audit / "timing-inputs.json").read_bytes()
    )
    if sha256_file(args.audit / "plan.json") != inputs.plan_sha256:
        raise ValueError("Timing plan hash mismatch.")
    torch.set_num_threads(plan.encoder_threads)
    cv2.setNumThreads(1)
    weights: Path = args.repository.resolve() / plan.encoder_weights
    weights_hash: str = sha256_file(weights)
    if not weights_hash.startswith("b3b3357e"):
        raise ValueError(
            "R3D-18 checkpoint does not match the official checksum prefix."
        )
    model = r3d_18(weights=None)
    state: dict[str, torch.Tensor] = torch.load(
        weights, map_location="cpu", weights_only=True
    )
    model.load_state_dict(state, strict=True)
    encoder: torch.nn.Sequential = torch.nn.Sequential(
        *tuple(model.children())[:-1], torch.nn.Flatten(1)
    )
    encoder.eval().to(plan.encoder_device)
    for parameter in encoder.parameters():
        parameter.requires_grad_(False)
    transform = R3D_18_Weights.KINETICS400_V1.transforms()
    output.mkdir(parents=True, exist_ok=False)
    features: list[NDArray[np.float32]] = []
    records: list[WindowTiming] = []
    decode_seconds: float = 0.0
    warmup_done: bool = False
    started_all: float = time.perf_counter()
    for source in dict.fromkeys(row.source for row in inputs.windows):
        group: tuple[VideoWindow, ...] = tuple(
            row for row in inputs.windows if row.source == source
        )
        if sha256_file(source) != group[0].source_sha256:
            raise ValueError(f"Original source changed: {source}")
        decode_started: float = time.perf_counter()
        sampled: dict[float, Frame] = sample_source(source, group)
        source_decode_seconds: float = time.perf_counter() - decode_started
        decode_seconds += source_decode_seconds
        for window in group:
            stamps: tuple[float, ...] = sample_times(window)
            selected: tuple[Frame, ...] = tuple(sampled[stamp] for stamp in stamps)
            prep_started: float = time.perf_counter()
            frames: torch.Tensor = torch.from_numpy(
                np.stack(
                    [cv2.cvtColor(frame.image, cv2.COLOR_BGR2RGB) for frame in selected]
                )
            ).permute(0, 3, 1, 2)
            tensor: torch.Tensor = (
                transform(frames).unsqueeze(0).to(plan.encoder_device)
            )
            preprocess_seconds: float = time.perf_counter() - prep_started
            with torch.inference_mode():
                if not warmup_done:
                    for _index in range(3):
                        encoder(tensor)
                    warmup_done = True
                started: float = time.perf_counter()
                feature: torch.Tensor = encoder(tensor)
                inference_seconds: float = time.perf_counter() - started
            values: NDArray[np.float32] = feature.cpu().numpy()
            if values.shape != (1, 512) or not np.isfinite(values).all():
                raise ValueError(
                    f"Unexpected or nonfinite video features: {values.shape}"
                )
            features.append(values[0])
            records.append(
                WindowTiming(
                    clip_id=window.clip_id,
                    source_sha256=window.source_sha256,
                    start_seconds=window.start_seconds,
                    end_seconds=window.end_seconds,
                    source_frames=tuple(frame.number for frame in selected),
                    source_times=tuple(frame.timestamp_seconds for frame in selected),
                    preprocess_seconds=preprocess_seconds,
                    inference_seconds=inference_seconds,
                )
            )
        if sha256_file(source) != group[0].source_sha256:
            raise ValueError(f"Original source changed during extraction: {source}")
        print(
            json.dumps(
                {
                    "clip_id": group[0].clip_id,
                    "windows": len(group),
                    "decode_seconds": source_decode_seconds,
                }
            ),
            flush=True,
        )
    if len(features) != plan.encoder_windows:
        raise ValueError(f"Expected fifty windows; processed {len(features)}.")
    matrix: NDArray[np.float32] = np.stack(features)
    np.savez_compressed(output / "features.npz", features=matrix)
    write_json(
        output / "windows.json", [row.model_dump(mode="json") for row in records]
    )
    inference: NDArray[np.float64] = np.asarray(
        [row.inference_seconds for row in records], dtype=np.float64
    )
    preprocessing: float = sum(row.preprocess_seconds for row in records)
    receipt: dict[str, object] = {
        "run": "P00-04",
        "status": "completed",
        "architecture": "torchvision.r3d_18",
        "pretraining": "Kinetics-400",
        "device": plan.encoder_device,
        "threads": plan.encoder_threads,
        "weights_sha256": weights_hash,
        "audit_sha256": sha256_file(args.audit / "timing-inputs.json"),
        "source_clips": len({row.source for row in inputs.windows}),
        "windows": len(features),
        "frames_per_window": 16,
        "feature_shape": list(matrix.shape),
        "decode_seconds": decode_seconds,
        "preprocess_seconds": preprocessing,
        "encoder_seconds": float(inference.sum()),
        "mean_encoder_seconds_per_window": float(inference.mean()),
        "p95_encoder_seconds_per_window": float(np.quantile(inference, 0.95)),
        "wall_seconds_with_warmup_and_hash_checks": time.perf_counter() - started_all,
        "features_sha256": sha256_file(output / "features.npz"),
        "source_windows_sha256": sha256_file(output / "windows.json"),
        "limitations": [
            "Frozen reference encoder timing only; no accident classifier or legal-fault model was trained.",
            "These are R3D-18 timings and cannot be represented as VideoMAE timings.",
            "CPU was explicitly chosen before execution, not used as a fallback.",
            "Frame timestamps remain source times; model temporal resampling is not a citation rewrite.",
        ],
    }
    write_json(output / "result.json", receipt)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
