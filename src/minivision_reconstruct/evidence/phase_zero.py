"""Reproducible Phase 0 artifacts and explicitly development-only timing inputs.

Cloud execution is deliberately absent: the owner's maximum card charge is zero.
The image/video manifests below certify timing eligibility, not independent accuracy.
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import tarfile
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.benchmark import validate_development_source


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CloudPolicy(Record):
    execution_allowed: Literal[False]
    maximum_card_charge_usd: Literal[0]
    maximum_cloud_spend_usd: Literal[0]
    account_status_evidence: str
    reason: str


class PhaseZeroPlan(Record):
    format: Literal["minivision.phase-zero-plan/1"]
    training_sequence: str
    validation_sequence: str
    training_images: int
    validation_images: int
    detector_weights: str
    detector_image_size: int
    detector_batch: int
    detector_epochs: Literal[1]
    detector_device: Literal["mps"]
    detector_seed: int
    encoder_architecture: Literal["torchvision.r3d_18"]
    encoder_weights: str
    encoder_device: Literal["cpu"]
    encoder_threads: int
    encoder_windows: Literal[50]
    encoder_frames_per_window: Literal[16]
    encoder_window_seconds: float
    encoder_clips: Literal[10]
    purpose: str
    cloud: CloudPolicy


class ImageInput(Record):
    sequence: str
    frame: int
    image: Path
    image_sha256: str
    annotation_sha256: str
    split: Literal["train", "val"]
    label: Path


class VideoWindow(Record):
    clip_id: str
    original_source_group: str
    source: Path
    source_sha256: str
    start_seconds: float
    end_seconds: float
    frames: Literal[16]


class TimingInputs(Record):
    format: Literal["minivision.phase-zero-inputs/1"]
    plan_sha256: str
    source_registry_sha256: str
    selection_sha256: str
    ua_manifest_sha256: str
    images: tuple[ImageInput, ...]
    windows: tuple[VideoWindow, ...]
    limitations: tuple[str, ...]


class UaSource(Record):
    sequence: str
    split: Literal["tuning", "evaluation"]
    annotated_frames: int
    annotation_path: str
    frames_available: int
    ground_truth_boxes: int
    image_directory: str


class UaManifest(Record):
    dataset: str
    evaluation_sequences: tuple[str, ...]
    tuning_sequences: tuple[str, ...]
    sequences: tuple[UaSource, ...]


def write_json(path: Path, value: object) -> None:
    """Create a new artifact; an existing receipt can never be silently replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def git_output(repo: Path, arguments: tuple[str, ...]) -> str:
    return subprocess.run(
        ("git", *arguments), cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def freeze_code(repo: Path, output: Path) -> Path:
    """Archive source/configuration allowlists, including dirty files; exclude credentials, media and dataset labels."""
    names: tuple[str, ...] = tuple(
        sorted(
            set(
                git_output(
                    repo, ("ls-files", "-c", "-o", "--exclude-standard", "-z")
                ).split("\0")
            )
            - {""}
        )
    )
    roots: tuple[str, ...] = (
        "src/",
        "scripts/",
        "integration/",
        "configs/",
        "contracts/",
        "tests/",
        "apps/incidentdesk/src/",
        "apps/incidentdesk/scripts/",
        "apps/incidentdesk/tests/",
    )
    files: tuple[Path, ...] = tuple(
        repo / name
        for name in names
        if (
            name.startswith(roots)
            or name
            in {
                "pyproject.toml",
                "uv.lock",
                "README.md",
                "IMPLEMENTATION_PLAN.md",
                "CLAUDE.md",
                "AGENTS.md",
                "apps/incidentdesk/pyproject.toml",
                "apps/incidentdesk/uv.lock",
            }
            or name == "evaluation/system-improvement-001/plans/phase-zero-local.json"
        )
        and (repo / name).is_file()
        and not (repo / name).is_symlink()
        and ".env" not in Path(name).name
        and Path(name).suffix not in {".pt", ".pth", ".mp4", ".png", ".jpg", ".zip"}
    )
    archive: Path = output / "code.tar.gz"
    if archive.exists():
        raise FileExistsError(archive)
    output.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as stream:
        for path in files:
            stream.add(path, arcname=str(path.relative_to(repo)), recursive=False)
    manifest: dict[str, object] = {
        "created_at": datetime.now(UTC).isoformat(),
        "commit": git_output(repo, ("rev-parse", "HEAD")).strip(),
        "branch": git_output(repo, ("branch", "--show-current")).strip(),
        "files": {str(path.relative_to(repo)): sha256_file(path) for path in files},
        "archive_sha256": sha256_file(archive),
        "scope": "Reconstruction and app code/config/tests; no .env, source media, dataset labels or cloud credentials.",
    }
    write_json(output / "manifest.json", manifest)
    return output / "manifest.json"


def prepare_image_inputs(
    repo: Path, dataset: Path, plan: PhaseZeroPlan
) -> tuple[ImageInput, ...]:
    """Convert official tuning-only vehicle boxes to one-class timing labels; keep the cameras separate."""
    manifest_path: Path = repo / "data/ua_detrac/tracking_subset/subset_manifest.json"
    manifest: UaManifest = UaManifest.model_validate_json(manifest_path.read_bytes())
    if plan.training_sequence == plan.validation_sequence:
        raise ValueError("Timing training and validation sequences must differ.")
    requested: tuple[tuple[str, Literal["train", "val"], int], ...] = (
        (plan.training_sequence, "train", plan.training_images),
        (plan.validation_sequence, "val", plan.validation_images),
    )
    rows: list[ImageInput] = []
    for name, split, count in requested:
        if (
            name not in manifest.tuning_sequences
            or name in manifest.evaluation_sequences
        ):
            raise ValueError(f"Sequence {name} is not an allowed tuning source.")
        entry: UaSource = next(
            row
            for row in manifest.sequences
            if row.sequence == name and row.split == "tuning"
        )
        annotation: Path = repo / entry.annotation_path
        annotation_hash: str = sha256_file(annotation)
        root: ET.Element = ET.parse(annotation).getroot()
        if root.attrib["name"] != name:
            raise ValueError(f"Annotation source mismatch for {name}.")
        frames: list[ET.Element] = sorted(
            root.findall("./frame"), key=lambda row: int(row.attrib["num"])
        )[:count]
        if len(frames) != count:
            raise ValueError(
                f"{name}: requested {count} annotated frames, found {len(frames)}."
            )
        image_directory: Path = dataset / "images" / split
        label_directory: Path = dataset / "labels" / split
        image_directory.mkdir(parents=True, exist_ok=False)
        label_directory.mkdir(parents=True, exist_ok=False)
        for frame in frames:
            ordinal: int = int(frame.attrib["num"])
            image: Path = repo / entry.image_directory / f"img{ordinal:05d}.jpg"
            with Image.open(image) as decoded:
                width, height = decoded.size
            labels: list[str] = []
            for target in frame.findall("./target_list/target"):
                box: ET.Element | None = target.find("box")
                if box is None:
                    raise ValueError(f"{name}/{ordinal}: target missing its box.")
                x, y, w, h = (
                    float(box.attrib[key]) for key in ("left", "top", "width", "height")
                )
                if (
                    min(x, y) < 0
                    or min(w, h) <= 0
                    or x + w > width + 1
                    or y + h > height + 1
                ):
                    raise ValueError(
                        f"{name}/{ordinal}: invalid reference box {(x, y, w, h)} in {width}x{height}."
                    )
                labels.append(
                    f"0 {(x + w / 2) / width:.9f} {(y + h / 2) / height:.9f} {w / width:.9f} {h / height:.9f}"
                )
            destination: Path = image_directory / f"{name}-{ordinal:05d}.jpg"
            destination.symlink_to(image.resolve())
            label: Path = label_directory / (destination.stem + ".txt")
            label.write_text("\n".join(labels) + "\n", encoding="utf-8")
            rows.append(
                ImageInput(
                    sequence=name,
                    frame=ordinal - 1,
                    image=image,
                    image_sha256=sha256_file(image),
                    annotation_sha256=annotation_hash,
                    split=split,
                    label=label,
                )
            )
    dataset_yaml: Path = dataset / "dataset.yaml"
    dataset_yaml.write_text(
        f"path: {json.dumps(str(dataset.resolve()))}\ntrain: images/train\nval: images/val\nnames:\n  0: vehicle\n",
        encoding="utf-8",
    )
    return tuple(rows)


def prepare_video_windows(repo: Path, plan: PhaseZeroPlan) -> tuple[VideoWindow, ...]:
    """Select fifty deterministic unlabelled windows after a metadata-only split/duplicate audit."""
    with (repo / "evaluation/real-footage/selection.csv").open(newline="") as stream:
        selected: tuple[dict[str, str], ...] = tuple(csv.DictReader(stream))
    with (repo / "data/registry.csv").open(newline="") as stream:
        registered: tuple[dict[str, str], ...] = tuple(csv.DictReader(stream))
    reserved_ids: set[str] = {
        row["local_video_id"] for row in selected if row["split"] == "real_test"
    }
    reserved_groups: set[str] = {
        row["source_video_id"]
        for row in registered
        if row["local_video_id"] in reserved_ids
    }
    reserved_hashes: set[str] = {
        row["sha256"]
        for row in registered
        if row["development_allowed"].lower() != "true"
    }
    windows: list[VideoWindow] = []
    sources: set[str] = set()
    groups: set[str] = set()
    eligible: tuple[dict[str, str], ...] = tuple(
        row
        for row in selected
        if row["split"] == "real_dev"
        and row["official_split"] == "train"
        and float(row["duration"]) >= plan.encoder_window_seconds
    )[: plan.encoder_clips]
    if len(eligible) != plan.encoder_clips:
        raise ValueError(
            "Not enough eligible development training sources for the fixed timing selection."
        )
    for clip in eligible:
        matches: tuple[dict[str, str], ...] = tuple(
            row
            for row in registered
            if row["local_video_id"] == clip["local_video_id"]
            and row["split"] == "real_dev"
        )
        if len(matches) != 1:
            raise ValueError(
                f"Expected one registered development source for {clip['local_video_id']}."
            )
        entry: dict[str, str] = matches[0]
        source_hash: str = entry["sha256"]
        group: str = entry["source_video_id"]
        validate_development_source(
            repo / "data/registry.csv", source_hash, "development"
        )
        if (
            source_hash in reserved_hashes
            or group in reserved_groups
            or source_hash in sources
            or group in groups
        ):
            raise ValueError(
                f"Duplicate or sealed overlap for {clip['local_video_id']}."
            )
        source: Path = repo / entry["local_relative_path"]
        if sha256_file(source) != source_hash:
            raise ValueError(f"Original source hash mismatch: {source}.")
        sources.add(source_hash)
        groups.add(group)
        for index in range(5):
            start: float = (
                index * (float(clip["duration"]) - plan.encoder_window_seconds) / 4
            )
            windows.append(
                VideoWindow(
                    clip_id=clip["local_video_id"],
                    original_source_group=group,
                    source=source,
                    source_sha256=source_hash,
                    start_seconds=start,
                    end_seconds=start + plan.encoder_window_seconds,
                    frames=16,
                )
            )
    return tuple(windows)


def prepare_timing_inputs(repo: Path, plan_path: Path, output: Path) -> Path:
    """Freeze minimal Phase-1 prerequisite evidence for timing only, without authorising accuracy training or uploads."""
    plan: PhaseZeroPlan = PhaseZeroPlan.model_validate_json(plan_path.read_bytes())
    windows: tuple[VideoWindow, ...] = prepare_video_windows(repo, plan)
    images: tuple[ImageInput, ...] = prepare_image_inputs(
        repo, output / "dataset", plan
    )
    receipt: TimingInputs = TimingInputs(
        format="minivision.phase-zero-inputs/1",
        plan_sha256=sha256_file(plan_path),
        source_registry_sha256=sha256_file(repo / "data/registry.csv"),
        selection_sha256=sha256_file(repo / "evaluation/real-footage/selection.csv"),
        ua_manifest_sha256=sha256_file(
            repo / "data/ua_detrac/tracking_subset/subset_manifest.json"
        ),
        images=images,
        windows=windows,
        limitations=(
            "Timing inputs only; these previously observed development sources are not fresh validation or a final test.",
            "Only metadata/hashes of reserved sources are used for exclusion; their footage and annotations were not opened.",
            "UA-DETRAC ignore-region policy and class collapse make this a timing dataset, not a publishable detector-training benchmark.",
            "Unknown camera identities beyond registered source groups have not been independently resolved.",
            "No human reference labels are created by this preparation.",
        ),
    )
    destination: Path = output / "timing-inputs.json"
    write_json(destination, receipt.model_dump(mode="json"))
    shutil.copyfile(plan_path, output / "plan.json")
    return destination
