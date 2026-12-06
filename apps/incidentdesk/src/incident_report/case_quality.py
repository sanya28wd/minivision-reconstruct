"""Consumer-side quality contract; only hash-verified producer artifacts can satisfy the review gate."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class QualityRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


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


class CaseQuality(QualityRecord):
    schema_version: Literal["1.0"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    calibration_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy: QualityPolicy
    scale_verified: bool
    ready_for_review: bool
    validation_max_error_m: float | None
    located_observations: int = Field(ge=0)
    flagged_observations: int = Field(ge=0)
    outside_validity_area: int = Field(ge=0)
    outside_mapped_road: int = Field(ge=0)
    issues: tuple[QualityIssue, ...]
    observation_flags: tuple[ObservationQuality, ...]
    tracks: tuple[TrackQuality, ...]

    @property
    def review_allowed(self) -> bool:
        return (
            self.ready_for_review
            and self.scale_verified
            and self.validation_max_error_m is not None
            and self.validation_max_error_m <= self.policy.maximum_calibration_error_m
            and self.located_observations > 0
            and self.flagged_observations / self.located_observations
            <= self.policy.maximum_flagged_observation_fraction
            and not any(i.severity == "blocker" for i in self.issues)
        )
