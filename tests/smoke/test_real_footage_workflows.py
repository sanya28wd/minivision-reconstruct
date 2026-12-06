"""Synthetic video integration for appearance links, image-scale invariance and label matching."""

from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest

from minivision_reconstruct.domain.models import FrameRate, TrackRecord
from minivision_reconstruct.calibration import save_calibration_revision
from minivision_reconstruct.incident.image_pipeline import analyze_image_incident
from minivision_reconstruct.incident.image_space import ImageIncidentConfig, propose_image_incidents
from minivision_reconstruct.incident.impact_labels import ImpactLabel, ImpactRoadUser, track_continuity
from minivision_reconstruct.incident.models import IncidentError
from minivision_reconstruct.incident.pipeline import analyze_incident
from minivision_reconstruct.movement.pipeline import analyze_movement
from minivision_reconstruct.perception.fragments import (
    FragmentConfig,
    apply_fragment_links,
    endpoint_appearance,
    propose_fragment_links,
)
from minivision_reconstruct.perception.real_evaluation import track_observations
from minivision_reconstruct.perception.tracking_workflow import _load_case_manifest, _frame_rate
from minivision_reconstruct.reconstruction.demo import create_controlled_demo
from minivision_reconstruct.reconstruction.pipeline import (
    load_calibration,
    prepare_reconstruction,
    reviewed_track_input,
)
from minivision_reconstruct.video.reader import read_frame_at


def test_real_colour_crops_link_fragments_and_preserve_missing_source_frames(tmp_path: Path) -> None:
    video = tmp_path / "coloured-road-users.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 80))
    records: list[TrackRecord] = []
    for frame in range(8):
        image = np.full((80, 160, 3), 255, dtype=np.uint8)
        for identity, x, colour in ((1, 20, (0, 0, 230)), (2, 100, (230, 0, 0))):
            visible = frame not in (3, 4)
            if visible:
                cv2.rectangle(image, (x, 20), (x + 20, 50), colour, -1)
            track = identity if frame < 5 else identity + 2
            records.append(
                TrackRecord(
                    "synthetic",
                    "baseline",
                    frame,
                    frame / 10,
                    track,
                    2,
                    "car",
                    0.95 if visible else None,
                    float(x) if visible else None,
                    20.0 if visible else None,
                    float(x + 20) if visible else None,
                    50.0 if visible else None,
                    "observed" if visible else "lost",
                    frame + 1,
                    0 if visible else frame - 2,
                    "1.0",
                )
            )
        writer.write(image)
    writer.release()
    original = tuple(records)
    config = FragmentConfig.model_validate_json(Path("configs/fragment_linking.json").read_bytes())
    links = propose_fragment_links(original, endpoint_appearance(video, original, FrameRate(10, 1)), config)
    assert {(link.previous_track_id, link.following_track_id) for link in links} == {(1, 3), (2, 4)}
    linked = apply_fragment_links(original, links, "linked", 5)
    assert {record.track_id for record in linked} == {1, 2}
    assert sum(record.state in {"observed", "recovered"} for record in linked) == 12
    assert all(record.state == "interpolated" for record in linked if record.frame_number in (3, 4))
    assert tuple(records) == original and all(record.run_id == "baseline" for record in original)


def test_image_thresholds_scale_with_source_boxes_and_do_not_upgrade_overlap_to_collision() -> None:
    config = ImageIncidentConfig.model_validate_json(Path("configs/incident_image.json").read_bytes())
    records = tuple(
        TrackRecord(
            "synthetic",
            "tracks",
            frame,
            frame / 10,
            identity,
            2,
            "car",
            0.95,
            x,
            20.0,
            x + 20,
            50.0,
            "observed",
            frame + 1,
            0,
            "1.0",
        )
        for frame in range(30)
        for identity, x in ((1, float(10 + min(frame, 10) * 3)), (2, float(110 - min(frame, 10) * 3)))
    )
    observations = track_observations(records)
    events = propose_image_incidents(observations, "synthetic", (160, 80), config)
    assert events and all(event.event_type == "near_miss_candidate" for event in events)
    doubled = tuple(
        replace(
            record,
            bbox_x1=record.bbox_x1 * 2,
            bbox_y1=record.bbox_y1 * 2,
            bbox_x2=record.bbox_x2 * 2,
            bbox_y2=record.bbox_y2 * 2,
        )
        for record in records
    )
    larger = propose_image_incidents(track_observations(doubled), "synthetic", (320, 160), config)
    assert [(event.peak_frame, event.location, event.event_type) for event in larger] == [
        (event.peak_frame, event.location, event.event_type) for event in events
    ]
    assert all(event.predicted_collision_type == "unknown" for event in events)


def test_impact_matching_cannot_reuse_one_track_for_both_road_users() -> None:
    label = ImpactLabel(
        schema_version="1.0",
        clip_id="synthetic",
        split="real_dev",
        collision_type="rear-end",
        impact_frame=10,
        frame_rate=10,
        keyframes=(9, 10, 11),
        road_users=(
            ImpactRoadUser(role="A", boxes={frame: (0, 0, 10, 10) for frame in (9, 10, 11)}),
            ImpactRoadUser(role="B", boxes={frame: (1, 0, 11, 10) for frame in (9, 10, 11)}),
        ),
        annotator="Synthetic fixture",
        status="verified",
        notes="Synthetic matching check, not real ground truth.",
        source_video_sha256="0" * 64,
    )
    result = track_continuity(label, {1: {frame: (0, 0, 10, 10) for frame in (9, 10, 11)}}, 0.3)
    assert sum(user["same_id_through_impact"] for user in result.values()) == 1
    with pytest.raises(IncidentError, match="human-verified"):
        track_continuity(label.model_copy(update={"status": "draft"}), {}, 0.3)


def test_non_metric_pipeline_uses_image_thresholds_and_retains_review_contract(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    demo = create_controlled_demo(cases, "relative-incident", 2, 4, "ffmpeg", "ffprobe")
    case = cases / demo.case_id
    evidence = _load_case_manifest(case, demo.case_id)
    calibration = load_calibration(
        case / "analysis/calibration" / demo.calibration_revision / "calibration.json", evidence, case
    )
    relative = replace(calibration, mode="non_metric", world_unit="relative_units")
    source_frame = read_frame_at(cases / evidence.preserved_relative_path, _frame_rate(evidence), 0)
    revision = save_calibration_revision(case, relative, source_frame.image)
    inputs = reviewed_track_input(cases, demo.case_id, demo.tracking_run, demo.review_revision)
    reconstruction = prepare_reconstruction(
        cases, demo.case_id, inputs, revision / "calibration.json", "relative-reconstruction", "ffmpeg"
    )
    movement = analyze_movement(
        cases, demo.case_id, reconstruction.name, Path("configs/movement.json"), "relative-movement"
    )
    with pytest.raises(IncidentError, match="Metric incident thresholds"):
        analyze_incident(cases, demo.case_id, movement.name, Path("configs/incident.json"), "invalid-metric-run")
    result = analyze_image_incident(
        cases, demo.case_id, movement.name, Path("configs/incident_image.json"), "relative-image-run"
    )
    assert (result / "image_proposals.json").is_file()
    assert '"unit": "relative_units"' in (result / "manifest.json").read_text()
