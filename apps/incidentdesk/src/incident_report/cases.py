"""Session-owned cases coordinate independent analysis and immutable reconstruction revisions."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, field_validator

from incident_report.case_ocr import CaseOcr
from incident_report.case_quality import CaseQuality
from incident_report.domain import ReportView


class CaseStage(StrEnum):
    TRACKING = "tracking"
    REVIEW = "review"
    CALIBRATING = "calibrating"
    BUILDING = "building"
    READY = "ready"
    PACKAGE_PENDING = "package_pending"
    STALE = "stale"
    FAILED = "failed"


class CaseConflict(ValueError):
    """The case changed or has an operation in progress; refresh before submitting."""


class CaseMissing(LookupError):
    """The case does not belong to this access link."""


class PipelineResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tracking_run: str | None = None
    calibration_revision: str | None = None
    reconstruction_run: str | None = None
    movement_run: str | None = None
    incident_run: str | None = None
    bundle: str | None = None
    import_id: str | None = None
    review_revision: str = "initial"
    scene_revision: str = "initial"
    marker_revision: str = "initial"
    review_decisions: tuple[dict[str, Any], ...] = ()
    coordinate_unit: str | None = None
    source_frames: tuple[dict[str, Any], ...] = ()
    track_count: int = 0
    frame_count: int = 0
    width: int = 0
    height: int = 0
    duration_seconds: float | None = None
    events: tuple[dict[str, Any], ...] = ()
    assessments: tuple[dict[str, Any], ...] = ()
    observations: tuple[dict[str, Any], ...] = ()
    calibration: dict[str, Any] | None = None
    calibration_review: dict[str, Any] | None = None
    quality: CaseQuality | None = None
    ocr: CaseOcr | None = None
    crash_window: dict[str, Any] | None = None
    camera_profile: dict[str, Any] | None = None
    crash_alert: dict[str, Any] | None = None


class CaseRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    case_id: uuid.UUID
    link_id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    source_view: ReportView
    report_run_id: uuid.UUID
    stage: CaseStage
    revision: int
    operation_id: uuid.UUID | None
    error: str | None
    result: PipelineResult

    @field_validator("created_at", "updated_at")
    @classmethod
    def utc_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @property
    def producer_id(self) -> str:
        return f"case-{self.case_id.hex}"

    @property
    def busy(self) -> bool:
        return self.operation_id is not None


def canonical_snapshot(snapshot: dict[str, Any]) -> bytes:
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


class CaseStore:
    """PostgreSQL connector with link ownership and optimistic revision checks on every mutation."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def create(
        self, case_id: uuid.UUID, link_id: uuid.UUID, title: str, source: ReportView, report_id: uuid.UUID
    ) -> CaseRecord:
        with psycopg.connect(self.database_url) as conn:
            link = conn.execute("SELECT link_id FROM share_links WHERE link_id=%s FOR SHARE", (link_id,)).fetchone()
            if link is None:
                raise CaseMissing("The access link no longer exists. Open a current workspace link.")
            conn.execute(
                "INSERT INTO workspace_cases(case_id,link_id,title,source_view,report_run_id,stage) VALUES(%s,%s,%s,%s,%s,%s)",
                (case_id, link_id, title, Jsonb(source.model_dump(mode="json")), report_id, CaseStage.REVIEW),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,0,%s,%s)",
                (case_id, CaseStage.REVIEW, "intake", "Original video stored and fingerprinted."),
            )
        return self.get(case_id, link_id)

    def get(self, case_id: uuid.UUID, link_id: uuid.UUID) -> CaseRecord:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT * FROM workspace_cases WHERE case_id=%s AND link_id=%s", (case_id, link_id)
            ).fetchone()
        if row is None:
            raise CaseMissing("Case not found for this access link.")
        return CaseRecord.model_validate(row)

    def list(self, link_id: uuid.UUID) -> tuple[CaseRecord, ...]:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT * FROM workspace_cases WHERE link_id=%s ORDER BY created_at DESC LIMIT 100", (link_id,)
            ).fetchall()
        return tuple(CaseRecord.model_validate(row) for row in rows)

    def begin(self, case: CaseRecord, stage: CaseStage, actor: str, detail: str) -> uuid.UUID:
        operation = uuid.uuid4()
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "UPDATE workspace_cases SET stage=%s,operation_id=%s,error=NULL,updated_at=now() WHERE case_id=%s AND link_id=%s AND revision=%s AND operation_id IS NULL RETURNING case_id",
                (stage, operation, case.case_id, case.link_id, case.revision),
            ).fetchone()
            if row is None:
                raise CaseConflict("This case changed or is already processing. Refresh before continuing.")
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,%s,%s,%s)",
                (case.case_id, stage, case.revision, actor, detail),
            )
        return operation

    def finish(
        self, case_id: uuid.UUID, operation: uuid.UUID, stage: CaseStage, result: PipelineResult, error: str | None
    ) -> None:
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "UPDATE workspace_cases SET stage=%s,result=%s,error=%s,operation_id=NULL,revision=revision+1,updated_at=now() WHERE case_id=%s AND operation_id=%s RETURNING revision",
                (stage, Jsonb(result.model_dump(mode="json")), error, case_id, operation),
            ).fetchone()
            if row is None:
                raise CaseConflict("Operation completion no longer belongs to this case. Inspect case history.")
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,%s,'pipeline',%s)",
                (case_id, stage, row[0], error or "Operation completed; source revisions preserved."),
            )

    def history(self, case: CaseRecord) -> tuple[dict[str, Any], ...]:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT * FROM workspace_case_history WHERE case_id=%s ORDER BY event_id DESC LIMIT 50", (case.case_id,)
            ).fetchall()
        return tuple({**row, "created_at": row["created_at"].astimezone(UTC)} for row in rows)

    def approvals(self, case: CaseRecord) -> tuple[dict[str, Any], ...]:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT * FROM workspace_case_approvals WHERE case_id=%s ORDER BY version DESC", (case.case_id,)
            ).fetchall()
        return tuple({**row, "created_at": row["created_at"].astimezone(UTC)} for row in rows)

    def approve(self, case: CaseRecord, snapshot: dict[str, Any], reviewer: str) -> int:
        if (
            case.result.quality is None
            or not case.result.quality.review_allowed
            or case.result.quality.source_video_sha256 != case.source_view.sha256
            or case.result.import_id is None
        ):
            raise CaseConflict(
                "Approval is blocked until the selected evidence passes calibration, geometry and tracking quality checks."
            )
        if case.stage is not CaseStage.READY or case.busy or not reviewer.strip():
            raise CaseConflict("Complete the current reconstruction and enter a reviewer before approval.")
        with psycopg.connect(self.database_url) as conn:
            current = conn.execute(
                "SELECT revision,operation_id FROM workspace_cases WHERE case_id=%s FOR UPDATE", (case.case_id,)
            ).fetchone()
            if current is None or current[0] != case.revision or current[1] is not None:
                raise CaseConflict("The case changed. Review the latest evidence before approval.")
            version = conn.execute(
                "SELECT coalesce(max(version),0)+1 FROM workspace_case_approvals WHERE case_id=%s", (case.case_id,)
            ).fetchone()
            if version is None:
                raise CaseConflict("Could not allocate a report version.")
            number = int(version[0])
            if snapshot.get("report_version") != number:
                raise CaseConflict("Another report version was approved. Refresh before approving again.")
            conn.execute(
                "INSERT INTO workspace_case_approvals(case_id,version,snapshot,snapshot_sha256) VALUES(%s,%s,%s,%s)",
                (case.case_id, number, Jsonb(snapshot), hashlib.sha256(canonical_snapshot(snapshot)).hexdigest()),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,'approved',%s,%s,%s)",
                (case.case_id, case.revision, reviewer.strip(), f"Approved evidence report version {number}."),
            )
        return number
