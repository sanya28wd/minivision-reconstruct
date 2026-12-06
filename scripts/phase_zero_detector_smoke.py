"""Time a single local MPS detector epoch on the audited Phase 0 training inputs."""

import argparse
import json
import time
from pathlib import Path

import torch
from ultralytics import YOLO

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.evidence.phase_zero import (
    PhaseZeroPlan,
    TimingInputs,
    write_json,
)


def verify_images(inputs: TimingInputs) -> None:
    for row in inputs.images:
        if sha256_file(row.image) != row.image_sha256:
            raise ValueError(f"Timing source image changed: {row.image}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    repo: Path = args.repository.resolve()
    audit: Path = args.audit.resolve()
    output: Path = args.output.resolve()
    if output.exists():
        raise FileExistsError(output)
    plan: PhaseZeroPlan = PhaseZeroPlan.model_validate_json(
        (audit / "plan.json").read_bytes()
    )
    inputs: TimingInputs = TimingInputs.model_validate_json(
        (audit / "timing-inputs.json").read_bytes()
    )
    if sha256_file(audit / "plan.json") != inputs.plan_sha256:
        raise ValueError("Timing plan hash mismatch.")
    if not torch.backends.mps.is_available():
        raise RuntimeError(
            "MPS is unavailable. Run in a permitted local GPU context; no CPU fallback is enabled."
        )
    probe: torch.Tensor = torch.ones((4, 4), device="mps")
    if float((probe @ probe).sum().cpu()) != 64.0:
        raise RuntimeError("MPS device operation failed.")
    verify_images(inputs)
    weights: Path = repo / plan.detector_weights
    original_weights_hash: str = sha256_file(weights)
    model: YOLO = YOLO(str(weights))
    output.mkdir(parents=True, exist_ok=False)
    specification: dict[str, object] = {
        "run": "P00-03",
        "purpose": "One-class timing smoke, not a model promotion or independent accuracy evaluation.",
        "plan_sha256": inputs.plan_sha256,
        "audit_sha256": sha256_file(audit / "timing-inputs.json"),
        "input_weights_sha256": original_weights_hash,
        "device": "mps",
        "epochs": 1,
        "batch": plan.detector_batch,
        "imgsz": plan.detector_image_size,
        "seed": plan.detector_seed,
        "training_images": sum(row.split == "train" for row in inputs.images),
        "validation_images": sum(row.split == "val" for row in inputs.images),
        "torch_version": torch.__version__,
        "cpu_fallback_enabled": False,
    }
    write_json(output / "specification.json", specification)
    started: float = time.perf_counter()
    model.train(
        data=str(audit / "dataset/dataset.yaml"),
        epochs=1,
        imgsz=plan.detector_image_size,
        batch=plan.detector_batch,
        device="mps",
        workers=0,
        seed=plan.detector_seed,
        deterministic=True,
        optimizer="SGD",
        lr0=0.01,
        momentum=0.937,
        weight_decay=0.0005,
        warmup_epochs=0.0,
        amp=False,
        cache=False,
        plots=False,
        val=True,
        save=True,
        project=str(output),
        name="training",
        exist_ok=False,
        pretrained=True,
        patience=1,
        close_mosaic=0,
        mosaic=0.0,
        mixup=0.0,
        copy_paste=0.0,
        fliplr=0.5,
        flipud=0.0,
        degrees=0.0,
        translate=0.1,
        scale=0.5,
        shear=0.0,
        perspective=0.0,
        verbose=False,
    )
    torch.mps.synchronize()
    elapsed: float = time.perf_counter() - started
    checkpoint: Path = output / "training/weights/last.pt"
    if not checkpoint.is_file():
        raise FileNotFoundError(
            f"Training did not produce a resumable checkpoint: {checkpoint}"
        )
    if sha256_file(weights) != original_weights_hash:
        raise ValueError(
            "The selected pretrained input weights changed during smoke training."
        )
    verify_images(inputs)
    receipt: dict[str, object] = {
        **specification,
        "status": "completed",
        "wall_seconds_including_setup_and_validation": elapsed,
        "resumable_checkpoint_sha256": sha256_file(checkpoint),
        "model_results_csv": str(output / "training/results.csv"),
        "mps_current_allocated_bytes_at_end": torch.mps.current_allocated_memory(),
        "mps_driver_allocated_bytes_at_end": torch.mps.driver_allocated_memory(),
        "peak_memory_measured": False,
        "limitations": [
            "This one epoch includes startup and validation; do not multiply total wall time by 40 without separating those costs.",
            "No accuracy result or app adoption is claimed.",
            "MPS end-of-run allocation is not peak memory.",
        ],
    }
    write_json(output / "result.json", receipt)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
