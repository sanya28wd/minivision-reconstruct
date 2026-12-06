"""Explicit OCR regions, immutable observations, and temporal evidence contracts."""

from typing import Literal, Self

from pydantic import Field, model_validator

from minivision_reconstruct.domain.errors import EvidenceError
from minivision_reconstruct.reconstruction.models import Artifact, ArtifactHash, require_identifier


FieldKind = Literal["timestamp", "route", "destination", "direction", "exit", "lane_instruction", "speed_limit"]
PixelBox = tuple[int, int, int, int]


class OcrError(EvidenceError):
    """OCR configuration, local engine, input integrity, or extraction failed."""


class OcrRegion(Artifact):
    region_id: str
    purpose: Literal["road_context", "timestamp", "speed_limit"]
    bounds: tuple[float, float, float, float]
    page_segmentation_mode: Literal[6, 7, 11, 12, 13]

    @model_validator(mode="after")
    def ordered_region(self) -> Self:
        require_identifier(self.region_id, "OCR region")
        x1, y1, x2, y2 = self.bounds
        if not 0 <= x1 < x2 <= 1 or not 0 <= y1 < y2 <= 1:
            raise ValueError("OCR bounds must be ordered fractions of the source width and height within [0, 1].")
        return self


class OcrConfig(Artifact):
    schema_version: Literal["1.0"]
    config_id: str
    executable: str = Field(min_length=1)
    languages: tuple[str, ...] = Field(min_length=1)
    sample_interval_seconds: float = Field(gt=0)
    resize_factor: float = Field(ge=1, le=4)
    minimum_confidence: float = Field(ge=0, le=1)
    minimum_support_frames: int = Field(ge=1)
    voting_window_seconds: float = Field(gt=0)
    timestamp_tolerance_seconds: float = Field(gt=0, le=5)
    timeout_seconds: float = Field(gt=0)
    regions: tuple[OcrRegion, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_regions(self) -> Self:
        if len({region.region_id for region in self.regions}) != len(self.regions):
            raise ValueError("OCR region IDs must be unique.")
        if any(not language.isascii() or not language.replace("_", "").isalnum() for language in self.languages):
            raise ValueError("OCR language names must be explicit Tesseract language identifiers.")
        return self


class OcrField(Artifact):
    kind: FieldKind
    value: str
    clock_seconds: float | None

    @model_validator(mode="after")
    def clock_value(self) -> Self:
        if self.kind == "timestamp" and (self.clock_seconds is None or not 0 <= self.clock_seconds < 86400):
            raise ValueError("A timestamp field requires seconds within the displayed 24-hour clock.")
        if self.kind != "timestamp" and self.clock_seconds is not None:
            raise ValueError("Only timestamp fields can carry clock seconds.")
        return self


class OcrReading(Artifact):
    reading_id: str
    view_id: str
    source_video_sha256: str
    source_frame: int = Field(ge=0)
    source_time: float = Field(ge=0)
    timestamp_source: str
    region_id: str
    bbox: PixelBox
    raw_text: str
    normalized_text: str
    confidence: float = Field(ge=0, le=1)
    fields: tuple[OcrField, ...]
    status: Literal["PROPOSED_BY_SYSTEM"]


class OcrAlternative(Artifact):
    value: str
    reading_ids: tuple[str, ...]
    source_frames: tuple[int, ...]
    source_times: tuple[float, ...]
    mean_confidence: float
    clock_offset_seconds: float | None


class OcrConsensus(Artifact):
    region_id: str
    field: FieldKind
    window: tuple[float, float]
    state: Literal["supported", "insufficient_support", "conflicting"]
    alternatives: tuple[OcrAlternative, ...]
    status: Literal["PROPOSED_BY_SYSTEM"]


class OcrManifest(Artifact):
    schema_version: Literal["1.0"]
    case_id: str
    run_id: str
    view_id: str
    source_video_sha256: str
    source_frame_count: int
    config_sha256: str
    engine_version: str
    pipeline_version: str
    implementation_hashes: dict[str, str]
    language_model_hashes: dict[str, str]
    sampled_frames: tuple[int, ...]
    reading_count: int
    created_at: str
    limitations: tuple[str, ...]
    artifacts: tuple[ArtifactHash, ...]
