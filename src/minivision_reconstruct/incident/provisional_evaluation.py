"""Source-bound AI pseudo-label evaluation, separate from human-verified impact scoring."""

import csv
import json
from collections import Counter
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import (
    Box,
    ImpactLabel,
    label_path,
    provisional_track_continuity,
)
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.fragments import record_box
from minivision_reconstruct.perception.real_evaluation import WindowRun
from minivision_reconstruct.perception.review_workflow import load_track_records
from minivision_reconstruct.reconstruction.models import Artifact, require_child
from minivision_reconstruct.reconstruction.storage import verify_hash


class ReviewMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    uncertain_frames: dict[str, tuple[int, ...]]
    not_visible: dict[str, dict[int, str]]


class AIReview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    review_id: str
    reviewer: str
    human_verified: Literal[False]
    clips: dict[str, ReviewMetadata]


class LabelReceipt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    clip_id: str
    source_video_sha256: str
    candidate_sha256: str


class AIReviewReceipt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    review_id: str
    reviewer: str
    human_verified: Literal[False]
    selection_sha256: str
    review_sha256: str
    clips: tuple[LabelReceipt, ...]


class ComparisonManifest(Artifact):
    schema_version: Literal["1.0"]
    complete: Literal[True]
    clip_count: int
    artifacts: dict[str, str]


class CachedComparison(Artifact):
    format: Literal["minivision.development-comparison/1"]
    complete: Literal[True]
    processed_clips: int
    runs: tuple[WindowRun, ...]


class ProvisionalPlan(Artifact):
    comparison: Path
    registry: Path
    selection: Path
    labels: Path
    review: Path
    receipt: Path
    output: Path


class RoleScore(Artifact):
    role: str
    matched_track: dict[int, int | None]
    visible: int
    covered: int
    certain_visible: int
    certain_covered: int
    impact_eligible: bool
    certain_impact_eligible: bool
    same_id_through_impact: bool
    uncertain_frames: tuple[int, ...]


class ClipScore(Artifact):
    clip_id: str
    variant: str
    source_video_sha256: str
    tracks_sha256: str
    annotation_sha256: str
    annotation: ImpactLabel
    roles: tuple[RoleScore, ...]


class VariantScore(Artifact):
    variant: str
    clips: int
    visible: int
    covered: int
    coverage: float | None
    certain_visible: int
    certain_covered: int
    certain_coverage: float | None
    impact_eligible: int
    same_id_through_impact: int
    continuity: float | None
    certain_impact_eligible: int
    certain_same_id_through_impact: int
    certain_continuity: float | None


def _load_labels(plan: ProvisionalPlan) -> tuple[AIReview, dict[str, ImpactLabel]]:
    receipt = AIReviewReceipt.model_validate_json(plan.receipt.read_bytes())
    verify_hash(plan.review, receipt.review_sha256)
    verify_hash(plan.selection, receipt.selection_sha256)
    review = AIReview.model_validate_json(plan.review.read_bytes())
    if review.review_id != receipt.review_id or review.reviewer != receipt.reviewer:
        raise ValueError("AI review identity does not match its saved receipt.")
    with plan.selection.open(newline="", encoding="utf-8") as stream:
        development = {row["local_video_id"]: row for row in csv.DictReader(stream) if row["split"] == "real_dev"}
    if len({item.clip_id for item in receipt.clips}) != len(receipt.clips) or set(review.clips) != {
        item.clip_id for item in receipt.clips
    }:
        raise ValueError("AI review and receipt must contain the same unique clips.")
    labels: dict[str, ImpactLabel] = {}
    for item in receipt.clips:
        if item.clip_id not in development:
            raise ValueError(f"AI reference is outside the development selection: {item.clip_id}")
        validate_development_source(plan.registry, item.source_video_sha256, "development")
        path = require_child(label_path(plan.labels.resolve(), item.clip_id), plan.labels.resolve())
        verify_hash(path, item.candidate_sha256)
        label = ImpactLabel.model_validate_json(path.read_bytes())
        selected = development[item.clip_id]
        if (
            label.clip_id != item.clip_id
            or label.source_video_sha256 != item.source_video_sha256
            or label.split != "real_dev"
            or label.status != "draft"
            or label.annotator != review.reviewer
            or label.impact_frame != int(selected["accident_frame"])
            or label.collision_type != selected["type"]
        ):
            raise ValueError(f"AI label provenance does not match its development source: {path}")
        metadata = review.clips[item.clip_id]
        if set(metadata.uncertain_frames) != {user.role for user in label.road_users}:
            raise ValueError(f"AI uncertainty is incomplete for {item.clip_id}")
        for user in label.road_users:
            if not set(metadata.uncertain_frames[user.role]).issubset(label.keyframes):
                raise ValueError(f"AI uncertainty cites an unknown keyframe: {item.clip_id}/{user.role}")
            if any(
                frame not in metadata.not_visible.get(user.role, {}) for frame, box in user.boxes.items() if box is None
            ):
                raise ValueError(
                    f"Null AI boxes require explicit visibility or uncertainty reasons: {item.clip_id}/{user.role}"
                )
        labels[item.clip_id] = label
    return review, labels


