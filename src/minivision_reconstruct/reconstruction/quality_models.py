"""Versioned quality artifacts keep measurement provenance separate from visual styling."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class QualityRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class CalibrationReview(QualityRecord):
    schema_version: Literal["1.0"]
    calibration_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    scale_basis: Literal["measured", "assumed", "relative"]
    reference: str = Field(min_length=1, max_length=2000)
    fixed_camera: bool
    planar_road: bool
    geometry_reviewed: bool
    lens_review: Literal["corrected", "negligible", "unreviewed"]
    reviewer: str = Field(min_length=1, max_length=120)
    operation_id: str


class QualityPolicy(QualityRecord):
    version: Literal["pilot-1"]
    maximum_calibration_error_m: float = Field(gt=0)
    minimum_validation_points: int = Field(ge=3)
    minimum_track_observations: int = Field(ge=2)
    minimum_detection_confidence: float = Field(ge=0, le=1)
    maximum_box_displacement_ratio: float = Field(gt=0)
    maximum_flagged_observation_fraction: float = Field(ge=0, le=1)


class QualityIssue(QualityRecord):
    code: str
    severity: Literal["blocker", "warning"]
    message: str


class ObservationQuality(QualityRecord):
    source_frame: int = Field(ge=0)
    track_id: int = Field(ge=1)
    flags: tuple[str, ...]


class TrackQuality(QualityRecord):
    track_id: int
    first_frame: int
    last_frame: int
    observations: int
    unavailable: int
    gap_count: int
    low_confidence: int
    abrupt_box_changes: int
    short_track: bool


class QualityReport(QualityRecord):
    schema_version: Literal["1.0"]
    source_video_sha256: str
    calibration_sha256: str
    policy_fingerprint: str
    policy: QualityPolicy
    scale_verified: bool
    ready_for_review: bool
    validation_max_error_m: float | None
    located_observations: int
    flagged_observations: int
    outside_validity_area: int
    outside_mapped_road: int
    issues: tuple[QualityIssue, ...]
    observation_flags: tuple[ObservationQuality, ...]
    tracks: tuple[TrackQuality, ...]
