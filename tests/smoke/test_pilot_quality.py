"""Real calibration/projection quality checks and identity benchmark behavior on explicit synthetic data."""

from dataclasses import replace
from pathlib import Path
import json

import cv2
import numpy as np
import pytest

from minivision_reconstruct.calibration import build_calibration, parse_correspondence_rows, parse_road_feature, save_assessed_calibration
from minivision_reconstruct.domain.errors import CalibrationError
from minivision_reconstruct.domain.models import TrackRecord
from minivision_reconstruct.perception.benchmark import TrackingTruth, TruthBox, tracking_metrics
from minivision_reconstruct.reconstruction.demo import create_controlled_demo
from minivision_reconstruct.reconstruction.pipeline import load_calibration
from minivision_reconstruct.reconstruction.quality import assess_reconstruction, pilot_policy
from minivision_reconstruct.reconstruction.quality_models import CalibrationReview
from minivision_reconstruct.reconstruction.storage import load_bundle
from minivision_reconstruct.domain.models import EvidenceManifest


def test_measured_geometry_review_is_source_bound_and_flags_remain_separate(tmp_path: Path) -> None:
    demo = create_controlled_demo(tmp_path / "cases","quality-synthetic",2,4,"ffmpeg","ffprobe")
    case = tmp_path / "cases" / demo.case_id
    evidence = EvidenceManifest(**json.loads((case / "metadata/evidence_manifest.json").read_bytes()))
    original = load_calibration(case / "analysis/calibration" / demo.calibration_revision / "calibration.json",evidence,case)
    bundle = load_bundle(demo.reconstruction_directory,"initial","initial")
    assert bundle.quality is not None and not bundle.quality.ready_for_review
    inverse = np.linalg.inv(np.asarray(original.homography))
    values = cv2.perspectiveTransform(np.asarray([[(10.0,10.0),(45.0,15.0),(30.0,45.0)]],dtype=np.float64),inverse)[0]
    validation = parse_correspondence_rows("\n".join(f"{pixel[0]},{pixel[1]},{world[0]},{world[1]}" for pixel,world in zip(values,((10,10),(45,15),(30,45)),strict=True)),"validation")
    points = "80,450\n560,450\n430,70\n210,70"
    features = (parse_road_feature("road","Known synthetic road surface","road_surface",points),parse_road_feature("valid","Known synthetic projection area","validity_zone",points))
    calibration = build_calibration(demo.case_id,evidence.preserved_sha256,640,480,"metric","m",original.control_points,validation,0.01,features)
    capture = cv2.VideoCapture(str(tmp_path / "cases" / evidence.preserved_relative_path))
    try:
        success,image = capture.read()
        assert success
    finally:
        capture.release()
    review = CalibrationReview(schema_version="1.0",calibration_sha256="0"*64,source_video_sha256=evidence.preserved_sha256,scale_basis="measured",reference="Known coordinates in a controlled synthetic fixture; no real-CCTV accuracy claim.",fixed_camera=True,planar_road=True,geometry_reviewed=True,lens_review="negligible",reviewer="Synthetic fixture reviewer",operation_id="synthetic-job")
    saved = save_assessed_calibration(case,calibration,image,review,"revision-job-synthetic")
    assert save_assessed_calibration(case,calibration,image,review,"revision-job-synthetic") == saved
    assessment = assess_reconstruction(calibration,saved / "calibration.json",bundle.observations,pilot_policy())
    assert assessment.scale_verified and assessment.ready_for_review
    first = next(row for row in bundle.observations if row.position is not None)
    changed = first.model_copy(update={"position":(100.0,100.0),"detection_confidence":0.1})
    flags = assess_reconstruction(calibration,saved / "calibration.json",(changed,),pilot_policy())
    assert not flags.ready_for_review
    assert {"outside_validity_area","outside_mapped_road","low_detection_confidence"} <= set(flags.observation_flags[0].flags)
    assert first.position != changed.position
    with pytest.raises(CalibrationError,match="does not match"):
        save_assessed_calibration(case,calibration,image,review.model_copy(update={"reference":"Different request"}),"revision-job-synthetic")


def test_fitting_points_cannot_be_reused_as_independent_validation() -> None:
    controls = parse_correspondence_rows("0,0,0,0\n100,0,10,0\n100,100,10,10\n0,100,0,10","control")
    with pytest.raises(CalibrationError,match="independent"):
        build_calibration("synthetic","a"*64,120,120,"metric","m",controls,(replace(controls[0],role="validation"),),1.0,())


def test_identity_benchmark_counts_switches_misses_and_fragmentation() -> None:
    truth = TrackingTruth(format="minivision.tracking-truth/1",source_video_sha256="a"*64,split="synthetic",annotator="Synthetic test",labelled_frames=(0,1,2,3),boxes=tuple(TruthBox(source_frame=frame,identity="A",class_name="car",bbox=(10,10,20,20)) for frame in range(4)))
    records = tuple(TrackRecord(case_id="synthetic",run_id="run",frame_number=frame,timestamp_seconds=frame / 25,track_id=identity,class_id=2,class_name="car",confidence=0.9,bbox_x1=10,bbox_y1=10,bbox_x2=20,bbox_y2=20,state="observed",track_age_frames=frame+1,gap_length_frames=0,schema_version="1.0") for frame,identity in ((0,1),(1,2),(3,2)))
    metrics = tracking_metrics(truth,records,0.5)
    assert metrics["identity_switches"] == 1 and metrics["fragmentations"] == 1
    assert metrics["false_negatives"] == 1 and metrics["recall"] == 0.75
