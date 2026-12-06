"""Subprocess connector keeps reconstruction dependencies outside the report application."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import uuid
from pathlib import Path
from typing import Any

from incident_report.cases import CaseRecord

logger = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    """A named reconstruction operation failed with its captured diagnostic."""


class CaseRunner:
    def __init__(self, python: Path, repository: Path) -> None:
        if not python.is_file() or not repository.is_dir():
            raise PipelineError(
                "Configure RECONSTRUCTION_PYTHON and INCIDENTDESK_REPOSITORY to the installed reconstruction environment."
            )
        self.python = python
        self.repository = repository

    def run(
        self, operation: str, case: CaseRecord, parameters: dict[str, Any], operation_id: uuid.UUID
    ) -> dict[str, Any]:
        allowed = {"track", "calibrate", "build", "review", "crash_window", "camera_profile", "crash_alert"}
        if operation not in allowed:
            raise PipelineError("Unknown reconstruction operation.")
        body = {
            "case_id": case.producer_id,
            "operation_id": str(operation_id),
            "sha256": case.source_view.sha256,
            "tracking_run": case.result.tracking_run,
            "calibration_revision": case.result.calibration_revision,
            "parameters": parameters,
        }
        environment = {**os.environ, "PYTHONPATH": str(self.repository) + os.pathsep + str(self.repository / "src")}
        try:
            result = subprocess.run(  # noqa: S603 fixed module and operation; user data travels only on stdin
                [str(self.python), "-m", "integration.case_pipeline", operation],
                input=json.dumps(body, allow_nan=False),
                text=True,
                capture_output=True,
                cwd=self.repository,
                env=environment,
                timeout=1800,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PipelineError(
                f"{operation} exceeded the 30-minute processing limit. Inspect case artifacts before retrying."
            ) from exc
        except OSError as exc:
            raise PipelineError(f"Could not launch {operation}: {exc}") from exc
        if result.returncode != 0:
            logger.error(
                "Reconstruction operation failed",
                extra={
                    "operation": operation,
                    "case_id": str(case.case_id),
                    "returncode": result.returncode,
                    "stderr": result.stderr[-12000:],
                },
            )
            diagnostic = (
                result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "No diagnostic was returned."
            )
            raise PipelineError(f"{operation} failed (exit {result.returncode}): {diagnostic}")
        try:
            data = json.loads(result.stdout)
        except ValueError as exc:
            raise PipelineError(f"{operation} returned invalid JSON. Inspect the server log.") from exc
        if not isinstance(data, dict):
            raise PipelineError(f"{operation} returned an invalid response object.")
        return data


def configured_runner() -> CaseRunner:
    python = os.environ.get("RECONSTRUCTION_PYTHON", "")
    repository = os.environ.get("INCIDENTDESK_REPOSITORY", "")
    if not python or not repository:
        raise PipelineError(
            "The local reconstruction environment is not configured. Set RECONSTRUCTION_PYTHON and INCIDENTDESK_REPOSITORY."
        )
    return CaseRunner(Path(python), Path(repository))
