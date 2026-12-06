"""Seeded label assistance using local optical flow, detector boxes and appearance.

Only A/B selection is supplied by the reviewer. Automatic continuation is a
pseudo-label, including when no quality flag fires. Human review is recorded
per role/frame; a full ImpactLabel becomes verified only after every cell is
explicitly checked. The sealed real_test split is refused by this workflow.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
import fcntl
import hashlib
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self, cast

import cv2
import numpy as np
from numpy import uint8
from numpy.typing import NDArray
from pydantic import Field, model_validator
from scipy.optimize import linear_sum_assignment

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import Box, ImpactLabel, ImpactRoadUser, _iou
from minivision_reconstruct.incident.models import IncidentError
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.fragments import colour_histogram
from minivision_reconstruct.reconstruction.models import Artifact, require_child, require_identifier


Role = Literal["A", "B"]
ReviewReason = Literal[
    "tracking_lost",
    "weak_flow",
    "detector_missing",
    "low_detection_confidence",
    "appearance_changed",
    "ambiguous_match",
    "box_size_changed",
    "image_edge",
    "identity_unconfirmed",
]
ProposalRow = tuple[float, float, float, float, int, float]


class AssistancePolicy(Artifact):
    schema_version: Literal["1.0"]
    policy_id: str
    minimum_detection_confidence: float = Field(ge=0, le=1)
    minimum_appearance_similarity: float = Field(ge=0, le=1)
    maximum_match_distance_diagonals: float = Field(gt=0)
    minimum_match_margin: float = Field(gt=0)
    maximum_box_size_ratio: float = Field(ge=1)
    minimum_feature_points: int = Field(ge=3)
    maximum_feature_points: int = Field(ge=3)
    feature_quality: float = Field(gt=0, lt=1)
    feature_spacing_pixels: float = Field(gt=0)
    maximum_forward_backward_error_pixels: float = Field(gt=0)
    minimum_flow_inlier_fraction: float = Field(gt=0, le=1)
    flow_window_pixels: int = Field(ge=3)
    flow_pyramid_levels: int = Field(ge=0)

    @model_validator(mode="after")
    def feature_counts(self) -> Self:
        if self.maximum_feature_points < self.minimum_feature_points or self.flow_window_pixels % 2 != 1:
            raise ValueError("Feature limits must be ordered and the optical-flow window must be odd.")
        return self


class ProposalDocument(Artifact):
    keyframes: tuple[int, ...] = Field(min_length=1)
    proposals: dict[int, tuple[ProposalRow, ...]]

    @model_validator(mode="after")
    def complete_frames(self) -> Self:
        if (
            tuple(sorted(set(self.keyframes))) != self.keyframes
            or min(self.keyframes) < 0
            or set(self.proposals) != set(self.keyframes)
        ):
            raise ValueError("Proposal frames must be ordered, unique and complete.")
        for rows in self.proposals.values():
            for x1, y1, x2, y2, category, confidence in rows:
                if (
                    min(x1, y1) < 0
                    or x1 >= x2
                    or y1 >= y2
                    or category not in {0, 1, 2, 3, 5, 7}
                    or not 0 <= confidence <= 1
                ):
                    raise ValueError(
                        "Detector proposals require a supported road-user class, valid source box and confidence."
                    )
        return self


class ParticipantSeed(Artifact):
    role: Role
    bbox: Box
    class_id: int


class AssistedCell(Artifact):
    role: Role
    source_frame: int
    bbox: Box | None
    proposal_index: int | None
    detection_confidence: float | None
    appearance_similarity: float | None
    flow_inlier_fraction: float | None
    reasons: tuple[ReviewReason, ...]
    origin: Literal["seed", "automatic", "unresolved"]


class AssistedPropagation(Artifact):
    schema_version: Literal["1.0"]
    clip_id: str
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    proposals_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy_fingerprint: str
    implementation_hashes: dict[str, str]
    anchor_frame: int
    keyframes: tuple[int, ...]
    seeds: tuple[ParticipantSeed, ...]
    cells: tuple[AssistedCell, ...]
    created_at: str

    @model_validator(mode="after")
    def complete_cells(self) -> Self:
        roles = {seed.role for seed in self.seeds}
        keys = {(cell.role, cell.source_frame) for cell in self.cells}
        expected = {(role, frame) for role in roles for frame in self.keyframes}
        if (
            roles not in ({"A"}, {"A", "B"})
            or len(roles) != len(self.seeds)
            or keys != expected
            or len(keys) != len(self.cells)
        ):
            raise ValueError("Propagation must contain each A/B role exactly once at every keyframe.")
        if tuple(sorted(set(self.keyframes))) != self.keyframes or self.anchor_frame not in self.keyframes:
            raise ValueError("Propagation requires unique ordered keyframes and an explicit anchor within them.")
        return self


class HumanCheck(Artifact):
    role: Role
    source_frame: int
    bbox: Box | None
    reviewer: str = Field(min_length=1)
    checked_at: str


class CellCorrection(Artifact):
    role: Role
    source_frame: int
    bbox: Box | None


class AssistedReview(Artifact):
    schema_version: Literal["1.0"]
    propagation: AssistedPropagation
    checks: tuple[HumanCheck, ...]
    corrections: tuple[CellCorrection, ...]
    notes: str

    @model_validator(mode="after")
    def unique_checks(self) -> Self:
        allowed = {(cell.role, cell.source_frame) for cell in self.propagation.cells}
        keys = {(check.role, check.source_frame) for check in self.checks}
        if (
            len(keys) != len(self.checks)
            or not keys <= allowed
            or any(not check.reviewer.strip() for check in self.checks)
        ):
            raise ValueError("Each human check must name one propagated role/frame and a reviewer.")
        corrected = {(item.role, item.source_frame) for item in self.corrections}
        if len(corrected) != len(self.corrections) or not corrected <= allowed:
            raise ValueError("Each manual correction must name one propagated role/frame.")
        edited = {(item.role, item.source_frame): item.bbox for item in self.corrections}
        if any(
            (check.role, check.source_frame) in edited and check.bbox != edited[(check.role, check.source_frame)]
            for check in self.checks
        ):
            raise ValueError("A human confirmation must refer to the latest corrected box.")
        return self


@dataclass(frozen=True)
class FlowState:
    role: Role
    class_id: int
    bbox: Box
    points: NDArray[np.float32] | None
    appearance: NDArray[np.float32]
    quality: float
    uncertain_identity: bool
    reasons: tuple[ReviewReason, ...]


class ImpactVideoConnector:
    """Bounded local frame access in either source-frame order, retaining no video-frame cache."""

    def __init__(self, video: Path) -> None:
        self.video: Path = video
        self.capture: cv2.VideoCapture = cv2.VideoCapture(str(video))
        if not self.capture.isOpened():
            self.capture.release()
            raise IncidentError(f"Cannot open impact-label source video: {video}")
        self.frame_count: int = int(self.capture.get(cv2.CAP_PROP_FRAME_COUNT))

    def read(self, frame: int) -> NDArray[uint8]:
        if not 0 <= frame < self.frame_count or not self.capture.set(cv2.CAP_PROP_POS_FRAMES, frame):
            raise IncidentError(f"Cannot seek to source frame {frame} in {self.video}.")
        success, image = self.capture.read()
        if not success:
            raise IncidentError(f"Cannot decode source frame {frame} in {self.video}.")
        return cast(NDArray[uint8], image)

    def close(self) -> None:
        self.capture.release()


def _features(gray: NDArray[uint8], box: Box, policy: AssistancePolicy) -> NDArray[np.float32] | None:
    height, width = gray.shape[:2]
    mask = np.zeros_like(gray)
    left, top, right, bottom = (
        max(0, math.ceil(box[0])),
        max(0, math.ceil(box[1])),
        min(width, int(box[2])),
        min(height, int(box[3])),
    )
    mask[top:bottom, left:right] = 255
    points = cv2.goodFeaturesToTrack(
        gray,
        maxCorners=policy.maximum_feature_points,
        qualityLevel=policy.feature_quality,
        minDistance=policy.feature_spacing_pixels,
        mask=mask,
        blockSize=3,
    )
    return None if points is None else np.asarray(points, dtype=np.float32)


def _advance(
    previous: NDArray[uint8], current: NDArray[uint8], state: FlowState, policy: AssistancePolicy
) -> FlowState:
    if state.points is None or len(state.points) < policy.minimum_feature_points:
        return FlowState(state.role, state.class_id, state.bbox, None, state.appearance, 0.0, True, ("tracking_lost",))
    next_points, forward_status, _ = cv2.calcOpticalFlowPyrLK(
        previous,
        current,
        state.points,
        np.empty_like(state.points),
        winSize=(policy.flow_window_pixels, policy.flow_window_pixels),
        maxLevel=policy.flow_pyramid_levels,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if next_points is None or forward_status is None:
        return FlowState(state.role, state.class_id, state.bbox, None, state.appearance, 0.0, True, ("tracking_lost",))
    back, backward_status, _ = cv2.calcOpticalFlowPyrLK(
        current,
        previous,
        next_points,
        np.empty_like(next_points),
        winSize=(policy.flow_window_pixels, policy.flow_window_pixels),
        maxLevel=policy.flow_pyramid_levels,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if back is None or backward_status is None:
        return FlowState(state.role, state.class_id, state.bbox, None, state.appearance, 0.0, True, ("tracking_lost",))
    old = state.points.reshape(-1, 2)
    new = np.asarray(next_points, dtype=np.float32).reshape(-1, 2)
    residual = np.linalg.norm(np.asarray(back).reshape(-1, 2) - old, axis=1)
    valid = (
        (forward_status.reshape(-1) != 0)
        & (backward_status.reshape(-1) != 0)
        & np.isfinite(residual)
        & (residual <= policy.maximum_forward_backward_error_pixels)
    )
    quality = float(np.count_nonzero(valid) / len(old))
    if np.count_nonzero(valid) < policy.minimum_feature_points:
        return FlowState(
            state.role, state.class_id, state.bbox, None, state.appearance, quality, True, ("tracking_lost",)
        )
    shifts = new[valid] - old[valid]
    dx, dy = (float(value) for value in np.median(shifts, axis=0))
    x1, y1, x2, y2 = state.bbox
    height, width = current.shape[:2]
    shifted = (x1 + dx, y1 + dy, x2 + dx, y2 + dy)
    edge = min(shifted[0], shifted[1]) < 0 or shifted[2] > width or shifted[3] > height
    box = (max(0.0, shifted[0]), max(0.0, shifted[1]), min(float(width), shifted[2]), min(float(height), shifted[3]))
    if box[0] >= box[2] or box[1] >= box[3]:
        return FlowState(
            state.role, state.class_id, state.bbox, None, state.appearance, 0.0, True, ("tracking_lost", "image_edge")
        )
    reasons = tuple(
        dict.fromkeys(
            (
                *state.reasons,
                *(("weak_flow",) if quality < policy.minimum_flow_inlier_fraction else ()),
                *(("image_edge",) if edge else ()),
            )
        )
    )
    return FlowState(
        state.role,
        state.class_id,
        box,
        np.asarray(new[valid], dtype=np.float32).reshape(-1, 1, 2),
        state.appearance,
        min(state.quality, quality),
        state.uncertain_identity or bool(reasons),
        cast(tuple[ReviewReason, ...], reasons),
    )


def _match_keyframe(
    image: NDArray[uint8],
    gray: NDArray[uint8],
    states: tuple[FlowState, ...],
    rows: tuple[ProposalRow, ...],
    frame: int,
    policy: AssistancePolicy,
) -> tuple[tuple[AssistedCell, ...], tuple[FlowState, ...]]:
    scores = np.full((len(states), len(rows)), -1000.0, dtype=np.float64)
    similarities: dict[tuple[int, int], float] = {}
    for i, state in enumerate(states):
        a = state.bbox
        diagonal = max(1.0, math.hypot(a[2] - a[0], a[3] - a[1]))
        for j, row in enumerate(rows):
            if row[4] != state.class_id:
                continue
            box = (row[0], row[1], row[2], row[3])
            distance = (
                math.dist(((a[0] + a[2]) / 2, (a[1] + a[3]) / 2), ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2))
                / diagonal
            )
            if distance > policy.maximum_match_distance_diagonals:
                continue
            similarity = 1 - cv2.compareHist(state.appearance, colour_histogram(image, box), cv2.HISTCMP_BHATTACHARYYA)
            similarities[(i, j)] = similarity
            scores[i, j] = (
                0.45 * _iou(a, box) + 0.35 * similarity + 0.2 * (1 - distance / policy.maximum_match_distance_diagonals)
            )
    assignments: dict[int, int] = {}
    if rows:
        first, second = linear_sum_assignment(-scores)
        assignments = {int(i): int(j) for i, j in zip(first, second, strict=True) if scores[i, j] > -1000}
    cells: list[AssistedCell] = []
    following: list[FlowState] = []
    for i, state in enumerate(states):
        matched_index = assignments.get(i)
        flags: list[ReviewReason] = list(state.reasons)
        if matched_index is None:
            flags.append("detector_missing")
            unmatched_box = None if state.points is None else state.bbox
            cells.append(
                AssistedCell(
                    role=state.role,
                    source_frame=frame,
                    bbox=unmatched_box,
                    proposal_index=None,
                    detection_confidence=None,
                    appearance_similarity=None,
                    flow_inlier_fraction=state.quality,
                    reasons=tuple(dict.fromkeys(flags)),
                    origin="unresolved" if unmatched_box is None else "automatic",
                )
            )
            following.append(
                FlowState(state.role, state.class_id, state.bbox, state.points, state.appearance, 1.0, True, ())
            )
            continue
        j = matched_index
        row = rows[j]
        box = (row[0], row[1], row[2], row[3])
        similarity = similarities[(i, j)]
        rivals = [float(scores[i, other]) for other in range(len(rows)) if other != j and scores[i, other] > -1000]
        rivals.extend(
            float(scores[other, j]) for other in range(len(states)) if other != i and scores[other, j] > -1000
        )
        if rivals and float(scores[i, j]) - max(rivals) < policy.minimum_match_margin:
            flags.append("ambiguous_match")
        if row[5] < policy.minimum_detection_confidence:
            flags.append("low_detection_confidence")
        if similarity < policy.minimum_appearance_similarity:
            flags.append("appearance_changed")
        size_a = math.hypot(state.bbox[2] - state.bbox[0], state.bbox[3] - state.bbox[1])
        size_b = math.hypot(box[2] - box[0], box[3] - box[1])
        if max(size_a, size_b) / min(size_a, size_b) > policy.maximum_box_size_ratio:
            flags.append("box_size_changed")
        if state.uncertain_identity:
            flags.append("identity_unconfirmed")
        cells.append(
            AssistedCell(
                role=state.role,
                source_frame=frame,
                bbox=box,
                proposal_index=j,
                detection_confidence=row[5],
                appearance_similarity=similarity,
                flow_inlier_fraction=state.quality,
                reasons=tuple(dict.fromkeys(flags)),
                origin="automatic",
            )
        )
        following.append(
            FlowState(
                state.role,
                state.class_id,
                box,
                _features(gray, box, policy),
                state.appearance,
                1.0,
                state.uncertain_identity or bool(flags),
                (),
            )
        )
    return tuple(cells), tuple(following)


def _propagate_sequence(
    connector: ImpactVideoConnector,
    anchor_image: NDArray[uint8],
    seeds: tuple[ParticipantSeed, ...],
    frames: tuple[int, ...],
    proposals: ProposalDocument,
    policy: AssistancePolicy,
) -> tuple[AssistedCell, ...]:
    previous = cast(NDArray[uint8], cv2.cvtColor(anchor_image, cv2.COLOR_BGR2GRAY))
    states = tuple(
        FlowState(
            seed.role,
            seed.class_id,
            seed.bbox,
            _features(previous, seed.bbox, policy),
            colour_histogram(anchor_image, seed.bbox),
            1.0,
            False,
            (),
        )
        for seed in seeds
    )
    cells: list[AssistedCell] = []
    for frame in frames:
        image = connector.read(frame)
        current = cast(NDArray[uint8], cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        states = tuple(_advance(previous, current, state, policy) for state in states)
        if frame in proposals.proposals:
            selected, states = _match_keyframe(image, current, states, proposals.proposals[frame], frame, policy)
            cells.extend(selected)
        previous = current
    return tuple(cells)


def propagate_participants(
    video: Path,
    clip_id: str,
    source_hash: str,
    registry: Path,
    proposal_path: Path,
    anchor_frame: int,
    seeds: tuple[ParticipantSeed, ...],
    policy: AssistancePolicy,
) -> AssistedPropagation:
    """Propagate explicit reviewer seeds over every intervening frame; all continued labels remain automatic."""
    require_identifier(clip_id, "impact clip")
    validate_development_source(registry, source_hash, "development")
    if sha256_file(video) != source_hash:
        raise IncidentError("The selected video changed before label propagation.")
    proposal_bytes = proposal_path.read_bytes()
    proposal_hash = hashlib.sha256(proposal_bytes).hexdigest()
    proposals = ProposalDocument.model_validate_json(proposal_bytes)
    implementation_paths = (Path(__file__), Path(__file__).parents[1] / "perception/fragments.py")
    implementation = {path.name: sha256_file(path) for path in implementation_paths}
    if (
        anchor_frame not in proposals.keyframes
        or not seeds
        or len({seed.role for seed in seeds}) != len(seeds)
        or len({seed.bbox for seed in seeds}) != len(seeds)
    ):
        raise IncidentError("Select unique A/B boxes in one of the predefined source keyframes.")
    connector = ImpactVideoConnector(video)
    try:
        anchor = connector.read(anchor_frame)
        height, width = anchor.shape[:2]
        for seed in seeds:
            if (
                seed.class_id not in {0, 1, 2, 3, 5, 7}
                or not 0 <= seed.bbox[0] < seed.bbox[2] <= width
                or not 0 <= seed.bbox[1] < seed.bbox[3] <= height
            ):
                raise IncidentError(f"Invalid source-image seed for road user {seed.role}: {seed.bbox}")
        cells = [
            AssistedCell(
                role=seed.role,
                source_frame=anchor_frame,
                bbox=seed.bbox,
                proposal_index=None,
                detection_confidence=None,
                appearance_similarity=None,
                flow_inlier_fraction=None,
                reasons=(),
                origin="seed",
            )
            for seed in seeds
        ]
        cells.extend(
            _propagate_sequence(
                connector,
                anchor,
                seeds,
                tuple(range(anchor_frame - 1, proposals.keyframes[0] - 1, -1)),
                proposals,
                policy,
            )
        )
        cells.extend(
            _propagate_sequence(
                connector, anchor, seeds, tuple(range(anchor_frame + 1, proposals.keyframes[-1] + 1)), proposals, policy
            )
        )
    finally:
        connector.close()
    if sha256_file(video) != source_hash:
        raise IncidentError("The source video changed during label propagation.")
    if sha256_file(proposal_path) != proposal_hash or any(
        sha256_file(path) != implementation[path.name] for path in implementation_paths
    ):
        raise IncidentError(
            "Proposal aids or propagation code changed during this run. Repeat propagation on stable inputs."
        )
    return AssistedPropagation(
        schema_version="1.0",
        clip_id=clip_id,
        source_video_sha256=source_hash,
        proposals_sha256=proposal_hash,
        policy_fingerprint=hashlib.sha256(policy.model_dump_json().encode()).hexdigest(),
        implementation_hashes=implementation,
        anchor_frame=anchor_frame,
        keyframes=proposals.keyframes,
        seeds=seeds,
        cells=tuple(sorted(cells, key=lambda cell: (cell.source_frame, cell.role))),
        created_at=datetime.now(UTC).isoformat(),
    )


def reviewed_label(review: AssistedReview, original: ImpactLabel, reviewer: str) -> ImpactLabel:
    """Only individually human-checked cells can establish a fully verified evaluation label."""
    propagation = review.propagation
    if not reviewer.strip():
        raise IncidentError("Enter the name of the reviewer saving these labels.")
    if (
        original.clip_id != propagation.clip_id
        or original.source_video_sha256 != propagation.source_video_sha256
        or original.split != "real_dev"
        or original.keyframes != propagation.keyframes
    ):
        raise IncidentError("Assisted review does not match the selected development label and source.")
    checks = {(check.role, check.source_frame): check for check in review.checks}
    corrections = {(item.role, item.source_frame): item for item in review.corrections}
    expected = {(cell.role, cell.source_frame) for cell in propagation.cells}
    complete = set(checks) == expected
    users = tuple(
        ImpactRoadUser(
            role=seed.role,
            boxes={
                cell.source_frame: checks[(cell.role, cell.source_frame)].bbox
                if (cell.role, cell.source_frame) in checks
                else corrections[(cell.role, cell.source_frame)].bbox
                if (cell.role, cell.source_frame) in corrections
                else cell.bbox
                for cell in propagation.cells
                if cell.role == seed.role
            },
        )
        for seed in propagation.seeds
    )
    return ImpactLabel.model_validate(
        original.model_copy(
            update={
                "road_users": users,
                "status": "verified" if complete else "draft",
                "annotator": "; ".join(sorted({check.reviewer for check in review.checks}))
                if complete
                else "assisted-pseudo-labels",
                "notes": review.notes,
            }
        ).model_dump()
    )


def save_assisted_review(
    review: AssistedReview, original: ImpactLabel, reviewer: str, label_path: Path, work: Path
) -> ImpactLabel:
    """Save progress with immutable review receipts; never replace an existing verified annotation."""
    label = reviewed_label(review, original, reviewer)
    directory = require_child(work / "assisted" / original.clip_id, work)
    directory.mkdir(parents=True, exist_ok=True)
    content = review.model_dump_json(indent=2).encode()
    with (directory / ".save.lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if label_path.exists() and ImpactLabel.model_validate_json(label_path.read_bytes()).status == "verified":
            raise IncidentError("This clip already has a verified annotation. Its saved ground truth is preserved.")
        receipt = directory / (hashlib.sha256(content).hexdigest() + ".json")
        if not receipt.exists():
            with receipt.open("xb") as stream:
                stream.write(content)
        with TemporaryDirectory(prefix=".impact-review-", dir=label_path.parent) as temporary:
            staged = Path(temporary) / label_path.name
            staged.write_text(label.model_dump_json(indent=2) + "\n", encoding="utf-8")
            staged.replace(label_path)
        with TemporaryDirectory(prefix=".review-pointer-", dir=directory) as temporary:
            pointer = Path(temporary) / "current.json"
            pointer.write_bytes(content)
            pointer.replace(directory / "current.json")
    return label