def _role_scores(
    label: ImpactLabel, metadata: ReviewMetadata, tracks: dict[int, dict[int, Box]]
) -> tuple[RoleScore, ...]:
    continuity = provisional_track_continuity(label, tracks, 0.3)
    scores: list[RoleScore] = []
    for user in label.road_users:
        result = continuity[user.role]
        matched = cast(dict[int, int | None], result["matched_track"])
        uncertain = metadata.uncertain_frames[user.role]
        certain = {frame: track for frame, track in matched.items() if frame not in uncertain}
        before = sorted(frame for frame in matched if frame < label.impact_frame)
        after = sorted(frame for frame in matched if frame >= label.impact_frame)
        eligible = bool(before and after)
        # Unknown/null decisions between endpoints must also exclude the certain-only score.
        certain_eligible = eligible and not any(before[-1] <= frame <= after[0] for frame in uncertain)
        scores.append(
            RoleScore(
                role=user.role,
                matched_track=matched,
                visible=len(matched),
                covered=sum(track is not None for track in matched.values()),
                certain_visible=len(certain),
                certain_covered=sum(track is not None for track in certain.values()),
                impact_eligible=eligible,
                certain_impact_eligible=certain_eligible,
                same_id_through_impact=cast(bool, result["same_id_through_impact"]),
                uncertain_frames=uncertain,
            )
        )
    return tuple(scores)


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _aggregate(variant: str, scores: tuple[ClipScore, ...]) -> VariantScore:
    clips = tuple(score for score in scores if score.variant == variant)
    roles = tuple(role for clip in clips for role in clip.roles)
    visible, covered = sum(role.visible for role in roles), sum(role.covered for role in roles)
    certain_visible, certain_covered = (
        sum(role.certain_visible for role in roles),
        sum(role.certain_covered for role in roles),
    )
    eligible = sum(role.impact_eligible for role in roles)
    through = sum(role.impact_eligible and role.same_id_through_impact for role in roles)
    certain_eligible = sum(role.certain_impact_eligible for role in roles)
    certain_through = sum(role.certain_impact_eligible and role.same_id_through_impact for role in roles)
    return VariantScore(
        variant=variant,
        clips=len(clips),
        visible=visible,
        covered=covered,
        coverage=_ratio(covered, visible),
        certain_visible=certain_visible,
        certain_covered=certain_covered,
        certain_coverage=_ratio(certain_covered, certain_visible),
        impact_eligible=eligible,
        same_id_through_impact=through,
        continuity=_ratio(through, eligible),
        certain_impact_eligible=certain_eligible,
        certain_same_id_through_impact=certain_through,
        certain_continuity=_ratio(certain_through, certain_eligible),
    )


