"""Source-file integration checks for honest missing truth, negative scoring and sealed-source refusal."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from minivision_reconstruct.domain.models import DetectorProvenance
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.accuracy_benchmark import (
    AccuracyCase,
    ClipEventReview,
    participant_metrics,
    save_event_review,
    score_accuracy_case,
)
from minivision_reconstruct.incident.impact_labels import ImpactLabel, ImpactRoadUser
from minivision_reconstruct.incident.models import (
    EvidenceSignal,
    IncidentEvent,
    PhaseBounds,
)
from minivision_reconstruct.incident.temporal_packet import select_temporal_candidates
from minivision_reconstruct.perception.guided_tracking import validated_recheck
from minivision_reconstruct.reconstruction.demo import create_controlled_demo
from minivision_reconstruct.reconstruction.guidance import (
    ContactCue,
    ReconstructionGuidance,
    recheck_windows,
)
from minivision_reconstruct.reconstruction.guided_recheck import (
    CandidateDetection,
    RecheckFrame,
    RecheckResult,
)
from minivision_reconstruct.reconstruction.models import (
    ArtifactHash,
    ReconstructionError,
)
from minivision_reconstruct.reconstruction.storage import load_bundle, write_record


@pytest.fixture()
def synthetic_case(tmp_path: Path) -> tuple[AccuracyCase, Path]:
    demo = create_controlled_demo(
        tmp_path / "cases", "accuracy-synthetic", 2, 2, "ffmpeg", "ffprobe"
    )
    bundle = load_bundle(demo.reconstruction_directory, "initial", "initial")
    source = bundle.source_frames[10]
    event = IncidentEvent(
        event_id="synthetic-false-contact",
        case_id=demo.case_id,
        event_type="collision_candidate",
        track_ids=(1, 2),
        start_frame=source.source_frame,
        peak_frame=source.source_frame,
        end_frame=source.source_frame,
        start_time=source.source_time,
        peak_time=source.source_time,
        end_time=source.source_time,
        time_window=(0.0, 1.0),
        location=(20.0, 20.0),
        location_uncertainty=1.0,
        unit="m",
        signals=(
            EvidenceSignal(
                name="closest_approach",
                kind="proximity",
                track_ids=(1, 2),
                source_frames=(10,),
                supporting_event_ids=(),
                description="Deliberate synthetic false proposal for negative scoring.",
            ),
        ),
        conflict_id=None,
        phases=PhaseBounds(
            pre_event=(0.0, 0.0), event=(0.0, 1.0), post_event=(1.0, 2.0)
        ),
        predicted_collision_type="unknown",
        confidence="low",
        provenance="inferred",
        status="PROPOSED_BY_SYSTEM",
        created_by="synthetic benchmark fixture",
    )
    baseline = tmp_path / "baseline-events.json"
    candidate = tmp_path / "candidate-events.json"
    baseline.write_text("[]\n")
    candidate.write_text(json.dumps([event.model_dump(mode="json")]))
    registry = tmp_path / "registry.csv"
    registry.write_text("sha256,development_allowed\n")
    case = AccuracyCase(
        case_id=demo.case_id,
        title="Synthetic no-contact contract fixture",
        clip_id=demo.case_id,
        split="synthetic",
        source_video_sha256=bundle.manifest.source_video_sha256,
        baseline_reconstruction=demo.reconstruction_directory,
        candidate_reconstruction=demo.reconstruction_directory,
        baseline_scene_revision="initial",
        baseline_marker_revision="initial",
        candidate_scene_revision="initial",
        candidate_marker_revision="initial",
        baseline_events=baseline,
        candidate_events=candidate,
        baseline_events_sha256=sha256_file(baseline),
        candidate_events_sha256=sha256_file(candidate),
        event_reviews=tmp_path / "reviews",
        participant_labels=tmp_path / "unlabelled.json",
    )
    return case, registry


def test_missing_truth_stays_unknown_then_complete_negative_counts_false_alarm(
    synthetic_case: tuple[AccuracyCase, Path],
) -> None:
    case, registry = synthetic_case
    unknown = score_accuracy_case(case, registry)
    assert unknown.baseline.contact is None and unknown.candidate.contact is None
    assert (
        unknown.baseline.participants is None
        and not unknown.participant_labels_verified
    )
    review = ClipEventReview(
        format="minivision.full-clip-review/1",
        source_video_sha256=case.source_video_sha256,
        source_frame_count=50,
        reviewer="Synthetic reference generator",
        origin="synthetic_generator",
        reviewed_at=datetime.now(UTC),
        complete_clip_reviewed=True,
        events=(),
        notes="Controlled test of no-contact scoring, not real-world validation.",
    )
    path = save_event_review(case.event_reviews, review)
    assert save_event_review(case.event_reviews, review) == path
    scored = score_accuracy_case(case, registry)
    assert scored.baseline.contact is not None and scored.candidate.contact is not None
    assert scored.baseline.contact.false_positives == 0
    assert (
        scored.candidate.contact.false_positives == 1
        and scored.candidate.contact.false_negatives == 0
    )
    assert (
        scored.candidate.contact.recall is None
        and scored.candidate.contact.negative_clip
    )
    assert scored.event_review_sha256 == sha256_file(path)
    path.write_text(
        path.read_text().replace("Synthetic reference generator", "Modified review")
    )
    with pytest.raises(ReconstructionError, match="Integrity mismatch"):
        score_accuracy_case(case, registry)


def test_synthetic_review_cannot_be_real_reference_truth(
    synthetic_case: tuple[AccuracyCase, Path],
) -> None:
    case, registry = synthetic_case
    registry.write_text(
        f"sha256,development_allowed\n{case.source_video_sha256},true\n"
    )
    save_event_review(
        case.event_reviews,
        ClipEventReview(
            format="minivision.full-clip-review/1",
            source_video_sha256=case.source_video_sha256,
            source_frame_count=50,
            reviewer="Synthetic reference generator",
            origin="synthetic_generator",
            reviewed_at=datetime.now(UTC),
            complete_clip_reviewed=True,
            events=(),
            notes="Must not be accepted as real human truth.",
        ),
    )
    with pytest.raises(ReconstructionError, match="human review"):
        score_accuracy_case(case.model_copy(update={"split": "development"}), registry)


def test_sealed_source_is_refused_before_reconstruction_access(
    synthetic_case: tuple[AccuracyCase, Path], tmp_path: Path
) -> None:
    case, registry = synthetic_case
    registry.write_text(
        f"sha256,development_allowed\n{case.source_video_sha256},false\n"
    )
    inaccessible = case.model_copy(
        update={"baseline_reconstruction": tmp_path / "must-not-open"}
    )
    with pytest.raises(ValueError, match="sealed"):
        score_accuracy_case(inaccessible, registry)


def test_guided_cache_requires_each_selected_frame_once_with_exact_source_time(
    synthetic_case: tuple[AccuracyCase, Path], tmp_path: Path
) -> None:
    case, _registry = synthetic_case
    bundle = load_bundle(case.baseline_reconstruction, "initial", "initial")
    cache = tmp_path / "recheck"
    cache.mkdir()
    guidance = ReconstructionGuidance(
        format="incidentdesk.reconstruction-guidance/1",
        source_video_sha256=case.source_video_sha256,
        report_sha256="a" * 64,
        report_run_id="synthetic-fixture",
        producer="synthetic-fixture",
        prompt_version="synthetic",
        incident_status="Collision",
        created_at="2026-11-22T00:00:00Z",
        cues=(
            ContactCue(
                kind="contact_window",
                start_seconds=0.0,
                end_seconds=0.0,
                subject="Synthetic scene",
                other_party="",
                confidence=None,
                description="Technical input validation fixture, not contact truth.",
            ),
        ),
    )
    write_record(cache / "guidance.json", guidance)
    frame = RecheckFrame(
        source_frame=0,
        source_time=0.0,
        inference_seconds=0.0,
        detections=(
            CandidateDetection(
                class_name="car",
                bbox=(10.0, 10.0, 20.0, 20.0),
                confidence=0.9,
                overlapping_track_ids=(),
            ),
        ),
        unavailable_track_ids=(),
        interpolated_track_ids=(),
    )
    (cache / "detections.jsonl").write_text(frame.model_dump_json() + "\n")
    baseline_hash = sha256_file(case.baseline_reconstruction / "manifest.json")
    result = RecheckResult(
        format="minivision.report-guided-recheck/1",
        source_video_sha256=case.source_video_sha256,
        reconstruction_manifest_sha256=baseline_hash,
        guidance_sha256=sha256_file(cache / "guidance.json"),
        report_sha256=guidance.report_sha256,
        detector_config_sha256="b" * 64,
        detector=DetectorProvenance(
            model_family="synthetic",
            model_name="synthetic",
            model_version="synthetic",
            library_version="synthetic",
            weight_source="synthetic fixture",
            weight_sha256="c" * 64,
            device="cpu",
            model_license="synthetic",
            model_size_bytes=1,
        ),
        padding_seconds=0.01,
        overlap_threshold=0.5,
        windows=recheck_windows(bundle, guidance, 0.01),
        checked_frames=1,
        candidate_detections=1,
        detections_without_track_overlap=1,
        frames_with_unavailable_tracks=0,
        review_status="unreviewed",
        independent_confirmation=False,
        limitations=("Technical fixture only",),
        artifacts=tuple(
            ArtifactHash(filename=name, sha256=sha256_file(cache / name))
            for name in ("guidance.json", "detections.jsonl")
        ),
    )
    write_record(cache / "manifest.json", result)
    _manifest, rows = validated_recheck(
        bundle, cache, sha256_file(cache / "manifest.json"), baseline_hash
    )
    assert tuple(rows) == (0,)
    incorrect = frame.model_copy(update={"source_time": 0.4})
    (cache / "detections.jsonl").write_text(incorrect.model_dump_json() + "\n")
    wrong_clock = result.model_copy(
        update={
            "artifacts": tuple(
                ArtifactHash(filename=name, sha256=sha256_file(cache / name))
                for name in ("guidance.json", "detections.jsonl")
            )
        }
    )
    (cache / "manifest.json").write_text(wrong_clock.model_dump_json())
    with pytest.raises(ReconstructionError, match="incorrect source time"):
        validated_recheck(
            bundle, cache, sha256_file(cache / "manifest.json"), baseline_hash
        )
    (cache / "detections.jsonl").write_text((frame.model_dump_json() + "\n") * 2)
    duplicates = result.model_copy(
        update={
            "checked_frames": 2,
            "candidate_detections": 2,
            "artifacts": tuple(
                ArtifactHash(filename=name, sha256=sha256_file(cache / name))
                for name in ("guidance.json", "detections.jsonl")
            ),
        }
    )
    (cache / "manifest.json").write_text(duplicates.model_dump_json())
    with pytest.raises(ReconstructionError, match="exactly once"):
        validated_recheck(
            bundle, cache, sha256_file(cache / "manifest.json"), baseline_hash
        )


def test_verified_synthetic_keyframes_detect_an_identity_change_without_losing_coverage(
    synthetic_case: tuple[AccuracyCase, Path],
) -> None:
    case, _registry = synthetic_case
    bundle = load_bundle(case.baseline_reconstruction, "initial", "initial")
    gold = ImpactLabel(
        schema_version="1.0",
        clip_id=case.clip_id,
        split="real_dev",
        collision_type="rear_end",
        impact_frame=10,
        frame_rate=25.0,
        keyframes=(0, 10),
        road_users=tuple(
            ImpactRoadUser(
                role=role,
                boxes={
                    frame: next(
                        row.bbox
                        for row in bundle.observations
                        if row.track_id == identity and row.source_frame == frame
                    )
                    for frame in (0, 10)
                },
            )
            for role, identity in (("A", 1), ("B", 2))
        ),
        annotator="Known synthetic fixture identities",
        status="verified",
        notes="Synthetic correspondence test only, not real human ground truth.",
        source_video_sha256=case.source_video_sha256,
    )
    changed = bundle.model_copy(
        update={
            "observations": tuple(
                row.model_copy(update={"track_id": 99})
                if row.track_id == 1 and row.source_frame == 10
                else row
                for row in bundle.observations
            )
        }
    )
    baseline = participant_metrics(bundle, gold, 0.3)
    candidate = participant_metrics(changed, gold, 0.3)
    assert baseline[0].covered_keyframes == candidate[0].covered_keyframes == 2
    assert baseline[0].identity_switches == 0 and candidate[0].identity_switches == 1
    assert (
        baseline[0].same_id_through_impact and not candidate[0].same_id_through_impact
    )
    assert candidate[1].identity_switches == 0


def test_contact_attention_is_not_crowded_out_by_higher_confidence_proximity(
    synthetic_case: tuple[AccuracyCase, Path],
) -> None:
    case, _registry = synthetic_case
    contact = TypeAdapter(tuple[IncidentEvent, ...]).validate_json(
        case.candidate_events.read_bytes()
    )[0]
    proximity = tuple(
        contact.model_copy(
            update={
                "event_id": f"near-{frame}",
                "event_type": "near_miss_candidate",
                "confidence": "medium",
                "start_frame": frame,
                "peak_frame": frame,
                "end_frame": frame,
                "start_time": frame * 0.04,
                "peak_time": frame * 0.04,
                "end_time": frame * 0.04,
            }
        )
        for frame in (0, 1, 2, 3, 4, 5)
    )
    selected = select_temporal_candidates((*proximity, contact), 2, 0.2)
    assert selected[0].event_id == contact.event_id
    assert selected[1].peak_time == 0.0
    assert len(selected) == 2
