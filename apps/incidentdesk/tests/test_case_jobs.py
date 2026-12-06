"""Real PostgreSQL/process/backup checks for queued case work; no inference or external API mocks."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from access_client import authorized_client
from incident_report.ai import ReplayAIConnection
from incident_report.backup import backup_database, restore_and_verify
from incident_report.case_jobs import JobLeaseLost, JobQueue, JobStatus
from incident_report.case_replay import ReplayActions
from incident_report.case_worker import WorkerSettings, supervise
from incident_report.cases import CaseConflict, CaseRecord, CaseStage, CaseStore
from incident_report.db import migrate
from incident_report.hashing import sha256_hex
from incident_report.release_check import candidate_fingerprint
from incident_report.runlog import RunLog
from incident_report.storage import LocalEvidenceStore
from incident_report.web import create_app
from pgscratch import admin_url, scratch_database, url_for
from test_case_workspace import create_case


@pytest.fixture
def queued_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, CaseRecord, JobQueue]]:
    monkeypatch.delenv("RECONSTRUCTION_PYTHON", raising=False)
    with scratch_database("incident_jobs") as database:
        with psycopg.connect(database) as conn:
            migrate(conn)
        recordings = tmp_path / "recordings"
        recordings.mkdir()
        log = RunLog(database)
        client = authorized_client(create_app(ai=ReplayAIConnection(recordings), run_log=log), database)
        path = create_case(client)
        case_id = uuid.UUID(path.rsplit("/", 1)[-1])
        with psycopg.connect(database) as conn:
            link = conn.execute("SELECT link_id FROM workspace_cases WHERE case_id=%s", (case_id,)).fetchone()
        assert link is not None
        case = CaseStore(database).get(case_id, link[0])
        monkeypatch.setenv("DATABASE_URL", database)
        yield client, case, JobQueue(database)


def test_expired_lease_is_recovered_and_old_worker_cannot_publish(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],
) -> None:
    _client, case, queue = queued_case
    old = queue.claim(uuid.uuid4(), 30)
    assert old is not None and old.operation == "track"
    with psycopg.connect(queue.database_url) as conn:
        conn.execute(
            "UPDATE workspace_case_jobs SET lease_until=now()-interval '1 second' WHERE job_id=%s", (old.job_id,)
        )
    resumed = queue.claim(uuid.uuid4(), 30)
    assert resumed is not None and resumed.job_id == old.job_id and resumed.attempts == 2
    with pytest.raises(JobLeaseLost):
        queue.complete(old, case.result, CaseStage.REVIEW)
    queue.complete(resumed, case.result, CaseStage.REVIEW)
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert saved.revision == case.revision + 1 and not saved.busy
    assert queue.get(old.job_id).status is JobStatus.SUCCEEDED


def test_real_job_process_reports_configuration_failure_and_releases_case(
    queued_case: tuple[TestClient, CaseRecord, JobQueue], tmp_path: Path
) -> None:
    _client, case, queue = queued_case
    worker = uuid.uuid4()
    job = queue.claim(worker, 30)
    assert job is not None
    logs = tmp_path / "logs"
    logs.mkdir()
    supervise(queue, job, WorkerSettings(30, 30, 3, logs), worker)
    saved = queue.get(job.job_id)
    assert saved.status is JobStatus.FAILED and saved.error is not None and "not configured" in saved.error
    assert not CaseStore(queue.database_url).get(case.case_id, case.link_id).busy


def review_fields(client: TestClient, case: CaseRecord) -> dict[str, str]:
    text = client.get(f"/cases/{case.case_id}?tab=history").text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert csrf is not None
    return {
        "csrf_token": csrf[1],
        "revision": str(case.revision),
        "reviewer": "Synthetic integration reviewer",
        "reason": "Cancellation and recovery test only.",
    }


def test_http_cancellation_and_explicit_recovery_preserve_the_same_intent(
    queued_case: tuple[TestClient, CaseRecord, JobQueue], tmp_path: Path
) -> None:
    client, case, queue = queued_case
    job = next(j for j in queue.list(case) if j.operation == "track")
    owner = uuid.uuid4()
    claimed = queue.claim(owner, 30)
    assert claimed is not None and claimed.job_id == job.job_id
    base = f"/cases/{case.case_id}/jobs/{job.job_id}"
    assert client.post(base + "/cancel", data=review_fields(client, case), follow_redirects=False).status_code == 303
    supervise(queue, queue.get(job.job_id), WorkerSettings(30, 30, 3, tmp_path), owner)
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert not saved.busy and queue.get(job.job_id).status is JobStatus.CANCELLED
    assert client.post(base + "/retry", data=review_fields(client, saved), follow_redirects=False).status_code == 303
    recovered = queue.get(job.job_id)
    assert recovered.status is JobStatus.QUEUED and recovered.parameters == job.parameters
    assert recovered.case_snapshot == job.case_snapshot


def test_unassessed_quality_blocks_approval_and_readiness(queued_case: tuple[TestClient, CaseRecord, JobQueue]) -> None:
    client, case, queue = queued_case
    with pytest.raises(CaseConflict, match="quality"):
        CaseStore(queue.database_url).approve(case, {"report_version": 1}, "QA")
    response = client.get(f"/cases/{case.case_id}/readiness")
    assert response.status_code == 200 and response.json()["ready_for_internal_pilot"] is False
    assert all(check["state"] != "passed" for check in response.json()["checks"])
    assert client.get(f"/cases/{case.case_id}?tab=quality").status_code == 200


def test_case_jobs_survive_backup_restore(queued_case: tuple[TestClient, CaseRecord, JobQueue], tmp_path: Path) -> None:
    _client, case, queue = queued_case
    snapshot = backup_database(queue.database_url, tmp_path / "backup")
    evidence_snapshot = tmp_path / "backup/evidence"
    shutil.copytree(Path(os.environ["INCIDENT_EVIDENCE_DIR"]), evidence_snapshot)
    restored_evidence = tmp_path / "restored-evidence"
    shutil.copytree(evidence_snapshot, restored_evidence)
    result = restore_and_verify(snapshot.dump_path, admin_url=admin_url(), keep=True, scratch_prefix="pilot_restore")
    assert result.ok, result.mismatches
    assert result.scratch_database is not None
    try:
        restored = JobQueue(url_for(result.scratch_database))
        assert [j.model_dump(mode="json") for j in restored.list(case)] == [
            j.model_dump(mode="json") for j in queue.list(case)
        ]
        assert CaseStore(restored.database_url).get(case.case_id, case.link_id) == case
        with LocalEvidenceStore(restored_evidence).get(case.source_view.sha256) as stream:
            assert sha256_hex(stream.read()) == case.source_view.sha256
    finally:
        with psycopg.connect(admin_url(), autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(result.scratch_database)))


def test_release_cli_blocks_missing_acceptance(
    queued_case: tuple[TestClient, CaseRecord, JobQueue], tmp_path: Path
) -> None:
    _client, case, _queue = queued_case
    repository = Path(__file__).resolve().parents[3]
    policy = {
        "target": "internal_pilot",
        "approved_by": "Synthetic policy fixture",
        "acceptance_reference": "Test only; no deployment approval.",
        "minimum_benchmark_clips": 2,
        "minimum_labelled_frames": 100,
        "minimum_tracking_precision": 0.95,
        "minimum_tracking_recall": 0.9,
        "maximum_identity_switches": 0,
        "maximum_fragmentations": 0,
        "minimum_event_recall": 0.9,
        "maximum_false_alarms_per_clip": 0.1,
        "require_video_analysis": True,
    }
    policy_file, evidence_file, output = (
        tmp_path / "policy.json",
        tmp_path / "evidence.json",
        tmp_path / "readiness.json",
    )
    policy_file.write_text(json.dumps(policy))
    evidence_file.write_text(
        json.dumps(
            {
                "format": "incidentdesk.release-evidence/1",
                "candidate_fingerprint": candidate_fingerprint(repository),
                "artifacts": [],
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "incident_report.release_check",
            "--case",
            str(case.case_id),
            "--link",
            str(case.link_id),
            "--repository",
            str(repository),
            "--policy",
            str(policy_file),
            "--evidence",
            str(evidence_file),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    readiness = json.loads(output.read_bytes())
    assert readiness["ready_for_internal_pilot"] is False
    assert any(check["name"] == "video_analysis" and check["state"] == "blocked" for check in readiness["checks"])


def test_pending_replay_recovers_from_saved_receipt_after_page_reload(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],
) -> None:
    client, source, queue = queued_case
    store = CaseStore(queue.database_url)
    case = store.create(uuid.uuid4(), source.link_id, "Synthetic replay recovery", source.source_view, uuid.uuid4())
    operation = store.begin(case, CaseStage.BUILDING, "QA", "Prepare consumer-side receipt scenario.")
    result = case.result.model_copy(update={"reconstruction_run": "test-replay", "frame_count": 1})
    store.finish(case.case_id, operation, CaseStage.READY, result, None)
    case = store.get(case.case_id, case.link_id)
    actions = ReplayActions(queue.database_url)
    identity = uuid.uuid4()
    body = {
        "protocol": "durable-replay-1",
        "action": "scene_save",
        "action_id": str(identity),
        "reviewer": "Original synthetic reviewer",
        "reason": "Original saved intent.",
    }
    assert (
        actions.start(
            case, identity, "synthetic-fingerprint", body, str(case.revision), body["reviewer"], body["reason"]
        )
        is None
    )
    actions.record_output(case.case_id, identity, {"category": "scene", "revision": "revision-001"})
    pending = store.get(case.case_id, case.link_id)
    page = client.get(f"/cases/{case.case_id}?tab=reconstruction")
    assert page.status_code == 200 and "Recover pending replay action" in page.text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert csrf is not None
    fields = {
        "csrf_token": csrf[1],
        "revision": str(pending.revision),
        "reviewer": "Recovery QA",
        "reason": "Recover the original confirmed synthetic producer response.",
    }
    response = client.post(f"/cases/{case.case_id}/replay/test-replay/recover", data=fields, follow_redirects=False)
    assert response.status_code == 303, response.text
    recovered = store.get(case.case_id, case.link_id)
    assert not recovered.busy and recovered.stage is CaseStage.PACKAGE_PENDING
    assert recovered.result.scene_revision == "revision-001"
    assert any(item["stage"] == "replay_recovery_requested" for item in store.history(recovered))
