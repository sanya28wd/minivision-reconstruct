"""Before/after full-clip scoring with explicit missing human truth and separate synthetic controls.

Reports, released impact regions and generated participant suggestions cannot certify
full-clip event truth. Contact precision/recall uses independently reviewed full clips;
participant coverage uses only source-bound verified A/B keyframes. They are distinct
measures, and completely unlabelled vehicles are never counted as detector false positives.
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import ImpactLabel, track_continuity
from minivision_reconstruct.incident.models import IncidentEvent
from minivision_reconstruct.incident.proposal_benchmark import (
    AnnotatedEvent,
    EventTruth,
    proposal_metrics,
)
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector
from minivision_reconstruct.reconstruction.models import (
    Artifact,
    ReconstructionError,
    ReplayBundle,
)
from minivision_reconstruct.reconstruction.storage import (
    read_record,
    verify_hash,
    write_record,
)


class ClipEventReview(Artifact):
    format: Literal["minivision.full-clip-review/1"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_frame_count: int = Field(gt=0)
    reviewer: str = Field(min_length=1)
    origin: Literal["human", "synthetic_generator"]
    reviewed_at: datetime
    complete_clip_reviewed: Literal[True]
    events: tuple[AnnotatedEvent, ...]
    notes: str

    @model_validator(mode="after")
    def complete_source(self) -> Self:
        if not self.reviewer.strip() or self.reviewed_at.tzinfo is None:
            raise ValueError(
                "A full-clip review requires a named reviewer and timezone-aware review timestamp."
            )
        if len({event.event_id for event in self.events}) != len(self.events):
            raise ValueError("Full-clip reference event IDs must be unique.")
        if any(
            event.frame_window[1] >= self.source_frame_count for event in self.events
        ):
            raise ValueError(
                "A reference contact interval extends past the original source frames."
            )
        return self


class AccuracyCase(Artifact):
    case_id: str
    title: str
    clip_id: str
    split: Literal["development", "synthetic"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    baseline_reconstruction: Path
    candidate_reconstruction: Path
    baseline_scene_revision: str
    baseline_marker_revision: str
    candidate_scene_revision: str
    candidate_marker_revision: str
    baseline_events: Path
    candidate_events: Path
    baseline_events_sha256: str
    candidate_events_sha256: str
    event_reviews: Path
    participant_labels: Path


class AccuracyCorpus(Artifact):
    format: Literal["minivision.accuracy-corpus/1"]
    experiment_plan: Path
    experiment_plan_sha256: str
    incident_config_sha256: str
    cases: tuple[AccuracyCase, ...]

    @model_validator(mode="after")
    def distinct_sources(self) -> Self:
        if not self.cases or len(
            {case.source_video_sha256 for case in self.cases}
        ) != len(self.cases):
            raise ValueError(
                "An accuracy corpus requires nonempty, unique source recordings."
            )
        return self


class EventMatch(Artifact):
    event_id: str
    proposal_id: str
    peak_frame: int


class TrackingPreview(Artifact):
    format: Literal["minivision.accuracy-tracking-preview/1"]
    source_video_sha256: str
    reconstruction_manifest_sha256: str
    tracking_manifest_sha256: str
    tracking_video_sha256: str
    preview_sha256: str
    frame_count: int = Field(gt=0)


def verified_tracking_preview(run: Path, bundle: ReplayBundle) -> Path | None:
    """Present source-frame-labelled tracking footage only after checking its reconstruction and tracking lineage."""
    directory = run / "accuracy_preview"
    if not directory.exists():
        return None
    preview = read_record(directory / "manifest.json", TrackingPreview)
    if (
        preview.source_video_sha256 != bundle.manifest.source_video_sha256
        or preview.frame_count != len(bundle.source_frames)
    ):
        raise ReconstructionError(
            "Tracking preview belongs to different footage or source frames."
        )
    verify_hash(run / "manifest.json", preview.reconstruction_manifest_sha256)
    tracking = run.parents[1] / "tracks" / bundle.manifest.tracking_run
    verify_hash(tracking / "run_manifest.json", preview.tracking_manifest_sha256)
    verify_hash(tracking / "tracking.avi", preview.tracking_video_sha256)
    verify_hash(directory / "tracks.mp4", preview.preview_sha256)
    return directory / "tracks.mp4"


class ContactMetrics(Artifact):
    ground_truth_events: int
    predicted_events: int
    matched_events: int
    false_positives: int
    false_negatives: int
    precision: float | None
    recall: float | None
    false_alarms_per_clip: int
    negative_clip: bool
    matches: tuple[EventMatch, ...]


class ParticipantMetrics(Artifact):
    role: str
    visible_keyframes: int
    covered_keyframes: int
    identity_switches: int
    same_id_through_impact: bool


class MatchedImpactRole(Artifact):
    matched_track: dict[int, int | None]
    covered: int
    visible: int
    same_id_through_impact: bool


class AccuracyChannel(Artifact):
    contact: ContactMetrics | None
    participants: tuple[ParticipantMetrics, ...] | None
    contact_proposals: int
    proximity_proposals: int


class AccuracyScore(Artifact):
    case_id: str
    split: Literal["development", "synthetic"]
    source_video_sha256: str
    reviewed_complete_clip: bool
    event_review_sha256: str | None
    participant_labels_verified: bool
    participant_labels_sha256: str | None
    baseline: AccuracyChannel
    candidate: AccuracyChannel
    baseline_manifest_sha256: str
    candidate_manifest_sha256: str
    baseline_tracking_manifest_sha256: str
    candidate_tracking_manifest_sha256: str


def save_event_review(directory: Path, review: ClipEventReview) -> Path:
    """Append a content-addressed review; earlier annotations remain intact and verifiable."""
    payload = (review.model_dump_json(indent=2) + "\n").encode()
    digest = hashlib.sha256(payload).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"review-{digest}.json"
    if path.exists():
        verify_hash(path, digest)
    else:
        write_record(path, review)
    return path


def latest_event_review(directory: Path) -> tuple[Path, ClipEventReview] | None:
    """Select the latest explicit review after checking every saved review's content address."""
    rows: list[tuple[Path, ClipEventReview]] = []
    for path in sorted(directory.glob("review-*.json")):
        verify_hash(path, path.stem.removeprefix("review-"))
        rows.append((path, read_record(path, ClipEventReview)))
    return max(rows, key=lambda row: row[1].reviewed_at) if rows else None


