"""Source-bound case descriptions retain user corrections beside unchanged detector proposals."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from incident_report.cases import CaseRecord, canonical_snapshot


class IncidentDescription(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    kind: Literal["incident_description"]
    incident_type: Literal["collision", "near_miss", "uncertain"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_frame: int = Field(ge=0)
    source_time: float = Field(ge=0)
    tracking_run: str
    track_ids: tuple[int, ...] = Field(min_length=1)
    producer_event_id: str
    producer_event_type: Literal["collision_candidate", "near_miss_candidate", "single_vehicle_candidate"]
    producer_event_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reported_by: str = Field(min_length=1, max_length=120)
    evidence_basis: Literal["user_report_with_ai_frame_link"]
    independently_verified: Literal[False]
    note: str = Field(min_length=1, max_length=2000)
    recorded_at: datetime

    @property
    def label(self) -> str:
        return {
            "collision": "Collision reported",
            "near_miss": "Near miss reported",
            "uncertain": "Incident type unresolved",
        }[self.incident_type]


def incident_description(case: CaseRecord) -> IncidentDescription | None:
    """A reported incident type remains a source-attributed observation, never officer fault approval."""
    rows = tuple(row for row in case.result.observations if row.get("kind") == "incident_description")
    if not rows:
        return None
    description = IncidentDescription.model_validate(rows[-1])
    if description.source_video_sha256 != case.source_view.sha256:
        raise ValueError("The incident description belongs to a different original recording.")
    if not 0 <= description.source_frame < case.result.frame_count:
        raise ValueError("The incident description cites a frame outside this recording.")
    if case.source_view.duration_seconds is not None and description.source_time > case.source_view.duration_seconds:
        raise ValueError("The incident description cites a time outside this recording.")
    current = next((row for row in case.result.events if row.get("event_id") == description.producer_event_id), None)
    if (
        current is not None
        and hashlib.sha256(canonical_snapshot(current)).hexdigest() != description.producer_event_sha256
    ):
        raise ValueError("The detector proposal differs from the source retained with this incident description.")
    return description


def incident_description_record(case: CaseRecord, description: IncidentDescription) -> dict[str, Any]:
    """Validate a new description against its selected source, tracks and unchanged proposal before saving."""
    proposal = next((row for row in case.result.events if row.get("event_id") == description.producer_event_id), None)
    if proposal is None or case.result.tracking_run != description.tracking_run:
        raise ValueError("Select an existing detector proposal and its tracking run for the correction.")
    if (
        set(proposal["track_ids"]) != set(description.track_ids)
        or proposal["event_type"] != description.producer_event_type
    ):
        raise ValueError("The reported participants or original detector type do not match the retained proposal.")
    proposed = case.model_copy(
        update={
            "result": case.result.model_copy(
                update={"observations": (*case.result.observations, description.model_dump(mode="json"))}
            )
        }
    )
    incident_description(proposed)
    return description.model_dump(mode="json")