def score_ai_reference(plan: ProvisionalPlan) -> Path:
    """Score frozen AI labels against all cached variants; never change label status or sealed data."""
    if plan.output.exists() or plan.output.with_suffix(".md").exists():
        raise FileExistsError(f"Choose a new evaluation version; output already exists: {plan.output}")
    review, labels = _load_labels(plan)
    manifest = ComparisonManifest.model_validate_json((plan.comparison / "manifest.json").read_bytes())
    if "results.json" not in manifest.artifacts:
        raise ValueError("Comparison manifest must bind its results.json artifact.")
    for relative, digest in manifest.artifacts.items():
        verify_hash(require_child(plan.comparison / relative, plan.comparison), digest)
    comparison = CachedComparison.model_validate_json((plan.comparison / "results.json").read_bytes())
    variants = sorted({run.variant for run in comparison.runs})
    if (
        not variants
        or len({run.clip_id for run in comparison.runs}) != comparison.processed_clips
        or comparison.processed_clips != manifest.clip_count
    ):
        raise ValueError("Cached comparison must contain its declared clips and at least one tracking variant.")
    counts = Counter((run.clip_id, run.variant) for run in comparison.runs)
    if any(counts[clip_id, variant] != 1 for clip_id in labels for variant in variants):
        raise ValueError("Every AI-labelled clip must appear exactly once in every comparison variant.")
    scores: list[ClipScore] = []
    for run in comparison.runs:
        if run.clip_id not in labels:
            continue
        label = labels[run.clip_id]
        if run.source_video_sha256 != label.source_video_sha256:
            raise ValueError(f"Cached tracking source differs from AI label: {run.clip_id}/{run.variant}")
        if any(frame < run.first_frame or frame > run.last_frame for frame in label.keyframes):
            raise ValueError(f"Cached run does not cover all AI reference keyframes: {run.clip_id}/{run.variant}")
        path = require_child(plan.comparison / "clips" / run.clip_id / run.variant / "tracks.jsonl", plan.comparison)
        relative = path.relative_to(plan.comparison.resolve()).as_posix()
        if relative not in manifest.artifacts:
            raise ValueError(f"Comparison manifest does not bind tracks: {relative}")
        records = load_track_records(path, "dev-" + run.clip_id, run.variant)
        tracks: dict[int, dict[int, Box]] = {}
        for record in records:
            if record.state in {"observed", "recovered"}:
                tracks.setdefault(record.track_id, {})[record.frame_number] = record_box(record)
        scores.append(
            ClipScore(
                clip_id=run.clip_id,
                variant=run.variant,
                source_video_sha256=run.source_video_sha256,
                tracks_sha256=sha256_file(path),
                annotation_sha256=sha256_file(label_path(plan.labels, run.clip_id)),
                annotation=label,
                roles=_role_scores(label, review.clips[run.clip_id], tracks),
            )
        )
    frozen_scores = tuple(scores)
    aggregates = tuple(_aggregate(variant, frozen_scores) for variant in variants)
    decisions = sum(len(label.keyframes) * len(label.road_users) for label in labels.values())
    uncertain = sum(len(frames) for clip in review.clips.values() for frames in clip.uncertain_frames.values())
    nulls = sum(box is None for label in labels.values() for user in label.road_users for box in user.boxes.values())
    uncertain_nulls = sum(
        box is None and frame in review.clips[label.clip_id].uncertain_frames[user.role]
        for label in labels.values()
        for user in label.road_users
        for frame, box in user.boxes.items()
    )
    document = {
        "format": "minivision.provisional-ai-impact-comparison/1",
        "reference_kind": "AI-labelled provisional ground truth",
        "human_verified": False,
        "review_id": review.review_id,
        "annotator": review.reviewer,
        "comparison_manifest_sha256": sha256_file(plan.comparison / "manifest.json"),
        "selection_sha256": sha256_file(plan.selection),
        "registry_sha256": sha256_file(plan.registry),
        "ai_review_sha256": sha256_file(plan.review),
        "ai_receipt_sha256": sha256_file(plan.receipt),
        "reference_clips": len(labels),
        "comparison_clips": comparison.processed_clips,
        "unlabelled_clips": sorted({run.clip_id for run in comparison.runs} - labels.keys()),
        "reference_decisions": decisions,
        "uncertain_decisions": uncertain,
        "null_decisions": nulls,
        "uncertain_null_decisions": uncertain_nulls,
        "minimum_matching_iou": 0.3,
        "scorer_sha256": sha256_file(Path(__file__)),
        "matching_implementation_sha256": sha256_file(Path(__file__).with_name("impact_labels.py")),
        "command_arguments": plan.model_dump(mode="json"),
        "variants": [item.model_dump(mode="json") for item in aggregates],
        "scores": [score.model_dump(mode="json") for score in scores],
        "limitations": [
            "Development pseudo-label agreement, not independently verified accuracy or held-out performance.",
            "AI labels were prepared with detector proposals and visual review; correlated labelling errors may favour similar detectors.",
            "Coverage measures annotated participant boxes matched by observed/recovered tracks; it is not whole-scene detector precision or recall.",
            "Null boxes are unscored; some are unresolved under saturation rather than confirmed absence. Certain-only figures exclude flagged decisions.",
            "Continuity requires visible reference boxes on both sides of impact. Ineligible participants are excluded from its denominator.",
            "Only sparse predefined keyframes are labelled; identity continuity between them is not established.",
        ],
        "future_steps": [
            "Sanya or another independent human reviewer checks every role/keyframe, prioritising uncertain and unresolved decisions.",
            "Version the corrected labels and rerun the verified scorer on these cached tracking outputs; compare changes from this provisional reference.",
            "Freeze configuration before the single sealed-test evaluation; keep development and test claims separate.",
        ],
    }
    plan.output.parent.mkdir(parents=True, exist_ok=True)
    with plan.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
    with plan.output.with_suffix(".md").open("x", encoding="utf-8") as stream:
        stream.write(
            _report(aggregates, len(labels), comparison.processed_clips, (decisions, uncertain, nulls, uncertain_nulls))
        )
    return plan.output


