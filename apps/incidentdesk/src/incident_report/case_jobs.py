"""PostgreSQL job queue: atomic case reservation, leases, fencing and visible recovery state."""

from __future__ import annotations

import os
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from incident_report.cases import CaseConflict, CaseRecord, CaseStage, PipelineResult

Operation = Literal["track", "calibrate", "build", "review", "analyse", "crash_window", "camera_profile", "crash_alert"]
STAGES: dict[str, CaseStage] = {
    "track": CaseStage.TRACKING,
    "calibrate": CaseStage.CALIBRATING,
    "build": CaseStage.BUILDING,
    "review": CaseStage.BUILDING,
    "crash_window": CaseStage.BUILDING,
    "camera_profile": CaseStage.CALIBRATING,
    "crash_alert": CaseStage.BUILDING,
}
# Operations that add evidence without replacing the case's reviewed state: the case returns to its previous stage.
KEEPS_STAGE = frozenset({"crash_window", "camera_profile", "crash_alert"})


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobLeaseLost(RuntimeError):
    """A superseded worker cannot publish results or change the case."""


class JobCancelled(RuntimeError):
    """The reviewer cancelled an operation before it could publish."""


class CaseJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    job_id: uuid.UUID
    case_id: uuid.UUID
    operation: Operation
    status: JobStatus
    case_snapshot: CaseRecord
    parameters: dict[str, Any]
    lease_owner: uuid.UUID | None
    lease_until: datetime | None
    attempts: int
    phase: str
    cancel_requested: bool
    error: str | None
    finished_revision: int | None
    output: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


