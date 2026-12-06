"""Durable action receipts join producer saves to the case's selected evidence revisions."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from incident_report.cases import CaseConflict, CaseRecord, CaseStage, PipelineResult


class ReplayReceipt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    fingerprint: str
    worker_request: dict[str, Any]
    worker_response: dict[str, Any] | None
    response: dict[str, Any] | None
    status_code: int | None


class ReplayPending(CaseConflict):
    """An existing action is executing; its intent must remain pending on the client."""


class ReplayCompletionError(RuntimeError):
    """Producer output exists, but selecting it as case evidence was not confirmed."""


class ReplayActions:
    """Persist intent before producer I/O; completed retries return the original receipt."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def current(self, case: CaseRecord) -> ReplayReceipt | None:
        if case.operation_id is None:
            return None
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            row = conn.execute(
                "SELECT * FROM workspace_case_replay_actions WHERE case_id=%s AND action_id=%s",
                (case.case_id, case.operation_id),
            ).fetchone()
        return ReplayReceipt.model_validate(row) if row is not None else None

    def record_recovery(self, case: CaseRecord, reviewer: str, reason: str) -> None:
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,'replay_recovery_requested',%s,%s,%s)",
                (case.case_id, case.revision, reviewer, f"{reason} · saved action {case.operation_id}"),
            )

    @contextmanager
    def lock(self, case_id: uuid.UUID) -> Iterator[None]:
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            locked = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (str(case_id),)).fetchone()
            if locked is None or not locked[0]:
                raise ReplayPending("A replay action is still running. Retry this same action when it finishes.")
            try:
                yield
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (str(case_id),))

    def start(
        self,
        case: CaseRecord,
        action_id: uuid.UUID,
        fingerprint: str,
        body: dict[str, Any],
        expected_revision: str,
        reviewer: str,
        reason: str,
    ) -> ReplayReceipt | None:
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            conn.execute("SELECT case_id FROM workspace_cases WHERE case_id=%s FOR UPDATE", (case.case_id,))
            row = conn.execute(
                "SELECT * FROM workspace_case_replay_actions WHERE case_id=%s AND action_id=%s",
                (case.case_id, action_id),
            ).fetchone()
            if row is not None:
                receipt = ReplayReceipt.model_validate(row)
                if receipt.fingerprint != fingerprint:
                    raise CaseConflict("This action ID was already used with different input.")
                return receipt
            if expected_revision != str(case.revision):
                raise CaseConflict("The case changed. Reload before starting a new replay action.")
            selected = conn.execute(
                "UPDATE workspace_cases SET operation_id=%s,error=NULL,updated_at=now() WHERE case_id=%s AND link_id=%s AND revision=%s AND operation_id IS NULL RETURNING case_id",
                (action_id, case.case_id, case.link_id, case.revision),
            ).fetchone()
            if selected is None:
                raise CaseConflict("The case changed or is processing. Reload before starting a new action.")
            conn.execute(
                "INSERT INTO workspace_case_replay_actions(case_id,action_id,fingerprint,worker_request) VALUES(%s,%s,%s,%s)",
                (case.case_id, action_id, fingerprint, Jsonb(body)),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,%s,%s,%s)",
                (case.case_id, case.stage, case.revision, reviewer, f"{body['action']}: {reason} · action {action_id}"),
            )
        return None

    def record_output(self, case_id: uuid.UUID, action_id: uuid.UUID, output: dict[str, Any]) -> None:
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "UPDATE workspace_case_replay_actions SET worker_response=%s WHERE case_id=%s AND action_id=%s AND response IS NULL",
                (Jsonb(output), case_id, action_id),
            )

    def finish(
        self,
        case: CaseRecord,
        action_id: uuid.UUID,
        result: PipelineResult,
        stage: CaseStage,
        response: dict[str, Any],
        status_code: int,
    ) -> dict[str, Any]:
        with psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "UPDATE workspace_cases SET result=%s,stage=%s,operation_id=NULL,revision=revision+1,error=NULL,updated_at=now() WHERE case_id=%s AND operation_id=%s RETURNING revision",
                (Jsonb(result.model_dump(mode="json")), stage, case.case_id, action_id),
            ).fetchone()
            if row is None:
                raise ReplayCompletionError("Replay completion no longer belongs to this case. Inspect case history.")
            completed = {**response, "case_revision": row[0], "case_stage": stage.value}
            conn.execute(
                "UPDATE workspace_case_replay_actions SET response=%s,status_code=%s WHERE case_id=%s AND action_id=%s",
                (Jsonb(completed), status_code, case.case_id, action_id),
            )
            conn.execute(
                "INSERT INTO workspace_case_history(case_id,stage,revision,actor,detail) VALUES(%s,%s,%s,'replay',%s)",
                (
                    case.case_id,
                    stage,
                    row[0],
                    f"Action {action_id}: " + ("completed" if status_code == 200 else "refused"),
                ),
            )
        return completed
