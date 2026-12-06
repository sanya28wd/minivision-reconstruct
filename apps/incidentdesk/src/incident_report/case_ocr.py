"""Consumer-side OCR summary contract; raw producer evidence crosses the file boundary only."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OcrAlternative(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    value: str
    reading_ids: tuple[str, ...]
    source_frames: tuple[int, ...]
    source_times: tuple[float, ...]
    mean_confidence: float = Field(ge=0, le=1)
    clock_offset_seconds: float | None


class OcrContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    region_id: str
    field: Literal["timestamp", "route", "destination", "direction", "exit", "lane_instruction", "speed_limit"]
    window: tuple[float, float]
    state: Literal["supported", "insufficient_support", "conflicting"]
    alternatives: tuple[OcrAlternative, ...]
    status: Literal["PROPOSED_BY_SYSTEM"]


class CaseOcr(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    run_id: str
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    view_id: str
    context: tuple[OcrContext, ...]
