"""Phase 1 source audit, scoped references and immutable validation manifests.

Reserved media and its per-frame annotations are never opened. Missing assets,
unknown camera grouping and absent truth produce explicit gates, not fabricated labels.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Self

import cv2
import numpy as np
from pydantic import ConfigDict, Field, model_validator

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.evidence.phase_zero import Record, UaManifest, write_json
from minivision_reconstruct.incident.accident_benchmark import (
    _source as original_recording,
)
from minivision_reconstruct.incident.accuracy_benchmark import ClipEventReview
from minivision_reconstruct.incident.impact_labels import ImpactLabel
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.video.reader import read_frame_at


class PhaseOnePlan(Record):
    format: Literal["minivision.phase-one-plan/1"]
    seed: int
    registry: Path
    real_metadata: Path
    real_selection: Path
    synthetic_metadata: Path
    synthetic_selection: Path
    ua_manifest: Path
    ua_images: Path
    ua_annotations: Path
    validation_sequences: tuple[str, ...]
    reserved_sequences: tuple[str, ...]
    development_sequences: tuple[str, ...] = ()
    verified_ua_camera_groups: dict[str, str]
    ua_training_terms_verified: bool
    fingerprint_fractions: tuple[float, ...]
    fingerprint_hamming_limit: int
    baseline_weights: Path
    baseline_image_size: int
    baseline_device: Literal["cpu"]
    baseline_threads: int
    baseline_confidence: float
    scoring_confidence: float
    matching_iou: float
    geometry_candidates: int
    negative_target_hours: float
    cloud_execution_allowed: Literal[False]
    limitations: tuple[str, ...]

    @model_validator(mode="after")
    def valid_policy(self) -> Self:
        if not self.validation_sequences or set(self.validation_sequences) & set(
            self.reserved_sequences
        ):
            raise ValueError(
                "Validation sequences must be nonempty and disjoint from reserved sequences."
            )
        if len(set(self.validation_sequences)) != len(self.validation_sequences):
            raise ValueError("Validation sequences must be unique.")
        if not self.fingerprint_fractions or any(
            not 0 < value < 1 for value in self.fingerprint_fractions
        ):
            raise ValueError("Fingerprint fractions must be inside (0,1).")
        if (
            not 0 < self.matching_iou <= 1
            or not 0 <= self.baseline_confidence <= self.scoring_confidence <= 1
        ):
            raise ValueError("Invalid baseline matching/confidence thresholds.")
        return self


class RegistryEntry(Record):
    model_config = ConfigDict(frozen=True, extra="ignore")
    local_video_id: str
    source_video_id: str
    split: str
    development_allowed: bool
    local_relative_path: str
    sha256: str
    annotation_path: str
    licence: str


class SourceRecord(Record):
    dataset: str
    source_id: str
    recording_group: str
    camera_group_verified: bool
    role: Literal[
        "development",
        "train_candidate",
        "model_selection_candidate",
        "calibration_candidate",
        "reserved",
        "excluded",
    ]
    declared_path: str
    available: bool
    sha256: str | None
    reasons: tuple[str, ...]


class ReleasedImpactReference(Record):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    format: Literal["minivision.released-impact-reference/1"]
    clip_id: str
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source: str
    frames: int = Field(gt=0)
    duration_seconds: float = Field(gt=0)
    impact_frame: int = Field(ge=0)
    impact_seconds: float = Field(ge=0)
    source_indexing_status: Literal[
        "in_range", "released_frame_equals_frame_count_requires_review"
    ]
    impact_box_normalized: tuple[float, float, float, float]
    collision_type: str
    rollover: bool
    annotator: Literal["ACCIDENT released dataset annotations"]
    label_scope: Literal["one_released_impact_not_complete_clip_review"]
    participant_identity_truth: Literal[False]
    complete_clip_reviewed: Literal[False]

    @model_validator(mode="after")
    def in_source_bounds(self) -> Self:
        x1, y1, x2, y2 = self.impact_box_normalized
        if not 0 <= x1 < x2 <= 1 or not 0 <= y1 < y2 <= 1:
            raise ValueError(
                "Released impact region must be an ordered normalized box."
            )
        if (
            self.impact_frame > self.frames
            or self.impact_seconds > self.duration_seconds
        ):
            raise ValueError(
                "Released impact reference is outside its source duration/frames."
            )
        if (self.impact_frame == self.frames) != (
            self.source_indexing_status
            == "released_frame_equals_frame_count_requires_review"
        ):
            raise ValueError(
                "Source indexing status contradicts released frame bounds."
            )
        return self


class Fingerprint(Record):
    clip_id: str
    source_sha256: str
    fraction: float
    source_frame: int
    source_time: float
    phash: str


class SyntheticObject(Record):
    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)
    id: int
    bbox: tuple[tuple[float, float], tuple[float, float]] = Field(alias="2d_bbox")
    location: dict[str, float]
    extent: dict[str, float]
    rotation: dict[str, float]


class SyntheticFrame(Record):
    iteration: int
    objects: tuple[SyntheticObject, ...]


class SyntheticCollision(Record):
    iteration: int
    collision_bbox: tuple[tuple[float, float], tuple[float, float]]
    ids: tuple[int, ...] = Field(min_length=1)


class SyntheticAnnotation(Record):
    sensor: dict[str, dict[str, float]]
    base: tuple[SyntheticFrame, ...] = Field(min_length=1)
    collision: tuple[SyntheticCollision, ...] = Field(min_length=1)


def csv_rows(path: Path) -> tuple[dict[str, str], ...]:
    with path.open(newline="", encoding="utf-8") as stream:
        return tuple(dict(row) for row in csv.DictReader(stream))


def write_jsonl(path: Path, rows: tuple[Record, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(row.model_dump_json() + "\n")


def candidate_role(
    group: str, seed: int
) -> Literal["train_candidate", "model_selection_candidate", "calibration_candidate"]:
    bucket: int = (
        int(hashlib.sha256(f"{seed}:{group}".encode()).hexdigest()[:8], 16) % 100
    )
    return (
        "train_candidate"
        if bucket < 70
        else "model_selection_candidate"
        if bucket < 85
        else "calibration_candidate"
    )


def read_permitted(path: Path, entry: RegistryEntry, registry: Path) -> str:
    """Refuse sealed registration before opening any original source bytes."""
    if not entry.development_allowed:
        raise ValueError(
            f"Reserved source content access refused: {entry.local_video_id}"
        )
    validate_development_source(registry, entry.sha256, "development")
    digest: str = sha256_file(path)
    if digest != entry.sha256:
        raise ValueError(f"Registered original-source hash mismatch: {path}")
    return digest


def real_source_audit(
    repo: Path, plan: PhaseOnePlan, registered: tuple[RegistryEntry, ...]
) -> tuple[tuple[SourceRecord, ...], tuple[ReleasedImpactReference, ...]]:
    metadata: tuple[dict[str, str], ...] = csv_rows(repo / plan.real_metadata)
    selection: tuple[dict[str, str], ...] = csv_rows(repo / plan.real_selection)
    selected: dict[str, str] = {
        row["local_video_id"]: row["split"] for row in selection
    }
    groups: dict[str, set[str]] = defaultdict(set)
    for row in metadata:
        groups[original_recording(row["path"])].add(row["split_geo_aware"])
    development_groups: set[str] = {
        original_recording(row["local_video_id"])
        for row in selection
        if row["split"] == "real_dev"
    }
    inspected_groups: set[str] = {
        original_recording(row.local_video_id)
        for row in registered
        if row.split == "qualitative_stress_test"
    }
    by_id: dict[str, RegistryEntry] = {
        row.local_video_id: row
        for row in registered
        if row.split in {"real_dev", "real_test"}
    }
    sealed_hashes: set[str] = {
        row.sha256 for row in registered if not row.development_allowed and row.sha256
    }
    records: list[SourceRecord] = []
    references: list[ReleasedImpactReference] = []
    for row in metadata:
        clip_id: str = Path(row["path"]).stem
        group: str = original_recording(row["path"])
        path: Path = repo / "data/accident/real" / row["path"]
        digest: str | None = None
        reasons: tuple[str, ...]
        role: Literal[
            "development",
            "train_candidate",
            "model_selection_candidate",
            "calibration_candidate",
            "reserved",
            "excluded",
        ]
        if row["split_geo_aware"] == "test" or selected.get(clip_id) == "real_test":
            role = "reserved"
            reasons = ("official_test_source_metadata_only",)
        elif len(groups[group]) != 1:
            role = "excluded"
            reasons = ("original_recording_crosses_official_splits",)
        elif selected.get(clip_id) == "real_dev":
            role = "development"
            entry: RegistryEntry = by_id[clip_id]
            digest = read_permitted(
                repo / entry.local_relative_path, entry, repo / plan.registry
            )
            if digest in sealed_hashes:
                raise ValueError(
                    f"Development source duplicates a sealed hash: {clip_id}"
                )
            path = repo / entry.local_relative_path
            reasons = ("previously_observed_development_not_fresh_test",)
            references.append(
                ReleasedImpactReference(
                    format="minivision.released-impact-reference/1",
                    clip_id=clip_id,
                    source_video_sha256=digest,
                    source=str(path.relative_to(repo)),
                    frames=int(row["no_frames"]),
                    duration_seconds=float(row["duration"]),
                    impact_frame=int(row["accident_frame"]),
                    impact_seconds=float(row["accident_time"]),
                    source_indexing_status="in_range"
                    if int(row["accident_frame"]) < int(row["no_frames"])
                    else "released_frame_equals_frame_count_requires_review",
                    impact_box_normalized=(
                        float(row["x1"]),
                        float(row["y1"]),
                        float(row["x2"]),
                        float(row["y2"]),
                    ),
                    collision_type=row["type"],
                    rollover=row["rollover"] == "1",
                    annotator="ACCIDENT released dataset annotations",
                    label_scope="one_released_impact_not_complete_clip_review",
                    participant_identity_truth=False,
                    complete_clip_reviewed=False,
                )
            )
        elif group in development_groups or group in inspected_groups:
            role = "excluded"
            reasons = (
                "shares_original_recording_with_observed_or_reserved_development",
            )
        elif row["split_geo_aware"] == "train":
            role = candidate_role(group, plan.seed)
            reasons = (
                "metadata_eligible_requires_content_duplicate_and_rights_check",
                "camera_identity_not_independently_verified",
            )
            if not path.is_file():
                reasons = (*reasons, "media_missing")
            else:
                # Unregistered candidate content is quarantined until explicitly registered/audited.
                reasons = (*reasons, "unregistered_media_requires_explicit_audit")
        else:
            raise ValueError(
                f"Unsupported official split for {clip_id}: {row['split_geo_aware']}"
            )
        records.append(
            SourceRecord(
                dataset="ACCIDENT_real",
                source_id=clip_id,
                recording_group=group,
                camera_group_verified=False,
                role=role,
                declared_path=str(path.relative_to(repo)),
                available=path.is_file(),
                sha256=digest,
                reasons=reasons,
            )
        )
    if (
        len(references) != 40
        or sum(row.role == "reserved" and row.source_id in selected for row in records)
        != 60
    ):
        raise ValueError("Existing 40/60 development/test commitment changed.")
    sets: dict[str, set[str]] = defaultdict(set)
    for source in records:
        if source.role not in {"excluded", "reserved"}:
            sets[source.recording_group].add(source.role)
    if any(len(roles) != 1 for roles in sets.values()):
        raise ValueError(
            "A real recording group straddles development/train/selection/calibration."
        )
    return tuple(records), tuple(sorted(references, key=lambda ref: ref.clip_id))


def synthetic_source_audit(
    repo: Path, plan: PhaseOnePlan, registered: tuple[RegistryEntry, ...]
) -> tuple[tuple[SourceRecord, ...], dict[str, object]]:
    selected: tuple[dict[str, str], ...] = csv_rows(repo / plan.synthetic_selection)
    by_id: dict[str, RegistryEntry] = {
        row.local_video_id: row
        for row in registered
        if row.split in {"week8_dev", "week8_heldout"}
    }
    reserved: set[str] = {
        row["map"] + "/" + row["camera_position"]
        for row in selected
        if row["split"] == "week8_heldout"
    }
    development: set[str] = {
        row["map"] + "/" + row["camera_position"]
        for row in selected
        if row["split"] == "week8_dev"
    }
    if reserved & development:
        raise ValueError("Synthetic development and held-out camera groups overlap.")
    records: list[SourceRecord] = []
    capabilities: list[dict[str, object]] = []
    for row in csv_rows(repo / plan.synthetic_metadata):
        clip_id: str = Path(row["rgb_path"]).stem
        group: str = row["map"] + "/" + row["camera_position"]
        entry: RegistryEntry | None = by_id.get(clip_id)
        path: Path = repo / "data/accident/synthetic" / row["rgb_path"]
        role: Literal[
            "development",
            "train_candidate",
            "model_selection_candidate",
            "calibration_candidate",
            "reserved",
            "excluded",
        ]
        digest: str | None = None
        reasons: tuple[str, ...]
        if group in reserved:
            role = "reserved"
            reasons = ("reserved_camera_group_metadata_only",)
        elif group in development:
            role = (
                "development"
                if entry is not None and entry.split == "week8_dev"
                else "excluded"
            )
            reasons = ("development_camera_reserved_for_validation",)
            if entry is not None and entry.split == "week8_dev":
                if not entry.development_allowed:
                    raise ValueError(
                        "Synthetic development registry contradicts split."
                    )
                path = repo / entry.local_relative_path
                if path.is_file():
                    digest = read_permitted(path, entry, repo / plan.registry)
                annotation: Path = repo / entry.annotation_path
                data: SyntheticAnnotation = SyntheticAnnotation.model_validate_json(
                    annotation.read_bytes()
                )
                iterations: tuple[int, ...] = tuple(
                    frame.iteration for frame in data.base
                )
                if iterations != tuple(sorted(set(iterations))):
                    raise ValueError(
                        f"Synthetic iterations are not unique and ordered: {annotation}"
                    )
                if not {"location", "rotation"} <= data.sensor.keys():
                    raise ValueError(
                        f"Synthetic sensor pose is incomplete: {annotation}"
                    )
                capabilities.append(
                    {
                        "clip_id": clip_id,
                        "annotation": entry.annotation_path,
                        "annotation_sha256": sha256_file(annotation),
                        "video_available": path.is_file(),
                        "annotation_frames": len(data.base),
                        "collision_records": len(data.collision),
                        "first_annotation_iteration": iterations[0],
                        "last_annotation_iteration": iterations[-1],
                        "declared_video_frames": int(row["no_frames"]),
                        "declared_annotations_start_offset": int(
                            row["annotations_start_offset"]
                        ),
                        "camera_pose": True,
                        "camera_intrinsics_measured": False,
                        "per_frame_actor_boxes": True,
                        "collision_ids": True,
                        "annotation_time_alignment_verified": False,
                        "participant_scoring_ready": False,
                        "moving_actor_world_poses_verified": False,
                        "world_geometry_scoring_ready": False,
                        "note": "Object location/extent/rotation describe local box geometry; no verified moving-actor world transform is provided. Camera FOV is an assumption in existing calibration code.",
                    }
                )
        else:
            role = candidate_role(group, plan.seed)
            reasons = (
                "new_camera_group_metadata_candidate",
                "media_or_annotations_not_audited",
            )
        records.append(
            SourceRecord(
                dataset="ACCIDENT_synthetic",
                source_id=clip_id,
                recording_group=group,
                camera_group_verified=True,
                role=role,
                declared_path=str(path.relative_to(repo)),
                available=path.is_file(),
                sha256=digest,
                reasons=reasons,
            )
        )
    return tuple(records), {
        "development_annotations": capabilities,
        "heldout_camera_groups": len(reserved),
        "development_camera_groups": len(development),
        "scope": "No reserved annotation or video was opened; geometry capabilities inspected only on registered development annotation files.",
    }


def validate_ua_split(repo: Path, plan: PhaseOnePlan) -> None:
    """Check existing split commitments before reading any source image or annotation."""
    declared: UaManifest = UaManifest.model_validate_json(
        (repo / plan.ua_manifest).read_bytes()
    )
    if (
        tuple(declared.tuning_sequences) != plan.validation_sequences
        or tuple(declared.evaluation_sequences) != plan.reserved_sequences
    ):
        raise ValueError(
            "UA-DETRAC split commitments differ from the frozen Phase 1 plan."
        )
    reserved_blocks = {name[4:7] for name in plan.reserved_sequences}
    for name in plan.development_sequences:
        if name in plan.reserved_sequences or name in plan.validation_sequences or name[4:7] in reserved_blocks:
            raise ValueError(f"Development sequence {name} is reserved, validation-only or shares a reserved camera block.")


def ua_source_audit(repo: Path, plan: PhaseOnePlan) -> dict[str, object]:
    validate_ua_split(repo, plan)
    entries: list[dict[str, object]] = []
    for folder in sorted((repo / plan.ua_images).iterdir()):
        if not folder.is_dir():
            continue
        name: str = folder.name
        annotation: Path = repo / plan.ua_annotations / (name + ".xml")
        if name in plan.reserved_sequences:
            role = "reserved"
            reasons = ["reserved_sequence_metadata_only"]
        elif name in plan.validation_sequences:
            role = "validation"
            reasons = ["observed_tuning_camera_not_fresh_test"]
        else:
            role = "quarantined"
            reasons = []
            if name not in plan.verified_ua_camera_groups:
                reasons.append("camera_group_unverified_no_sealed_fingerprints_read")
            protected: tuple[str, ...] = (
                *plan.reserved_sequences,
                *plan.validation_sequences,
            )
            if any(
                sequence not in plan.verified_ua_camera_groups for sequence in protected
            ):
                reasons.append("protected_camera_group_coverage_incomplete")
            elif (
                name in plan.verified_ua_camera_groups
                and plan.verified_ua_camera_groups[name]
                in {plan.verified_ua_camera_groups[sequence] for sequence in protected}
            ):
                reasons.append("camera_group_overlaps_protected_source")
            if not plan.ua_training_terms_verified:
                reasons.append("original_training_terms_unverified")
            if not annotation.is_file():
                reasons.append("official_annotation_missing")
            if not reasons:
                role = "training_candidate"
        entries.append(
            {
                "sequence": name,
                "role": role,
                "image_directory": str(folder.relative_to(repo)),
                "image_count_metadata_only": sum(1 for _ in folder.glob("*.jpg")),
                "annotation_present_metadata_only": annotation.is_file(),
                "reasons": reasons,
            }
        )
    derivatives: list[dict[str, object]] = []
    derivative: Path = repo / "data/ua_detrac/roboflow_subset"
    for split in ("train", "valid", "test"):
        names: Counter[str] = Counter()
        for path in (derivative / split / "labels").glob("*.txt"):
            match = re.match(r"(MVI_\d+)", path.name)
            if match is not None:
                names[match.group(1)] += 1
        derivatives.append(
            {
                "declared_split": split,
                "files_by_original_sequence": dict(sorted(names.items())),
                "reserved_source_filenames": sum(
                    count
                    for name, count in names.items()
                    if name in plan.reserved_sequences
                ),
                "status": "quarantined_entire_derivative",
                "note": "Filenames only; reserved derivative labels/images are not read. Historical exposure cannot be inferred merely from presence.",
            }
        )
    return {
        "sources": entries,
        "derivative_audit": derivatives,
        "training_ready_sequences": [
            row["sequence"] for row in entries if row["role"] == "training_candidate"
        ],
        "validation_sequences": list(plan.validation_sequences),
        "reserved_sequences": list(plan.reserved_sequences),
        "licence": "Registry requires original terms verification; derivative licence does not settle original rights.",
    }


def perceptual_fingerprints(
    repo: Path, plan: PhaseOnePlan, references: tuple[ReleasedImpactReference, ...]
) -> dict[str, object]:
    fingerprints: list[Fingerprint] = []
    for reference in references:
        path: Path = repo / reference.source
        validate_development_source(
            repo / plan.registry, reference.source_video_sha256, "development"
        )
        for fraction in plan.fingerprint_fractions:
            ordinal: int = round((reference.frames - 1) * fraction)
            frame = read_frame_at(path, None, ordinal)
            gray = cv2.cvtColor(frame.image, cv2.COLOR_BGR2GRAY)
            small = np.asarray(cv2.resize(gray, (32, 32)), dtype=np.float32)
            coefficients = cv2.dct(small)[:8, :8].reshape(-1)
            median: float = float(np.median(coefficients[1:]))
            value: int = sum(
                int(coefficient > median) << index
                for index, coefficient in enumerate(coefficients)
            )
            fingerprints.append(
                Fingerprint(
                    clip_id=reference.clip_id,
                    source_sha256=reference.source_video_sha256,
                    fraction=fraction,
                    source_frame=ordinal,
                    source_time=frame.timestamp_seconds,
                    phash=f"{value:016x}",
                )
            )
    possible: list[dict[str, object]] = []
    for index, left in enumerate(fingerprints):
        for right in fingerprints[index + 1 :]:
            if left.clip_id == right.clip_id:
                continue
            distance: int = (int(left.phash, 16) ^ int(right.phash, 16)).bit_count()
            if distance <= plan.fingerprint_hamming_limit:
                possible.append(
                    {
                        "left": left.clip_id,
                        "right": right.clip_id,
                        "left_frame": left.source_frame,
                        "right_frame": right.source_frame,
                        "hamming_distance": distance,
                        "status": "ambiguous_visual_similarity_requires_review",
                    }
                )
    return {
        "method": "32x32 grayscale DCT, 8x8 low-frequency sign hash excluding DC from median; no source pixels retained",
        "records": [row.model_dump(mode="json") for row in fingerprints],
        "possible_cross_recording_matches": possible,
        "limitations": [
            "Three fixed samples per permitted development source are a screening diagnostic, not an exhaustive duplicate/camera audit.",
            "No sealed pixels or newly computed sealed fingerprints are used.",
            "Missing training media cannot pass a perceptual duplicate audit yet.",
        ],
    }


def reference_inventory(
    repo: Path,
    references: tuple[ReleasedImpactReference, ...],
    synthetic: dict[str, object],
) -> dict[str, object]:
    labels: list[dict[str, object]] = []
    for directory in (
        repo / "evaluation/real-footage/impact-labels/real_dev",
        repo / "evaluation/real-footage/impact-labels/ai-review-001",
        repo.parent / "outputs/accuracy-improvement/review/participant-labels",
    ):
        for path in sorted(directory.glob("*.json")):
            label: ImpactLabel = ImpactLabel.model_validate_json(path.read_bytes())
            if label.split != "real_dev":
                raise ValueError(f"Reserved labels cannot be inventoried here: {path}")
            labels.append(
                {
                    "clip_id": label.clip_id,
                    "file": str(path),
                    "sha256": sha256_file(path),
                    "status": label.status,
                    "annotator": label.annotator,
                    "source_bound": label.source_video_sha256 is not None,
                    "roles": len(label.road_users),
                    "keyframes": len(label.keyframes),
                    "verification_basis": "named_annotator_status_attestation"
                    if label.status == "verified"
                    else "unverified_draft",
                    "notes": label.notes,
                }
            )
    reviews: list[dict[str, object]] = []
    review_root: Path = (
        repo.parent / "outputs/accuracy-improvement/review/event-reviews"
    )
    for path in sorted(review_root.rglob("*.json")):
        review: ClipEventReview = ClipEventReview.model_validate_json(path.read_bytes())
        reviews.append(
            {
                "file": str(path),
                "sha256": sha256_file(path),
                "source_sha256": review.source_video_sha256,
                "origin": review.origin,
                "reviewer": review.reviewer,
                "events": len(review.events),
                "complete_clip_reviewed": review.complete_clip_reviewed,
            }
        )
    return {
        "released_impact_references": len(references),
        "released_label_scope": "single published impact time/region/type; not all-event/no-contact or per-actor identity truth",
        "participant_documents": labels,
        "verified_real_participant_documents": sum(
            row["status"] == "verified" and row["source_bound"] is True
            for row in labels
        ),
        "full_clip_review_documents": reviews,
        "human_full_clip_reviews": sum(row["origin"] == "human" for row in reviews),
        "human_no_contact_reviews": sum(
            row["origin"] == "human" and row["events"] == 0 for row in reviews
        ),
        "synthetic_annotation_capabilities": synthetic,
        "fault_reference_cases": 0,
        "claims_not_supported": [
            "An AI prefill remains a draft until a named human verifies it; retained AI provenance in notes does not invalidate subsequent human verification.",
            "Real collision participant accuracy from impact-box overlap",
            "Real false alarms/hour without complete negative interval references",
            "Metric moving-actor reconstruction from local object box offsets",
            "Legal-fault accuracy without expert adjudicated references",
        ],
    }


def run_phase_one_audit(repo: Path, plan_path: Path, output: Path) -> Path:
    if output.exists():
        raise FileExistsError(output)
    plan: PhaseOnePlan = PhaseOnePlan.model_validate_json(plan_path.read_bytes())
    registered: tuple[RegistryEntry, ...] = tuple(
        RegistryEntry.model_validate(row) for row in csv_rows(repo / plan.registry)
    )
    real, references = real_source_audit(repo, plan, registered)
    synthetic, capabilities = synthetic_source_audit(repo, plan, registered)
    ua = ua_source_audit(repo, plan)
    output.mkdir(parents=True, exist_ok=False)
    write_jsonl(output / "P01-01/real-sources.jsonl", real)
    write_jsonl(output / "P01-01/synthetic-sources.jsonl", synthetic)
    for role in (
        "development",
        "train_candidate",
        "model_selection_candidate",
        "calibration_candidate",
        "reserved",
        "excluded",
    ):
        write_jsonl(
            output / "P01-01/splits" / (role + ".jsonl"),
            tuple(row for row in (*real, *synthetic) if row.role == role),
        )
    write_json(output / "P01-01/ua-sources.json", ua)
    fingerprints = perceptual_fingerprints(repo, plan, references)
    write_json(output / "P01-01/perceptual-screening.json", fingerprints)
    inventory = reference_inventory(repo, references, capabilities)
    write_json(output / "P01-02/reference-coverage.json", inventory)
    write_jsonl(output / "P01-03/released-impact-references.jsonl", references)
    queue = [
        {
            "clip_id": row.clip_id,
            "source_sha256": row.source_video_sha256,
            "status": "reference_missing_or_unverified",
            "required": [
                "complete source review if claiming all-event/no-contact truth",
                "actor boxes/identities if claiming participant accuracy",
            ],
            "released_labels_are_not_human_review": True,
            "source_indexing_status": row.source_indexing_status,
        }
        for row in references
    ]
    write_json(output / "P01-03/review-queue.json", queue)
    candidates: list[ReleasedImpactReference] = []
    for collision_type in sorted({row.collision_type for row in references}):
        candidates.append(
            next(row for row in references if row.collision_type == collision_type)
        )
    write_json(
        output / "P01-05/geometry-candidates.json",
        {
            "sources": [
                row.model_dump(mode="json")
                for row in candidates[: plan.geometry_candidates]
            ],
            "independent_real_control_points": 0,
            "geometry_accuracy_ready": False,
            "scope": "Fixed candidate review scenes only; no measured geometry truth invented.",
        },
    )
    write_json(
        output / "P01-05/negative-selection-protocol.json",
        {
            "status": "awaiting_eligible_long_form_sources_and_complete_event_annotations",
            "actual_verified_real_negative_hours": 0,
            "target_validation_hours": plan.negative_target_hours,
            "exact_reserved_test_source_ids": [],
            "split_rule": {
                "group": "original recording/camera where established",
                "seed": plan.seed,
                "method": "sha256(seed:dataset-edition:camera-group) modulo 100",
                "train_buckets": [0, 49],
                "model_selection_buckets": [50, 69],
                "calibration_buckets": [70, 79],
                "sealed_test_buckets": [80, 99],
            },
            "candidate_source": {
                "dataset": "AI City Challenge 2021 Track 4",
                "publisher_url": "https://www.aicitychallenge.org/2021-track4-download/",
                "access": "Publisher links to a Google Drive ZIP; current web view requires sign-in. No acquisition or access agreement performed.",
                "annotation_requirement": "Verify collision/anomaly interval completeness; absence of an annotated anomaly is not automatically collision-free truth.",
            },
            "limitations": [
                "This freezes a prospective partition rule, not a populated unseen-negative test corpus.",
                "Synthetic controls and unlabelled UA-DETRAC traffic do not count as real negative hours.",
            ],
        },
    )
    write_json(
        output / "P01-01/acquisition-manifest.json",
        {
            "eligible_metadata_candidates": [
                row.model_dump(mode="json")
                for row in real
                if row.role
                in {
                    "train_candidate",
                    "model_selection_candidate",
                    "calibration_candidate",
                }
            ],
            "ready_for_training": False,
            "requirements": [
                "Acquire exact eligible originals through authorised dataset access",
                "Hash and compare against all reserved/pre-existing hashes",
                "Complete perceptual/camera audit before fitting",
                "Verify original rights and full annotation coverage for each training task",
            ],
            "disk_free_bytes_at_start_not_recorded": True,
            "download_performed": False,
        },
    )
    real_counts: dict[str, int] = dict(Counter(row.role for row in real))
    synthetic_counts: dict[str, int] = dict(Counter(row.role for row in synthetic))
    write_json(
        output / "audit-summary.json",
        {
            "format": "minivision.phase-one-audit/1",
            "created_at": datetime.now(UTC).isoformat(),
            "plan_sha256": sha256_file(plan_path),
            "input_hashes": {
                str(path): sha256_file(repo / path)
                for path in (
                    plan.registry,
                    plan.real_metadata,
                    plan.real_selection,
                    plan.synthetic_metadata,
                    plan.synthetic_selection,
                    plan.ua_manifest,
                )
            },
            "real_counts": real_counts,
            "real_candidate_media_available": sum(
                row.available
                and row.role
                in {
                    "train_candidate",
                    "model_selection_candidate",
                    "calibration_candidate",
                }
                for row in real
            ),
            "synthetic_counts": synthetic_counts,
            "synthetic_development_videos": sum(
                row.available and row.role == "development" for row in synthetic
            ),
            "ua_training_ready_sequences": ua["training_ready_sequences"],
            "reference_truth": {
                "real_impact_labels": len(references),
                "verified_real_participant_documents": inventory[
                    "verified_real_participant_documents"
                ],
                "verified_real_negative_hours": 0,
                "independent_real_geometry_references": 0,
                "expert_fault_reference_cases": 0,
            },
            "cloud_execution_allowed": False,
            "sealed_content_opened": False,
        },
    )
    write_json(output / "plan.json", plan.model_dump(mode="json"))
    return output