def _fraction(count: int, total: int) -> str:
    return f"{count}/{total} ({100 * count / total:.1f}%)" if total else "Not assessable"


def _report(
    variants: tuple[VariantScore, ...], clips: int, comparison_clips: int, decisions: tuple[int, int, int, int]
) -> str:
    rows = [
        "# Provisional evaluation using AI-labelled ground truth",
        "",
        f"The current development reference consists of {clips} real CCTV clips labelled by Codex (AI visual review). Human validation is a future step. These measurements describe agreement with that AI reference, not independently verified accuracy.",
        "",
        "| Tracking variant | AI-reference boxes matched | Same identity across impact | Unflagged boxes matched | Same identity, unflagged contact interval |",
        "|---|---:|---:|---:|---:|",
    ]
    for item in variants:
        rows.append(
            f"| {item.variant} | {_fraction(item.covered, item.visible)} | {_fraction(item.same_id_through_impact, item.impact_eligible)} | {_fraction(item.certain_covered, item.certain_visible)} | {_fraction(item.certain_same_id_through_impact, item.certain_impact_eligible)} |"
        )
    rows.extend(
        [
            "",
            "A box is matched when an observed or recovered track overlaps it with IoU of at least 0.3. Identity continuity compares the last visible reference keyframe before impact with the first at or after impact. Road users without visible reference boxes on both sides are unassessed for continuity. Unflagged means the AI did not mark the relevant reference decision as uncertain; it is not human confirmation.",
            "",
            f"The {decisions[0]} role/frame decisions include {decisions[1]} flagged as uncertain and {decisions[2]} null boxes. Null decisions are excluded from box matching; {decisions[3]} are flagged as uncertain rather than confirmed absence. Only the {clips} predefined labelled development clips are scored; the other {comparison_clips - clips} development clips and the sealed test clips have no participant-label score here. Sparse keyframe agreement does not establish continuous tracking between keyframes, whole-scene detector recall, false-alarm rates, or legal responsibility.",
            "",
            "## Future validation",
            "",
            "1. Have Sanya or another independent human reviewer check every role and keyframe, starting with flagged or unresolved decisions.",
            "2. Save corrected labels as a new verified version and rescore the cached runs. Report how the conclusions change from the AI reference.",
            "3. Freeze the final configuration before the single sealed-test evaluation.",
            "",
            "The accompanying JSON retains exact source, configuration and annotation hashes, original AI labels, individual scores, and uncertainty. AI drafts and existing human review receipts are preserved.",
            "",
        ]
    )
    return "\n".join(rows)
