"""Bounded job supervisor with persistent PostgreSQL leases and process-group cancellation."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import psycopg

from incident_report.case_jobs import CaseJob, JobLeaseLost, JobQueue, JobStatus

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkerSettings:
    lease_seconds: int
    timeout_seconds: int
    maximum_attempts: int
    log_root: Path


def settings_from_env() -> WorkerSettings:
    if os.name != "posix":
        raise ValueError(
            "Run the reconstruction job worker on Linux/macOS or in WSL; process-group cancellation requires POSIX."
        )
    lease = int(os.environ.get("INCIDENTDESK_JOB_LEASE_SECONDS", "30"))
    timeout = int(os.environ.get("INCIDENTDESK_JOB_TIMEOUT_SECONDS", "1800"))
    attempts = int(os.environ.get("INCIDENTDESK_JOB_MAX_ATTEMPTS", "3"))
    log_root = Path(os.environ["INCIDENTDESK_JOB_LOG_ROOT"])
    if lease < 10 or timeout < 1 or attempts < 1 or not log_root.is_absolute():
        raise ValueError(
            "Configure a lease of at least 10 seconds, positive timeout/attempts and an absolute job log directory."
        )
    log_root.mkdir(parents=True, exist_ok=True)
    if any(p.is_symlink() for p in (log_root, *log_root.parents)):
        raise ValueError("The job log directory cannot contain symbolic links.")
    return WorkerSettings(lease, timeout, attempts, log_root)


def stop_process(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        raise NotImplementedError("Run the reconstruction job supervisor in WSL for process-group cancellation.")
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait(timeout=5)
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, 9)
        except ProcessLookupError:
            process.wait(timeout=5)
            return
        process.wait(timeout=5)


def supervise(queue: JobQueue, job: CaseJob, settings: WorkerSettings, worker_id: uuid.UUID) -> None:
    if job.attempts > settings.maximum_attempts:
        queue.fail(
            job, "Recovery attempt limit reached. Inspect the saved operation and retry explicitly.", JobStatus.FAILED
        )
        return
    if job.cancel_requested:
        queue.fail(
            job, "Cancelled before execution. Source evidence and previous outputs are retained.", JobStatus.CANCELLED
        )
        return
    environment = {**os.environ, "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
    command = [
        sys.executable,
        "-m",
        "incident_report.case_job_process",
        "--job",
        str(job.job_id),
        "--lease-owner",
        str(worker_id),
    ]
    started = time.monotonic()
    log_path = settings.log_root / f"{job.job_id}-attempt-{job.attempts}-{uuid.uuid4().hex[:8]}.log"
    with log_path.open("xb") as log:
        process = subprocess.Popen(  # noqa: S603 fixed module and queue IDs; no shell
            command, env=environment, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        )  # noqa: S603 fixed module; queue IDs only
        try:
            while process.poll() is None:
                current = queue.get(job.job_id)
                if current.status is not JobStatus.RUNNING:
                    process.wait(timeout=5)
                    return
                queue.worker_heartbeat(worker_id)
                cancelled = queue.heartbeat(job, settings.lease_seconds)
                if cancelled or time.monotonic() - started > settings.timeout_seconds:
                    stop_process(process)
                    queue.fail(
                        job,
                        "Cancelled by reviewer."
                        if cancelled
                        else f"Processing exceeded {settings.timeout_seconds} seconds. Inspect the operation before retrying.",
                        JobStatus.CANCELLED if cancelled else JobStatus.FAILED,
                    )
                    return
                time.sleep(1)
            current = queue.get(job.job_id)
            if current.status is JobStatus.RUNNING:
                queue.fail(
                    job,
                    f"Job process exited with code {process.returncode} before publishing a result. Inspect job {job.job_id} logs.",
                    JobStatus.FAILED,
                )
        finally:
            stop_process(process)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", choices=("analysis", "reconstruction"), required=True)
    lane = parser.parse_args().lane
    logging.basicConfig(level=logging.INFO)
    settings = settings_from_env()
    queue = JobQueue(os.environ["DATABASE_URL"])
    worker_id = uuid.uuid4()

    def stop(_signal: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    while True:
        try:
            queue.worker_heartbeat(worker_id)
            job = (
                queue.claim_analysis(worker_id, settings.lease_seconds)
                if lane == "analysis"
                else queue.claim_reconstruction(worker_id, settings.lease_seconds)
            )
            if job is None:
                time.sleep(1)
                continue
            supervise(queue, job, settings, worker_id)
        except (psycopg.OperationalError, JobLeaseLost) as exc:
            logger.warning(
                "Worker lease or database unavailable", extra={"worker_id": str(worker_id), "error": str(exc)}
            )
            time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Worker stopped; unfinished leases will be recovered", extra={"worker_id": str(worker_id)})
            return


if __name__ == "__main__":
    main()
