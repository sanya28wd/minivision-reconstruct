"""Deterministic diagnostics; raw positions and identities are never repaired by this assessment."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path

from shapely.geometry import MultiPoint, Point, Polygon
from shapely.ops import unary_union

from minivision_reconstruct.domain.models import CalibrationDocument
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.reconstruction.models import Observation, ReconstructionError
from minivision_reconstruct.reconstruction.quality_models import (
    CalibrationReview, ObservationQuality, QualityIssue, QualityPolicy, QualityReport, TrackQuality,
)


def pilot_policy() -> QualityPolicy:
    """Conservative engineering targets; deployment acceptance must independently approve these targets."""
    return QualityPolicy(
        version="pilot-1", maximum_calibration_error_m=0.5, minimum_validation_points=3,
        minimum_track_observations=8, minimum_detection_confidence=0.35,
        maximum_box_displacement_ratio=1.0, maximum_flagged_observation_fraction=0.1,
    )


def calibration_review(path: Path, calibration: CalibrationDocument) -> CalibrationReview | None:
    review_path = path.parent / "quality_review.json"
    if not review_path.exists():
        return None
    review = CalibrationReview.model_validate_json(review_path.read_bytes())
    if review.calibration_sha256 != sha256_file(path) or review.source_video_sha256 != calibration.source_video_sha256:
        raise ReconstructionError("Calibration quality review does not match the selected calibration and original video.")
    if not review.reference.strip() or not review.reviewer.strip():
        raise ReconstructionError("Calibration review requires a measurement reference and named reviewer.")
    return review


def box_displacement(before: Observation, after: Observation) -> float:
    """Adjacent image-space box displacement normalized by box diagonal; no speed estimate."""
    if before.bbox is None or after.bbox is None:
        raise ReconstructionError("Box displacement requires two available observations.")
    a, b = before.bbox, after.bbox
    diagonal = max(math.hypot(a[2] - a[0], a[3] - a[1]), 1.0)
    return math.hypot((b[0] + b[2] - a[0] - a[2]) / 2, b[3] - a[3]) / diagonal


def assess_reconstruction(
    calibration: CalibrationDocument, calibration_path: Path, observations: tuple[Observation, ...], policy: QualityPolicy
) -> QualityReport:
    review = calibration_review(calibration_path, calibration)
    issues: list[QualityIssue] = []
    def block(code: str, message: str) -> None:
        issues.append(QualityIssue(code=code, severity="blocker", message=message))
    factor = 0.3048 if calibration.world_unit == "ft" else 1.0
    error_m = calibration.validation_max_error * factor if calibration.mode == "metric" else None
    if review is None:
        block("calibration_unreviewed", "Record the measurement source, camera, lens and road-geometry review.")
    else:
        if not review.fixed_camera or not review.planar_road or review.lens_review == "unreviewed":
            block("camera_geometry_unverified", "Verify a fixed camera, planar road and lens correction before using road-plane measurements.")
        if not review.geometry_reviewed:
            block("road_geometry_unreviewed", "Inspect the complete road surface, including relevant turns and intersections.")
    scale_verified = review is not None and review.scale_basis == "measured" and calibration.mode == "metric" and review.fixed_camera and review.planar_road and review.lens_review != "unreviewed" and calibration.validation_passed and error_m is not None and error_m <= policy.maximum_calibration_error_m
    if not scale_verified:
        block("scale_unverified", "Metric scale is unverified. Assumed lane widths cannot establish measured dimensions.")
    if error_m is None or error_m > policy.maximum_calibration_error_m:
        block("calibration_error", f"Maximum held-out error must be at most {policy.maximum_calibration_error_m:g} m for this pilot policy.")
    validation = MultiPoint([(p.image_x, p.image_y) for p in calibration.validation_points]).convex_hull
    world_validation = MultiPoint([(p.world_x, p.world_y) for p in calibration.validation_points]).convex_hull
    if len(calibration.validation_points) < policy.minimum_validation_points or validation.area <= 0 or world_validation.area <= 0:
        block("validation_coverage", "Use at least three independent validation points spread across both road dimensions.")
    surfaces = [Polygon(f.world_points) for f in calibration.features if f.kind == "road_surface"]
    zones = [Polygon(f.world_points) for f in calibration.features if f.kind == "validity_zone"]
    if not surfaces:
        block("road_surface_missing", "Annotate the complete road surface; lane polygons alone do not establish scene coverage.")
    if len(zones) != 1:
        block("validity_area_missing", "Define exactly one validated projection area and keep measurement claims inside it.")
    for polygon in (*surfaces, *zones):
        if not polygon.is_valid or polygon.area <= 0:
            raise ReconstructionError("Road surface and validity polygons must be non-intersecting and have positive area.")
    if len(zones) == 1:
        image_zone = next(f.image_points for f in calibration.features if f.kind == "validity_zone")
        sampled_hull = MultiPoint([(p.image_x, p.image_y) for p in (*calibration.control_points, *calibration.validation_points)]).convex_hull
        if not sampled_hull.buffer(1.0).covers(Polygon(image_zone)):
            block("projection_extrapolation", "The validated projection area extends beyond the control and validation point coverage.")
        denominators = [calibration.homography[2][0] * x + calibration.homography[2][1] * y + calibration.homography[2][2] for x, y in image_zone]
        if min(denominators) <= 0 <= max(denominators) or min(abs(v) for v in denominators) < 1e-8:
            block("projection_horizon", "The projection area crosses an unstable homography horizon. Recalibrate a smaller region.")
    road = unary_union(surfaces)
    grouped: dict[int, list[Observation]] = defaultdict(list)
    for item in observations:
        grouped[item.track_id].append(item)
    flags: list[ObservationQuality] = []
    tracks: list[TrackQuality] = []
    outside_area = 0
    outside_road = 0
    located = sum(item.position is not None for item in observations)
    for track_id, records in sorted(grouped.items()):
        ordered = sorted(records, key=lambda item: item.source_frame)
        available = sum(item.position is not None for item in ordered)
        short = available < policy.minimum_track_observations
        low = 0
        jumps = 0
        gaps = 0
        previous: Observation | None = None
        for item in ordered:
            current: list[str] = []
            if item.position is not None:
                point = Point(item.position[0] / factor, item.position[1] / factor)
                if len(zones) != 1:
                    current.append("validity_area_unassessed")
                elif not zones[0].covers(point):
                    current.append("outside_validity_area")
                    outside_area += 1
                if not surfaces:
                    current.append("road_surface_unassessed")
                elif not road.covers(point):
                    current.append("outside_mapped_road")
                    outside_road += 1
                if item.detection_confidence is not None and item.detection_confidence < policy.minimum_detection_confidence:
                    current.append("low_detection_confidence")
                    low += 1
                if short:
                    current.append("short_track")
                if previous is not None:
                    if previous.position is None or item.source_frame != previous.source_frame + 1:
                        gaps += 1
                    elif box_displacement(previous, item) > policy.maximum_box_displacement_ratio:
                        current.append("abrupt_box_change")
                        jumps += 1
            if current:
                flags.append(ObservationQuality(source_frame=item.source_frame, track_id=track_id, flags=tuple(current)))
            previous = item
        tracks.append(TrackQuality(
            track_id=track_id, first_frame=ordered[0].source_frame, last_frame=ordered[-1].source_frame,
            observations=available, unavailable=len(ordered) - available, gap_count=gaps,
            low_confidence=low, abrupt_box_changes=jumps, short_track=short,
        ))
    if located == 0 or len(flags) / max(located, 1) > policy.maximum_flagged_observation_fraction:
        block("tracking_review_required", "Too many observations are flagged for this pilot policy. Inspect source boxes, identities, gaps and mapped coverage.")
    issues.append(QualityIssue(code="identity_not_benchmarked", severity="warning", message="Track IDs are not verified vehicle identities. Evaluate labelled clips before release."))
    policy_bytes = json.dumps(policy.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
    return QualityReport(
        schema_version="1.0", source_video_sha256=calibration.source_video_sha256,
        calibration_sha256=sha256_file(calibration_path), policy_fingerprint=hashlib.sha256(policy_bytes).hexdigest(), policy=policy,
        scale_verified=scale_verified, ready_for_review=not any(i.severity == "blocker" for i in issues),
        validation_max_error_m=error_m, located_observations=located, flagged_observations=len(flags),
        outside_validity_area=outside_area, outside_mapped_road=outside_road,
        issues=tuple(issues), observation_flags=tuple(flags), tracks=tuple(tracks),
    )
