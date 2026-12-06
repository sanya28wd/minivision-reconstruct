"""Real synthetic-video propagation and honest review-state persistence."""

from datetime import UTC, datetime
import csv
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_assistance import (
    AssistedReview,
    AssistancePolicy,
    HumanCheck,
    ParticipantSeed,
    propagate_participants,
    reviewed_label,
    save_assisted_review,
)
from minivision_reconstruct.incident.impact_labels import ImpactLabel, ImpactRoadUser
from minivision_reconstruct.incident.models import IncidentError


def test_seeded_propagation_flags_uncertainty_and_requires_explicit_human_checks(tmp_path: Path) -> None:
    video = tmp_path / "synthetic-road.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (240, 120))
    assert writer.isOpened()
    keyframes = (0, 5, 10, 15, 20)
    proposals: dict[int, list[list[float]]] = {}
    rng = np.random.default_rng(7)
    texture = rng.integers(0, 70, (30, 30, 3), dtype=np.uint8)
    for frame in range(25):
        image = np.full((120, 240, 3), 230, dtype=np.uint8)
        positions = ((20 + frame * 2, (0, 0, 160)), (190 - frame * 2, (160, 0, 0)))
        boxes: list[list[float]] = []
        for index, (x, colour) in enumerate(positions):
            image[40:70, x : x + 30] = texture + np.asarray(colour, dtype=np.uint8)
            confidence = 0.2 if index == 1 and frame == 5 else 0.95
            if not (index == 0 and frame == 15):
                boxes.append([float(x), 40.0, float(x + 30), 70.0, 2, confidence])
        if frame in keyframes:
            proposals[frame] = list(reversed(boxes)) if frame % 10 == 5 else boxes
        writer.write(image)
    writer.release()
    digest = sha256_file(video)
    registry = tmp_path / "registry.csv"
    with registry.open("w", newline="") as stream:
        output = csv.writer(stream)
        output.writerow(("sha256", "development_allowed"))
        output.writerow((digest, "true"))
    proposal_path = tmp_path / "proposals.json"
    proposal_path.write_text(json.dumps({"keyframes": keyframes, "proposals": proposals}))
    policy = AssistancePolicy.model_validate_json(Path("configs/impact_assistance.json").read_bytes())
    seeds = (
        ParticipantSeed(role="A", bbox=(40, 40, 70, 70), class_id=2),
        ParticipantSeed(role="B", bbox=(170, 40, 200, 70), class_id=2),
    )
    propagation = propagate_participants(video, "synthetic", digest, registry, proposal_path, 10, seeds, policy)
    cells = {(cell.role, cell.source_frame): cell for cell in propagation.cells}
    assert len(cells) == len(keyframes) * 2
    assert cells[("A", 0)].proposal_index == 0
    assert cells[("B", 0)].proposal_index == 1
    assert cells[("A", 20)].bbox == (60, 40, 90, 70)
    assert "detector_missing" in cells[("A", 15)].reasons
    assert "low_detection_confidence" in cells[("B", 5)].reasons
    assert sha256_file(video) == digest
    original = ImpactLabel(
        schema_version="1.0",
        clip_id="synthetic",
        split="real_dev",
        collision_type="rear-end",
        impact_frame=10,
        frame_rate=10,
        keyframes=keyframes,
        road_users=tuple(
            ImpactRoadUser(role=seed.role, boxes={frame: cells[(seed.role, frame)].bbox for frame in keyframes})
            for seed in seeds
        ),
        annotator="synthetic-pseudo-labels",
        status="draft",
        notes="Synthetic fixture, not real incident annotations.",
        source_video_sha256=digest,
    )
    checks = tuple(
        HumanCheck(
            role=seed.role,
            source_frame=10,
            bbox=seed.bbox,
            reviewer="Synthetic reviewer",
            checked_at=datetime.now(UTC).isoformat(),
        )
        for seed in seeds
    )
    partial = AssistedReview(
        schema_version="1.0", propagation=propagation, checks=checks, corrections=(), notes="Only anchor reviewed."
    )
    label = reviewed_label(partial, original, "Synthetic reviewer")
    assert label.status == "draft" and label.annotator == "assisted-pseudo-labels"
    destination = tmp_path / "synthetic.json"
    work = tmp_path / "review-work"
    saved = save_assisted_review(partial, original, "Synthetic reviewer", destination, work)
    assert saved.status == "draft"
    assert AssistedReview.model_validate_json((work / "assisted/synthetic/current.json").read_bytes()) == partial
    all_checks = tuple(
        HumanCheck(
            role=cell.role,
            source_frame=cell.source_frame,
            bbox=cell.bbox,
            reviewer="Synthetic reviewer",
            checked_at=datetime.now(UTC).isoformat(),
        )
        for cell in propagation.cells
    )
    complete = partial.model_copy(update={"checks": all_checks})
    assert save_assisted_review(complete, original, "Synthetic reviewer", destination, work).status == "verified"
    with pytest.raises(IncidentError, match="already has a verified annotation"):
        save_assisted_review(partial, original, "Synthetic reviewer", destination, work)


def test_assistance_refuses_sealed_footage_before_opening_video(tmp_path: Path) -> None:
    registry = tmp_path / "registry.csv"
    registry.write_text("sha256,development_allowed\n" + "0" * 64 + ",false\n")
    policy = AssistancePolicy.model_validate_json(Path("configs/impact_assistance.json").read_bytes())
    with pytest.raises(ValueError, match="sealed"):
        propagate_participants(
            tmp_path / "never-open.mp4", "sealed", "0" * 64, registry, tmp_path / "never-read.json", 0, (), policy
        )