class JobQueue:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def enqueue(
        self, case: CaseRecord, operation: Operation, parameters: dict[str, Any], actor: str, reason: str
    ) -> uuid.UUID:
        job_id = uuid.uuid4()
        with psycopg.connect(self.database_url) as conn:
            if operation == "analyse":
                conn.execute("SELECT case_id FROM workspace_cases WHERE case_id=%s FOR UPDATE", (case.case_id,))
                active = conn.execute(
                    "SELECT job_id FROM workspace_case_jobs WHERE case_id=%s AND operation='analyse' AND status IN ('queued','running')",
                    (case.case_id,),
                ).fetchone()
                if active is not None:
                    raise CaseConflict("Video analysis is already queued or running for this case.")
            if operation != "analyse":
                row = conn.execute(
                    "UPDATE workspace_cases SET stage=%s,operation_id=%s,error=NULL,updated_at=now() WHERE case_id=%s AND link_id=%s AND revision=%s AND operation_id IS NULL RETURNING case_id",
                    (STAGES[operation], job_id, case.case_id, case.link_id, case.revision),
                ).fetchone()
                if row is None:
                    raise CaseConflict("This case changed or is processing. Reload before submitting.")
            conn.execute(
                "INSERT INTO workspace_case_jobs(job_id,case_id,operation,status,case_snapshot,parameters) VALUES(%s,%s,%s,'queued',%s,%s)",
                (
                    job_id,
                    case.case_id,
                    operation,
                    Jsonb(case.model_dump(mode="json")),
                    Jsonb({key: value for key, value in parameters.items() if key not in {"csrf_token", "revision"}}),
                ),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,'queued',%s,%s,%s)",
                (case.case_id, case.revision, actor, f"{operation}: {reason} · job {job_id}"),
            )
        return job_id

    def get(self, job_id: uuid.UUID) -> CaseJob:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            row = conn.execute("SELECT * FROM workspace_case_jobs WHERE job_id=%s", (job_id,)).fetchone()
        if row is None:
            raise CaseConflict("Job not found.")
        return CaseJob.model_validate(row)

    def list(self, case: CaseRecord) -> tuple[CaseJob, ...]:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT * FROM workspace_case_jobs WHERE case_id=%s ORDER BY created_at DESC LIMIT 20", (case.case_id,)
            ).fetchall()
        return tuple(CaseJob.model_validate(row) for row in rows)

    def claim(self, worker_id: uuid.UUID, lease_seconds: int) -> CaseJob | None:
        return self._claim(
            worker_id,
            lease_seconds,
            ("track", "calibrate", "build", "review", "analyse", "crash_window", "camera_profile", "crash_alert"),
        )

    def claim_analysis(self, worker_id: uuid.UUID, lease_seconds: int) -> CaseJob | None:
        """An independent analysis worker must never wait for a reconstruction operation to finish."""
        return self._claim(worker_id, lease_seconds, ("analyse",))

    def claim_reconstruction(self, worker_id: uuid.UUID, lease_seconds: int) -> CaseJob | None:
        return self._claim(
            worker_id,
            lease_seconds,
            ("track", "calibrate", "build", "review", "crash_window", "camera_profile", "crash_alert"),
        )

    def _claim(self, worker_id: uuid.UUID, lease_seconds: int, operations: tuple[Operation, ...]) -> CaseJob | None:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            row = conn.execute(
                "WITH candidate AS (SELECT job_id FROM workspace_case_jobs WHERE operation=ANY(%s) AND (status='queued' OR (status='running' AND lease_until<now())) ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1) UPDATE workspace_case_jobs j SET status='running',attempts=j.attempts+1,lease_owner=%s,lease_until=now()+make_interval(secs=>%s),phase=CASE WHEN j.attempts=0 THEN 'Starting' ELSE 'Recovering saved operation' END,updated_at=now() FROM candidate c WHERE j.job_id=c.job_id RETURNING j.*",
                (list(operations), worker_id, lease_seconds),
            ).fetchone()
        return CaseJob.model_validate(row) if row is not None else None

    def worker_heartbeat(self, worker_id: uuid.UUID) -> None:
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "INSERT INTO workspace_case_workers(worker_id,heartbeat_at,process_id) VALUES(%s,now(),%s) ON CONFLICT(worker_id) DO UPDATE SET heartbeat_at=now()",
                (worker_id, os.getpid()),
            )

    def worker_available(self, maximum_age_seconds: int) -> bool:
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM workspace_case_workers WHERE heartbeat_at>now()-make_interval(secs=>%s))",
                (maximum_age_seconds,),
            ).fetchone()
        return row is not None and bool(row[0])

    def heartbeat(self, job: CaseJob, lease_seconds: int) -> bool:
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "UPDATE workspace_case_jobs SET lease_until=now()+make_interval(secs=>%s),updated_at=now() WHERE job_id=%s AND lease_owner=%s AND status='running' AND lease_until>now() RETURNING cancel_requested",
                (lease_seconds, job.job_id, job.lease_owner),
            ).fetchone()
        if row is None:
            raise JobLeaseLost("Job lease expired or was reassigned; this worker must stop.")
        return bool(row[0])

    def phase(self, job: CaseJob, message: str) -> None:
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "UPDATE workspace_case_jobs SET phase=%s,updated_at=now() WHERE job_id=%s AND lease_owner=%s AND status='running' AND lease_until>now() RETURNING job_id",
                (message, job.job_id, job.lease_owner),
            ).fetchone()
        if row is None:
            raise JobLeaseLost("Job lease expired before its progress update.")

    def complete(self, job: CaseJob, result: PipelineResult, stage: CaseStage) -> None:
        with psycopg.connect(self.database_url) as conn:
            self._fence(conn, job)
            cancelled = conn.execute(
                "SELECT cancel_requested FROM workspace_case_jobs WHERE job_id=%s", (job.job_id,)
            ).fetchone()
            if cancelled is None or cancelled[0]:
                raise JobCancelled("Cancellation was requested before the result could be published.")
            revision: int | None = None
            if job.operation != "analyse":
                row = conn.execute(
                    "UPDATE workspace_cases SET result=%s,stage=%s,operation_id=NULL,error=NULL,revision=revision+1,updated_at=now() WHERE case_id=%s AND operation_id=%s RETURNING revision",
                    (Jsonb(result.model_dump(mode="json")), stage, job.case_id, job.job_id),
                ).fetchone()
                if row is None:
                    raise JobLeaseLost("This operation no longer owns the case.")
                revision = int(row[0])
                conn.execute(
                    "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,%s,'worker',%s)",
                    (job.case_id, stage, revision, f"Completed {job.operation} · job {job.job_id}"),
                )
            conn.execute(
                "UPDATE workspace_case_jobs SET status='succeeded',phase='Completed',lease_until=NULL,output=%s,finished_revision=%s,updated_at=now() WHERE job_id=%s",
                (Jsonb(result.model_dump(mode="json")), revision, job.job_id),
            )

    def fail(self, job: CaseJob, message: str, status: JobStatus) -> None:
        if status not in {JobStatus.FAILED, JobStatus.CANCELLED}:
            raise ValueError("A failed operation requires failed or cancelled status.")
        with psycopg.connect(self.database_url) as conn:
            self._fence(conn, job)
            # An add-on operation's failure leaves the reviewed case usable; its message stays visible.
            stage = job.case_snapshot.stage if job.operation in KEEPS_STAGE else CaseStage.FAILED
            row = conn.execute(
                "UPDATE workspace_cases SET stage=%s,operation_id=NULL,error=%s,revision=revision+1,updated_at=now() WHERE case_id=%s AND operation_id=%s RETURNING revision",
                (stage, message, job.case_id, job.job_id),
            ).fetchone()
            revision = int(row[0]) if row is not None else None
            conn.execute(
                "UPDATE workspace_case_jobs SET status=%s,phase=%s,error=%s,lease_until=NULL,finished_revision=%s,updated_at=now() WHERE job_id=%s",
                (status, status.value.capitalize(), message, revision, job.job_id),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,%s,'worker',%s)",
                (job.case_id, status, revision if revision is not None else job.case_snapshot.revision, message),
            )

    def cancel(self, case: CaseRecord, job_id: uuid.UUID, reviewer: str, reason: str) -> None:
        with psycopg.connect(self.database_url) as conn:
            selected = conn.execute(
                "SELECT status FROM workspace_case_jobs WHERE job_id=%s AND case_id=%s FOR UPDATE",
                (job_id, case.case_id),
            ).fetchone()
            if selected is None or selected[0] not in {"queued", "running"}:
                raise CaseConflict("This job already finished or does not belong to this case.")
            if selected[0] == "queued":
                finished = conn.execute(
                    "UPDATE workspace_cases SET stage='failed',operation_id=NULL,error='Cancelled before execution.',revision=revision+1,updated_at=now() WHERE case_id=%s AND operation_id=%s RETURNING revision",
                    (case.case_id, job_id),
                ).fetchone()
                revision = int(finished[0]) if finished is not None else None
                conn.execute(
                    "UPDATE workspace_case_jobs SET status='cancelled',cancel_requested=true,phase='Cancelled before execution',finished_revision=%s,updated_at=now() WHERE job_id=%s",
                    (revision, job_id),
                )
                conn.execute(
                    "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,'cancelled',%s,%s,%s)",
                    (
                        case.case_id,
                        revision if revision is not None else case.revision,
                        reviewer,
                        f"{reason} · job {job_id}",
                    ),
                )
                return
            row = conn.execute(
                "UPDATE workspace_case_jobs SET cancel_requested=true,phase='Cancellation requested',updated_at=now() WHERE job_id=%s AND case_id=%s AND status IN ('queued','running') RETURNING job_id",
                (job_id, case.case_id),
            ).fetchone()
            if row is None:
                raise CaseConflict("This job already finished or does not belong to this case.")
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,'cancellation_requested',%s,%s,%s)",
                (case.case_id, case.revision, reviewer, f"{reason} · job {job_id}"),
            )

    def retry(self, case: CaseRecord, job_id: uuid.UUID, reviewer: str, reason: str) -> None:
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "SELECT operation,finished_revision FROM workspace_case_jobs WHERE job_id=%s AND case_id=%s AND status IN ('failed','cancelled') FOR UPDATE",
                (job_id, case.case_id),
            ).fetchone()
            if row is None or case.busy or row[1] != case.revision:
                raise CaseConflict(
                    "Retry requires unchanged case inputs and a finished job. Rebuild with current inputs if the case changed."
                )
            operation = str(row[0])
            reserved = conn.execute(
                "UPDATE workspace_cases SET stage=%s,operation_id=%s,error=NULL WHERE case_id=%s AND revision=%s AND operation_id IS NULL RETURNING case_id",
                (STAGES[operation], job_id, case.case_id, case.revision),
            ).fetchone()
            if reserved is None:
                raise CaseConflict("The case changed before the retry was reserved.")
            conn.execute(
                "UPDATE workspace_case_jobs SET status='queued',cancel_requested=false,error=NULL,attempts=0,phase='Queued for recovery',lease_owner=NULL,lease_until=NULL,updated_at=now() WHERE job_id=%s",
                (job_id,),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,'retry_requested',%s,%s,%s)",
                (case.case_id, case.revision, reviewer, f"{reason} · job {job_id}"),
            )

    @staticmethod
    def _fence(conn: psycopg.Connection[Any], job: CaseJob) -> None:
        row = conn.execute(
            "SELECT job_id FROM workspace_case_jobs WHERE job_id=%s AND lease_owner=%s AND lease_until>now() AND status='running' FOR UPDATE",
            (job.job_id, job.lease_owner),
        ).fetchone()
        if row is None:
            raise JobLeaseLost("An expired, cancelled or superseded job cannot publish a result.")