def validate_case_source(
    case: AccuracyCase, bundle: ReplayBundle, registry: Path
) -> None:
    validate_development_source(registry, case.source_video_sha256, case.split)
    if (
        bundle.manifest.source_video_sha256 != case.source_video_sha256
        or bundle.manifest.case_id != case.case_id
    ):
        raise ReconstructionError(
            "Accuracy case does not match its source recording and reconstruction case."
        )


def participant_metrics(
    bundle: ReplayBundle, label: ImpactLabel, minimum_iou: float
) -> tuple[ParticipantMetrics, ...]:
    tracks: dict[int, dict[int, tuple[float, float, float, float]]] = {}
    for row in bundle.observations:
        if row.bbox is not None and row.state in {"observed", "recovered", "manual"}:
            tracks.setdefault(row.track_id, {})[row.source_frame] = row.bbox
    matched = track_continuity(label, tracks, minimum_iou)
    result: list[ParticipantMetrics] = []
    for role in sorted(matched):
        data = MatchedImpactRole.model_validate(matched[role])
        identities = [data.matched_track[key] for key in sorted(data.matched_track)]
        switches = sum(
            a is not None and b is not None and a != b
            for a, b in zip(identities, identities[1:], strict=False)
        )
        result.append(
            ParticipantMetrics(
                role=role,
                visible_keyframes=data.visible,
                covered_keyframes=data.covered,
                identity_switches=switches,
                same_id_through_impact=data.same_id_through_impact,
            )
        )
    return tuple(result)


def load_events(
    path: Path, digest: str, case: AccuracyCase, bundle: ReplayBundle
) -> tuple[IncidentEvent, ...]:
    verify_hash(path, digest)
    events = TypeAdapter(tuple[IncidentEvent, ...]).validate_json(path.read_bytes())
    if any(
        event.case_id != case.case_id
        or event.peak_frame >= len(bundle.source_frames)
        or abs(event.peak_time - bundle.source_frames[event.peak_frame].source_time)
        > 1e-6
        for event in events
    ):
        raise ReconstructionError(
            "Accuracy proposals do not match the complete source-frame index."
        )
    return events


