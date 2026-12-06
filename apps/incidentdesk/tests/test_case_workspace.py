"""Shared-case HTTP integration checks use real PostgreSQL, ffprobe, and local evidence storage."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from access_client import authorized_client
from incident_report.ai import ReplayAIConnection
from incident_report.case_replay import ReplayActions
from incident_report.cases import CaseConflict, CaseStage, CaseStore
from incident_report.hashing import sha256_hex
from incident_report.runlog import RunLog
from incident_report.storage import LocalEvidenceStore
from incident_report.web import create_app
from video_fixtures import synthetic_video


@pytest.fixture
def case_client(run_log: RunLog, recordings_dir: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("RECONSTRUCTION_PYTHON", raising=False)
    return authorized_client(create_app(ai=ReplayAIConnection(recordings_dir), run_log=run_log), run_log.database_url)


def create_case(client: TestClient) -> str:
    page = client.get("/cases/new")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token is not None
    response = client.post(
        "/cases",
        data={"csrf_token": token[1], "title": "Synthetic integration case", "camera_type": "fixed"},
        files={"video": ("synthetic.mp4", synthetic_video(b"case-workspace"), "video/mp4")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return str(response.headers["location"])


def test_one_upload_preserves_the_original_and_surfaces_unconfigured_processing(
    case_client: TestClient, tmp_path: Path
) -> None:
    path = create_case(case_client)
    state = case_client.get(path + "/status").json()
    assert state["stage"] == "tracking" and state["busy"] is True
    assert {job["status"] for job in state["jobs"]} == {"queued"}
    page = case_client.get(path)
    assert page.status_code == 200
    assert "Detecting and tracking" in page.text
    original = synthetic_video(b"case-workspace")
    with LocalEvidenceStore(tmp_path / "evidence").get(sha256_hex(original)) as stream:
        assert stream.read() == original
    response = case_client.get(path + "/video", headers={"Range": "bytes=0-15"})
    assert response.status_code == 206 and response.content == original[:16]
    assert case_client.get(path + "/video", headers={"Range": "bytes=-0"}).status_code == 416
    assert "No event candidates" in case_client.get(path + "?tab=report").text


def test_case_ownership_gates_the_page_status_and_original_video(
    case_client: TestClient, run_log: RunLog, recordings_dir: Path
) -> None:
    path = create_case(case_client)
    other = authorized_client(create_app(ai=ReplayAIConnection(recordings_dir), run_log=run_log), run_log.database_url)
    for suffix in ("", "/status", "/video", "/frame", "/print/1", "/package/1", "/readiness"):
        assert other.get(path + suffix).status_code == 404
    assert "Synthetic integration case" not in other.get("/cases").text


def test_review_forms_enforce_csrf_revision_origin_and_completion(case_client: TestClient) -> None:
    path = create_case(case_client)
    page = case_client.get(path + "?tab=history")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    revision = re.search(r'name="revision" value="([^"]+)"', page.text)
    assert token is not None and revision is not None
    fields = {
        "csrf_token": token[1],
        "revision": revision[1],
        "reviewer": "Integration reviewer",
        "reason": "Explicit test-only review.",
    }
    assert case_client.post(path + "/process", data={**fields, "csrf_token": "invalid"}).status_code == 403
    assert (
        case_client.post(path + "/process", data=fields, headers={"Origin": "https://unrelated.example"}).status_code
        == 403
    )
    assert case_client.post(path + "/process", data={**fields, "revision": "-1"}).status_code == 409
    assert case_client.post(path + "/approve", data={**fields, "evidence_reviewed": "yes"}).status_code == 409
    assert case_client.post(path + "/process", content=b"x" * (64 * 1024 + 1)).status_code == 413


def test_replay_receipts_preserve_selected_revisions_and_reject_changed_intents(
    case_client: TestClient, run_log: RunLog
) -> None:
    path = create_case(case_client)
    store = CaseStore(run_log.database_url)
    case_id = uuid.UUID(path.rsplit("/", 1)[-1])
    with psycopg.connect(run_log.database_url) as conn:
        row = conn.execute("SELECT link_id FROM workspace_cases WHERE case_id=%s", (case_id,)).fetchone()
    assert row is not None
    case = store.get(case_id, row[0])
    case = store.create(uuid.uuid4(), case.link_id, "Receipt integration case", case.source_view, uuid.uuid4())
    case_id = case.case_id
    actions = ReplayActions(run_log.database_url)
    action_id = uuid.uuid4()
    body = {"action": "scene_save", "action_id": str(action_id)}
    with actions.lock(case_id):
        assert actions.start(case, action_id, "original", body, str(case.revision), "QA", "Scene save") is None
        assert store.get(case_id, case.link_id).busy
        with pytest.raises(CaseConflict):
            store.begin(case, CaseStage.BUILDING, "QA", "Conflicting rebuild")
        actions.record_output(case_id, action_id, {"category": "scene", "revision": "scene-001"})
        result = case.result.model_copy(update={"scene_revision": "scene-001"})
        response = actions.finish(case, action_id, result, CaseStage.PACKAGE_PENDING, {"revision": "scene-001"}, 200)
    current = store.get(case_id, case.link_id)
    assert not current.busy and current.stage is CaseStage.PACKAGE_PENDING
    assert current.result.scene_revision == "scene-001"
    receipt = actions.start(current, action_id, "original", body, str(case.revision), "QA", "Scene save")
    assert receipt is not None and receipt.response == response
    assert store.get(case_id, case.link_id).revision == current.revision
    with pytest.raises(CaseConflict, match="different input"):
        actions.start(current, action_id, "changed", body, str(current.revision), "QA", "Changed intent")
    with pytest.raises(CaseConflict, match="case changed"):
        actions.start(current, uuid.uuid4(), "new", body, str(case.revision), "QA", "Stale browser")
