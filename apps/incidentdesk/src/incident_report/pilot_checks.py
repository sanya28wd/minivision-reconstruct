"""Run real access/recovery/restore checks and write candidate-bound JUnit receipts.

python -m incident_report.pilot_checks --repository REPOSITORY --output-root NEW_DIRECTORY
Requires the existing TEST_DATABASE_URL and PostgreSQL client-tool configuration.
These are code acceptance checks; target deployment review remains a separate gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from incident_report.release_check import candidate_fingerprint

CHECKS: dict[str, tuple[str, ...]] = {
    "access_tests": (
        "tests/test_case_workspace.py::test_case_ownership_gates_the_page_status_and_original_video",
        "tests/test_share_access.py",
    ),
    "recovery_tests": (
        "tests/test_case_jobs.py::test_expired_lease_is_recovered_and_old_worker_cannot_publish",
        "tests/test_case_jobs.py::test_real_job_process_reports_configuration_failure_and_releases_case",
        "tests/test_case_jobs.py::test_http_cancellation_and_explicit_recovery_preserve_the_same_intent",
        "tests/test_case_jobs.py::test_pending_replay_recovers_from_saved_receipt_after_page_reload",
    ),
    "backup_tests": (
        "tests/test_case_jobs.py::test_case_jobs_survive_backup_restore",
        "tests/test_backup_restore.py::test_restore_into_a_scratch_database_reproduces_every_row_and_verifies",
    ),
}


def run_checks(repository: Path, output: Path) -> tuple[Path, ...]:
    output.mkdir(parents=True, exist_ok=False)
    fingerprint = candidate_fingerprint(repository)
    results: list[Path] = []
    for kind, selections in CHECKS.items():
        junit = output / f"{kind}.xml"
        log = output / f"{kind}.log"
        command = [sys.executable, "-m", "pytest", "-q", "--tb=short", f"--junitxml={junit}", *selections]
        with log.open("xb") as stream:
            result = subprocess.run(  # noqa: S603 fixed Python module and test selections
                command,
                cwd=repository / "apps/incidentdesk",
                stdout=stream,
                stderr=subprocess.STDOUT,
                timeout=900,
                check=False,
            )  # noqa: S603 fixed Python module and test selections
        receipt = {
            "format": "incidentdesk.check/1",
            "kind": kind,
            "candidate_fingerprint": fingerprint,
            "created_at": datetime.now(UTC).isoformat(),
            "command": command,
            "exit_code": result.returncode,
            "junit_path": str(junit),
            "junit_sha256": hashlib.sha256(junit.read_bytes()).hexdigest(),
            "log_path": str(log),
            "log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        }
        path = output / f"{kind}.json"
        path.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
        results.append(path)
    if candidate_fingerprint(repository) != fingerprint:
        raise ValueError("Source changed during acceptance checks. Rerun on one frozen candidate.")
    return tuple(results)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    reports = run_checks(args.repository.resolve(), args.output_root.resolve())
    for path in reports:
        print(path)
    return 0 if all(json.loads(path.read_bytes())["exit_code"] == 0 for path in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