def score_accuracy_case(case: AccuracyCase, registry: Path) -> AccuracyScore:
    """Unknown event truth stays null, never an empty no-contact reference or a zero score."""
    validate_development_source(registry, case.source_video_sha256, case.split)
    baseline_root = case.baseline_reconstruction.parents[3]
    candidate_root = case.candidate_reconstruction.parents[3]
    if baseline_root != candidate_root:
        raise ReconstructionError(
            "Before/after reconstructions must belong to the same case root."
        )
    baseline = ReplayMediaConnector(
        baseline_root,
        case.baseline_reconstruction,
        case.baseline_scene_revision,
        case.baseline_marker_revision,
        0,
    ).bundle
    candidate = ReplayMediaConnector(
        candidate_root,
        case.candidate_reconstruction,
        case.candidate_scene_revision,
        case.candidate_marker_revision,
        0,
    ).bundle
    for bundle in (baseline, candidate):
        validate_case_source(case, bundle, registry)
    if baseline.source_frames != candidate.source_frames:
        raise ReconstructionError(
            "Before/after accuracy comparison requires identical complete source-frame indices."
        )
    review_pair = latest_event_review(case.event_reviews)
    review = review_pair[1] if review_pair is not None else None
    if review is not None and (
        review.source_video_sha256 != case.source_video_sha256
        or review.source_frame_count != len(baseline.source_frames)
        or (case.split == "development" and review.origin != "human")
    ):
        raise ReconstructionError(
            "Full-clip review must match this recording and use human review for real development footage."
        )
    label = (
        read_record(case.participant_labels, ImpactLabel)
        if case.participant_labels.exists()
        else None
    )
    if label is not None and (
        label.source_video_sha256 != case.source_video_sha256
        or label.clip_id != case.clip_id
        or label.split != "real_dev"
    ):
        raise ReconstructionError(
            "Participant annotations do not match this development recording."
        )
    if label is not None and max(label.keyframes) >= len(baseline.source_frames):
        raise ReconstructionError(
            "Participant annotation keyframes extend beyond the original source."
        )
    verified = label is not None and label.status == "verified"
    channels: list[AccuracyChannel] = []
    for bundle, path, digest in (
        (baseline, case.baseline_events, case.baseline_events_sha256),
        (candidate, case.candidate_events, case.candidate_events_sha256),
    ):
        events = load_events(path, digest, case, bundle)
        contact = tuple(
            event for event in events if event.event_type != "near_miss_candidate"
        )
        metrics = None
        if review is not None:
            truth = EventTruth(
                format="minivision.event-truth/1",
                source_video_sha256=case.source_video_sha256,
                split=case.split,
                annotator=review.reviewer,
                complete_clip_labelled=True,
                events=tuple(
                    event
                    for event in review.events
                    if event.event_type != "near_miss_candidate"
                ),
            )
            metrics = ContactMetrics.model_validate(proposal_metrics(truth, contact))
        channels.append(
            AccuracyChannel(
                contact=metrics,
                participants=participant_metrics(bundle, label, 0.3)
                if verified and label is not None
                else None,
                contact_proposals=len(contact),
                proximity_proposals=len(events) - len(contact),
            )
        )
    tracking = baseline_root / case.case_id / "analysis/tracks"
    return AccuracyScore(
        case_id=case.case_id,
        split=case.split,
        source_video_sha256=case.source_video_sha256,
        reviewed_complete_clip=review is not None,
        event_review_sha256=sha256_file(review_pair[0])
        if review_pair is not None
        else None,
        participant_labels_verified=verified,
        participant_labels_sha256=sha256_file(case.participant_labels)
        if verified
        else None,
        baseline=channels[0],
        candidate=channels[1],
        baseline_manifest_sha256=sha256_file(
            case.baseline_reconstruction / "manifest.json"
        ),
        candidate_manifest_sha256=sha256_file(
            case.candidate_reconstruction / "manifest.json"
        ),
        baseline_tracking_manifest_sha256=sha256_file(
            tracking / baseline.manifest.tracking_run / "run_manifest.json"
        ),
        candidate_tracking_manifest_sha256=sha256_file(
            tracking / candidate.manifest.tracking_run / "run_manifest.json"
        ),
    )


def score_accuracy_corpus(corpus_path: Path, registry: Path, output: Path) -> Path:
    """Write a reproducible paired snapshot; synthetic controls never stand in for real negative clips."""
    corpus = read_record(corpus_path, AccuracyCorpus)
    verify_hash(corpus.experiment_plan, corpus.experiment_plan_sha256)
    scores = tuple(score_accuracy_case(case, registry) for case in corpus.cases)
    real = tuple(score for score in scores if score.split == "development")
    positives = sum(
        score.baseline.contact is not None and not score.baseline.contact.negative_clip
        for score in real
    )
    negatives = sum(
        score.baseline.contact is not None and score.baseline.contact.negative_clip
        for score in real
    )
    verified_participants = sum(score.participant_labels_verified for score in real)
    snapshot = {
        "format": "minivision.accuracy-comparison/1",
        "corpus_sha256": sha256_file(corpus_path),
        "experiment_plan_sha256": corpus.experiment_plan_sha256,
        "registry_sha256": sha256_file(registry),
        "incident_config_sha256": corpus.incident_config_sha256,
        "verified_real_contact_clips": positives,
        "verified_real_no_contact_clips": negatives,
        "verified_real_participant_clips": verified_participants,
        "adoption_status": "awaiting_independent_metric_review"
        if positives >= 4 and negatives >= 4 and verified_participants >= 4
        else "blocked_by_missing_reference_annotations",
        "candidate_adopted": False,
        "scores": [score.model_dump(mode="json") for score in scores],
        "limitations": [
            "Missing human truth is null, not No Incident or a zero accuracy score.",
            "Real and synthetic sources are separate; synthetic negatives do not measure real-world specificity.",
            "Participant keyframes assess the annotated involved road users, not whole-scene detector precision.",
            "Report-guided output is dependent on the video analysis; agreement is not independent validation.",
            "Development convenience sample only; sealed test footage remains unopened.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(
            json.dumps(snapshot, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
    return output
