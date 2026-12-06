"""P04-08: the whole-clip crash-alert scan as a queued case operation and in the combined report.

The reconstruction subprocess is stubbed with the worker's documented response (integration/case_pipeline.py
crash_alert); the worker side is tested in integration/test_case_pipeline_p06.py and tests/test_crash_alert.py.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from incident_report import case_job_process
from incident_report.case_brief import RECONSTRUCTION_MODEL, reconstruction_results
from incident_report.case_jobs import JobQueue, JobStatus
from incident_report.cases import CaseRecord, CaseStage, CaseStore
from test_case_combined_findings import _rows
from test_case_crash_window import StubRunner, tracked
from test_case_fusion import _case, _report
from test_case_jobs import queued_case, review_fields  # noqa: F401  (fixture)

PROPOSAL = {
    "proposal_id": "crash-alert-001",
    "event_type": "collision_candidate",
    "review_status": "proposal",
    "source_time_seconds": 2.0,
    "source_frame": 60,
    "hot_box": [613, 360, 973, 720],
    "verifier_probability": 0.8165,
}
ALERT_RESPONSE: dict[str, Any] = {
    "crash_alert_run": "crash-alert-" + "cd" * 16,
    "producer": "crash-alert-p04-08",
    "covered_seconds": [0.0, 7.0],
    "windows": 11,
    "stage1_candidates": 2,
    "proposals": [PROPOSAL],
}


def _with_scan(case: CaseRecord, response: dict[str, Any]) -> CaseRecord:
    return case.model_copy(update={"result": case.result.model_copy(update={"crash_alert": response})})


def test_scan_is_queued_without_form_parameters_and_keeps_the_case_stage(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)
    path = f"/cases/{case.case_id}/crash-alert"
    stale = {**review_fields(client, case), "revision": str(case.revision + 5)}
    assert client.post(path, data=stale).status_code == 409
    sent = {**review_fields(client, case), "stage1_threshold": "0.1"}  # nothing from the form reaches the worker
    assert client.post(path, data=sent, follow_redirects=False).status_code == 303
    assert CaseStore(queue.database_url).get(case.case_id, case.link_id).stage is CaseStage.BUILDING
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None and job.operation == "crash_alert" and job.status is JobStatus.RUNNING
    stub = StubRunner(ALERT_RESPONSE)
    monkeypatch.setattr(case_job_process, "configured_runner", lambda: stub)
    result, stage = case_job_process.execute_pipeline(queue, job)
    assert stub.calls == [("crash_alert", {})]
    assert stage is CaseStage.REVIEW and result.crash_alert == ALERT_RESPONSE and result.tracking_run == "tracking-x"
    queue.complete(job, result, stage)
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert saved.stage is CaseStage.REVIEW and not saved.busy and saved.result.crash_alert == ALERT_RESPONSE
    page = client.get(f"/cases/{case.case_id}?tab=reconstruction").text
    assert "Scan the clip for a crash" in page and "2.00 s · source frame 60" in page
    assert "track-check score 0.82" in page and "tab=tracks&amp;frame=60" in page
    assert "2 alerts from the alert model, 1 passed the track check" in page
    assert "never a finding, never fault" in page and "Scan the clip again" in page


def test_a_scan_without_proposals_never_reads_as_no_crash(
    queued_case: tuple[TestClient, CaseRecord, JobQueue],  # noqa: F811
) -> None:
    client, case, queue = queued_case
    case = tracked(queue, case)
    queue.enqueue(case, "crash_alert", {"reviewer": "r"}, "r", "test")
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None
    empty = {**ALERT_RESPONSE, "stage1_candidates": 0, "proposals": []}
    queue.complete(job, job.case_snapshot.result.model_copy(update={"crash_alert": empty}), CaseStage.REVIEW)
    page = client.get(f"/cases/{case.case_id}?tab=reconstruction").text
    assert "No possible collision proposed in the 7.0 s scanned" in page
    assert "does not show that no crash happened" in page


def test_failed_scan_leaves_the_case_usable(queued_case: tuple[TestClient, CaseRecord, JobQueue]) -> None:  # noqa: F811
    _client, case, queue = queued_case
    case = tracked(queue, case)
    queue.enqueue(case, "crash_alert", {"reviewer": "r"}, "r", "test")
    job = queue.claim_reconstruction(uuid.uuid4(), 30)
    assert job is not None
    queue.fail(job, "The crash-alert model is not configured on this server.", JobStatus.FAILED)
    saved = CaseStore(queue.database_url).get(case.case_id, case.link_id)
    assert saved.stage is CaseStage.REVIEW and not saved.busy and saved.error is not None


def test_scan_results_appear_with_the_reconstruction_results() -> None:
    case = _with_scan(_case(), ALERT_RESPONSE)
    text = reconstruction_results(case).crash_alert
    assert text is not None and "possible collision at 2.00 s" in text and "for review only" in text
    empty = reconstruction_results(_with_scan(_case(), {**ALERT_RESPONSE, "proposals": []})).crash_alert
    assert empty is not None and "does not show that no crash happened" in empty
    assert reconstruction_results(_case()).crash_alert is None


def test_combined_report_uses_the_scan_only_as_a_reconstruction_proposal() -> None:
    # No video analysis yet: the scan is the only evidence, offered as a proposal with its source frame.
    rows = _rows(_with_scan(_case(), ALERT_RESPONSE), None)
    collision = rows["Did a collision happen?"]
    assert collision.answer.startswith("Possible contact proposed") and collision.method == RECONSTRUCTION_MODEL
    assert collision.agreement == "one_model" and collision.citation is not None and collision.citation.frame == 60
    assert "crash-alert scan" in collision.cross_check
    assert rows["Fault status (advisory)"].method != RECONSTRUCTION_MODEL
    # The video analysis reports no collision: the difference is shown, never resolved.
    rows = _rows(_with_scan(_case(), ALERT_RESPONSE), _report(contact=False))
    collision = rows["Did a collision happen?"]
    assert collision.agreement == "differ" and "possible collision at 2.00 s" in collision.cross_check
    # The video analysis reports contact: Gemini stays the owner of this question.
    rows = _rows(_with_scan(_case(), ALERT_RESPONSE), _report(contact=True))
    assert rows["Did a collision happen?"].answer.startswith("Yes")
