"""Validate source-access guards and metric/reference semantics before fitting."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from minivision_reconstruct.domain.models import TrackRecord
from minivision_reconstruct.evidence.phase_one import (
    PhaseOnePlan,
    RegistryEntry,
    ReleasedImpactReference,
    candidate_role,
    read_permitted,
)
from minivision_reconstruct.perception.benchmark import TruthBox
from minivision_reconstruct.perception.phase_one_baseline import (
    FrameEvidence,
    evaluate_boxes,
    evaluate_identities,
    run_phase_one_baseline,
)


def test_sealed_source_refused_before_any_file_read(tmp_path: Path) -> None:
    entry = RegistryEntry(
        local_video_id="sealed",
        source_video_id="sealed",
        split="real_test",
        development_allowed=False,
        local_relative_path="missing.mp4",
        sha256="a" * 64,
        annotation_path="missing.json",
        licence="synthetic metadata fixture",
    )
    with pytest.raises(ValueError, match="Reserved source content access refused"):
        read_permitted(tmp_path / "missing.mp4", entry, tmp_path / "missing.csv")


def test_plan_refuses_reserved_baseline_sequence() -> None:
    path = Path("evaluation/system-improvement-001/plans/phase-one.json")
    plan = PhaseOnePlan.model_validate_json(path.read_bytes())
    document = plan.model_dump()
    document["validation_sequences"] = plan.reserved_sequences[:1]
    with pytest.raises(ValidationError, match="disjoint from reserved"):
        PhaseOnePlan.model_validate(document)


def test_recording_group_partition_is_stable() -> None:
    groups = ("recording-a", "recording-b", "recording-c")
    first = {group: candidate_role(group, 9) for group in groups}
    second = {group: candidate_role(group, 9) for group in reversed(groups)}
    assert first == second


def test_baseline_refuses_redefined_split_before_detector_loading(
    tmp_path: Path,
) -> None:
    plan = PhaseOnePlan.model_validate_json(
        Path("evaluation/system-improvement-001/plans/phase-one.json").read_bytes()
    )
    document = plan.model_dump(mode="json")
    document["validation_sequences"] = ["SEALED"]
    document["reserved_sequences"] = ["OTHER"]
    manifest = tmp_path / plan.ua_manifest
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "dataset": "Synthetic split metadata",
                "tuning_sequences": ["PUBLIC"],
                "evaluation_sequences": ["SEALED"],
                "sequences": [],
            }
        )
    )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="split commitments differ"):
        run_phase_one_baseline(tmp_path, plan_path, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_identity_swap_cannot_receive_perfect_tracking_score() -> None:
    frames: list[FrameEvidence] = []
    for frame in range(2):
        targets = tuple(
            TruthBox(
                source_frame=frame,
                identity=str(index),
                class_name="car",
                bbox=(float(index * 20), 0.0, float(index * 20 + 10), 10.0),
            )
            for index in range(2)
        )
        predictions = tuple(
            TrackRecord(
                "fixture",
                "fixture",
                frame,
                frame / 25.0,
                index + 1 if frame == 0 else 2 - index,
                2,
                "car",
                0.9,
                *target.bbox,
                "observed",
                1,
                0,
                "1.0",
            )
            for index, target in enumerate(targets)
        )
        frames.append(FrameEvidence(targets, predictions))
    boxes = evaluate_boxes(tuple(frames), 0.5)
    identities = evaluate_identities(tuple(frames), 0.5)
    assert boxes.f1 == 1.0
    assert identities.id_true_positives == 2
    assert identities.id_false_positives == identities.id_false_negatives == 2
    assert identities.idf1 == 0.5
    assert identities.identity_switches_last_matched == 2


def test_published_end_boundary_is_explicitly_flagged() -> None:
    reference = ReleasedImpactReference(
        format="minivision.released-impact-reference/1",
        clip_id="fixture",
        source_video_sha256="a" * 64,
        source="fixture.mp4",
        frames=100,
        duration_seconds=4.0,
        impact_frame=100,
        impact_seconds=4.0,
        source_indexing_status="released_frame_equals_frame_count_requires_review",
        impact_box_normalized=(0.1, 0.1, 0.4, 0.4),
        collision_type="rear-end",
        rollover=False,
        annotator="ACCIDENT released dataset annotations",
        label_scope="one_released_impact_not_complete_clip_review",
        participant_identity_truth=False,
        complete_clip_reviewed=False,
    )
    document = reference.model_dump()
    document["source_indexing_status"] = "in_range"
    with pytest.raises(ValidationError, match="indexing status contradicts"):
        ReleasedImpactReference.model_validate(document)
