"""P06: crash-window tracking and camera profiles as queued case operations (real PostgreSQL; worker stubbed).

The reconstruction subprocess is replaced by a stub returning the worker's documented response
(docs/migration/P06-WORKER-OPERATIONS.md); the worker side is tested in integration/test_case_pipeline_p06.py.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from incident_report import case_job_process
from incident_report.case_jobs import JobQueue, JobStatus
from incident_report.cases import CaseRecord, CaseStage, CaseStore
from test_case_jobs import queued_case, review_fields  # noqa: F401  (fixture)

WINDOW_RESPONSE = {
    "crash_window_run": "crash-window-" + "ab" * 16,
    "crash_time_seconds": 3.5,
    "crash_time_source": "officer",
    "identity_counts": {"kept": 2, "relinked": 1, "uncertain": 1, "outside": 4},
    "uncertain_identities": [7],
}


class StubRunner:
    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run(
        self, operation: str, case: CaseRecord, parameters: dict[str, Any], operation_id: uuid.UUID
    ) -> dict[str, Any]:
        self.calls.append((operation, parameters))
        return self.response


def tracked(queue: JobQueue, case: CaseRecord) -> CaseRecord:
    """Finish the queued tracking job so the case is idle in review."""
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None and job.operation == "track"
    queue.complete(
        job, case.result.model_copy(update={"duration_seconds": 10.0, "tracking_run": "tracking-x"}), CaseStage.REVIEW
    )
    return CaseStore(queue.database_url).get(case.case_id, case.link_id)


def test_crash_window_form_validates_and_queues_officer_time(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)
    path = f"/cases/{case.case_id}/crash-window"
    for bad in (
        {"crash_time_seconds": "-1"},
        {"crash_time_seconds": "11"},
        {"crash_time_seconds": "soon"},
        {"crash_time_seconds": "nan"},
        {"crash_time_seconds": "3", "before_seconds": "40"},
        {"crash_time_seconds": "3", "crash_time_source": "guess"},
    ):
        assert client.post(path, data={**review_fields(client, case), **bad}).status_code == 422, bad
    ok = client.post(path, data={**review_fields(client, case), "crash_time_seconds": "3.5"}, follow_redirects=False)
    assert ok.status_code == 303
    job = next(j for j in queue.list(case) if j.operation == "crash_window")
    assert job.status is JobStatus.QUEUED
    assert job.parameters["crash_time_seconds"] == 3.5 and job.parameters["crash_time_source"] == "officer"
    assert CaseStore(queue.database_url).get(case.case_id, case.link_id).stage is CaseStage.BUILDING


def test_crash_window_result_is_kept_shown_and_passed_to_build(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)
    queue.enqueue(
        case, "crash_window", {"crash_time_seconds": 3.5, "crash_time_source": "officer", "reviewer": "r"}, "r", "test"
    )
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None and job.operation == "crash_window"
    stub = StubRunner(WINDOW_RESPONSE)
    monkeypatch.setattr(case_job_process, "configured_runner", lambda: stub)
    result, stage = case_job_process.execute_pipeline(queue, job)
    assert stub.calls == [
        (
            "crash_window",
            {"crash_time_seconds": 3.5, "crash_time_source": "officer", "before_seconds": 5.0, "after_seconds": 5.0},
        )
    ]
    assert stage is CaseStage.REVIEW and result.crash_window == WINDOW_RESPONSE and result.tracking_run == "tracking-x"
    queue.complete(job, result, stage)
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert saved.stage is CaseStage.REVIEW and saved.result.crash_window == WINDOW_RESPONSE
    page = client.get(f"/cases/{case.case_id}?tab=reconstruction").text
    assert (
        "Track through the crash" in page
        and "Re-linked" in page
        and "#7" in page
        and "Do not treat their paths as continuous" in page
    )
    build = job.model_copy(
        update={"operation": "build", "case_snapshot": saved, "parameters": {"reviewer": "r", "tracks_reviewed": "yes"}}
    )
    assert case_job_process.worker_parameters(build) == {
        "reviewer": "r",
        "tracks_reviewed": "yes",
        "crash_time_seconds": 3.5,
        "crash_time_source": "officer",
    }


def test_failed_add_on_operation_leaves_the_case_usable(queued_case: tuple[TestClient, CaseRecord, JobQueue]) -> None:  # noqa: F811
    _client, case, queue = queued_case
    case = tracked(queue, case)
    queue.enqueue(case, "crash_window", {"crash_time_seconds": 3.5, "crash_time_source": "officer"}, "r", "test")
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None
    queue.fail(job, "Crash-window tracking is not configured on this server.", JobStatus.FAILED)
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert (
        saved.stage is CaseStage.REVIEW
        and not saved.busy
        and saved.error is not None
        and "not configured" in saved.error
    )


def test_camera_profile_lookup_is_offered_and_save_needs_reviewed_calibration(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)
    path = f"/cases/{case.case_id}/camera-profile"
    assert client.post(path, data={**review_fields(client, case), "action": "delete"}).status_code == 422
    assert (
        client.post(path, data={**review_fields(client, case), "action": "save", "camera_label": "J4"}).status_code
        == 409
    )
    assert (
        client.post(path, data={**review_fields(client, case), "action": "lookup"}, follow_redirects=False).status_code
        == 303
    )
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None and job.operation == "camera_profile"
    response = {
        "profile": {
            "profile_id": "camera-0123456789abcdef",
            "revision": 2,
            "camera_label": "Junction 4",
            "geometry": {"status_label": "reviewed manual calibration", "metric_claims_permitted": False},
            "review_state": "reviewed",
        },
        "checks": [{"profile_id": "camera-0123456789abcdef", "status": "match", "score": 0.81}],
        "applied": False,
    }
    stub = StubRunner(response)
    monkeypatch.setattr(case_job_process, "configured_runner", lambda: stub)
    result, stage = case_job_process.execute_pipeline(queue, job)
    assert stub.calls == [("camera_profile", {"action": "lookup"})] and stage is CaseStage.REVIEW
    queue.complete(job, result, stage)
    page = client.get(f"/cases/{case.case_id}?tab=calibration").text
    assert "Known camera: Junction 4" in page and "0.81" in page and "offered, never applied" in page
    assert result.calibration_revision is None  # nothing applied to the case's calibration


def test_alert_model_time_comes_from_the_stored_assessment_not_the_form(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from incident_report.web import case_workspace

    client, case, queue = queued_case
    case = tracked(queue, case)
    path = f"/cases/{case.case_id}/crash-window"
    fields = {**review_fields(client, case), "crash_time_source": "alert_model", "crash_time_seconds": "1"}
    assert client.post(path, data=fields).status_code == 422  # no alert-model assessment stored
    citation = SimpleNamespace(start_source_time=4.0, end_source_time=5.0, start_frame=60, end_frame=75)
    evidence = SimpleNamespace(result=SimpleNamespace(contact_citations=(citation,)))
    monkeypatch.setattr(case_workspace, "temporal_evidence", lambda _case: evidence)
    assert client.post(path, data=fields, follow_redirects=False).status_code == 303
    job = next(j for j in queue.list(case) if j.operation == "crash_window")
    assert job.parameters["crash_time_seconds"] == 4.5 and job.parameters["crash_time_source"] == "alert_model"


def test_known_camera_calibration_prefills_the_form_only_when_asked(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)
    offered = {
        "source_case": "case-x",
        "calibration_sha256": "c" * 64,
        "mode": "non_metric",
        "world_unit": "relative_units",
        "validation_tolerance": 0.25,
        "control_points": [
            {"point_id": f"control-{i}", "role": "control", "image_x": x, "image_y": y, "world_x": wx, "world_y": wy}
            for i, (x, y, wx, wy) in enumerate(
                [(111.5, 600, 0, 0), (900, 600, 7, 0), (800, 300, 7, 20), (200, 300, 0, 20)], 1
            )
        ],
        "validation_points": [
            {
                "point_id": "validation-1",
                "role": "validation",
                "image_x": 500,
                "image_y": 450,
                "world_x": 3.5,
                "world_y": 10,
            }
        ],
        "features": [],
    }
    lookup = {
        "action": "lookup",
        "profile": {
            "profile_id": "camera-0123456789abcdef",
            "revision": 1,
            "camera_label": "Junction <4>",
            "geometry": {"status_label": "reviewed manual calibration", "metric_claims_permitted": False},
            "review_state": "reviewed",
            "calibration": offered,
        },
        "checks": [{"profile_id": "camera-0123456789abcdef", "status": "match", "score": 0.8}],
        "applied": False,
    }
    queue.enqueue(case, "camera_profile", {"action": "lookup"}, "r", "test")
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None
    queue.complete(job, job.case_snapshot.result.model_copy(update={"camera_profile": lookup}), CaseStage.REVIEW)
    plain = client.get(f"/cases/{case.case_id}?tab=calibration").text
    assert "Use this camera's calibration" in plain and "111.5,600" not in plain
    assert "Junction &lt;4&gt;" in plain and "Junction <4>" not in plain
    filled = client.get(f"/cases/{case.case_id}?tab=calibration&use_profile=1").text
    assert "Pre-filled from known camera" in filled and "111.5,600,0,0" in filled and "500,450,3.5,10" in filled
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert saved.result.calibration is None and saved.result.calibration_revision is None  # nothing applied


def test_camera_lookup_follows_tracking_only_when_switched_on(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _client, case, queue = queued_case
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None and job.operation == "track"
    queue.complete(job, case.result.model_copy(update={"tracking_run": "tracking-x"}), CaseStage.REVIEW)
    monkeypatch.delenv("INCIDENTDESK_AUTO_CAMERA_LOOKUP", raising=False)
    case_job_process.queue_camera_lookup(queue, job)
    assert not [j for j in queue.list(case) if j.operation == "camera_profile"]
    monkeypatch.setenv("INCIDENTDESK_AUTO_CAMERA_LOOKUP", "1")
    case_job_process.queue_camera_lookup(queue, job)
    queued = [j for j in queue.list(case) if j.operation == "camera_profile"]
    assert len(queued) == 1 and queued[0].parameters == {"action": "lookup"}
    case_job_process.queue_camera_lookup(queue, job)  # the case is busy now: skipped, not an error
    assert len([j for j in queue.list(case) if j.operation == "camera_profile"]) == 1


def test_automatic_calibration_needs_a_long_recording_and_is_only_offered(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)  # a 10-second clip
    path = f"/cases/{case.case_id}/camera-profile"
    fields = {**review_fields(client, case), "action": "auto_calibrate", "camera_label": "Ring road"}
    assert client.post(path, data=fields).status_code == 422
    assert "Calibrate this camera automatically" not in client.get(f"/cases/{case.case_id}?tab=calibration").text
    # a long recording: let an earlier lookup job record a 20-minute duration
    lookup = {**review_fields(client, case), "action": "lookup"}
    assert client.post(path, data=lookup, follow_redirects=False).status_code == 303
    earlier = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert earlier is not None
    queue.complete(earlier, case.result.model_copy(update={"duration_seconds": 1200.0}), CaseStage.REVIEW)
    case = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    page = client.get(f"/cases/{case.case_id}?tab=calibration").text
    assert "Calibrate this camera automatically" in page
    fields = {**review_fields(client, case), "action": "auto_calibrate", "camera_label": "Ring road"}
    assert client.post(path, data=fields, follow_redirects=False).status_code == 303
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None and job.operation == "camera_profile"
    response = {
        "auto_calibration": {
            "status": "calibrated",
            "relative_only": True,
            "metric_claims_permitted": False,
            "applied": False,
            "sampled_seconds": 900.0,
            "tracks": 412,
            "focal_px": 2592.9,
        },
        "applied": False,
        "created": True,
        "profile_id": "camera-<script>",
        "review_state": "unreviewed",
    }
    stub = StubRunner(response)
    monkeypatch.setattr(case_job_process, "configured_runner", lambda: stub)
    result, stage = case_job_process.execute_pipeline(queue, job)
    assert stub.calls == [
        ("camera_profile", {"action": "auto_calibrate", "camera_label": "Ring road", "reviewer": fields["reviewer"]})
    ]
    queue.complete(job, result, stage)
    page = client.get(f"/cases/{case.case_id}?tab=calibration").text
    assert "Automatic calibration (relative): found" in page and "2593 px" in page and "never applied" in page
    assert "camera-<script>" not in page and "camera-&lt;script&gt;" in page
    assert result.calibration_revision is None  # nothing applied
