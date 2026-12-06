"""The replay's crash-identity overlay reads the crash-window run named by the case record, never one the browser names."""

from __future__ import annotations

from types import SimpleNamespace

from incident_report.web.case_replay import selected_revisions

RUN = "crash-window-" + "b" * 32


def _case(crash_window: object) -> SimpleNamespace:
    result = SimpleNamespace(scene_revision="initial", marker_revision="initial", review_revision="initial",
                             incident_run=None, crash_window=crash_window)
    return SimpleNamespace(result=result)


def test_crash_window_run_comes_from_the_case_record() -> None:
    selected = selected_revisions(_case({"crash_window_run": RUN}), {"crash_window_run": "crash-window-" + "c" * 32})
    assert selected["crash_window_run"] == RUN


def test_no_crash_window_means_no_overlay_parameter() -> None:
    assert "crash_window_run" not in selected_revisions(_case(None), {"crash_window_run": RUN})
    assert "crash_window_run" not in selected_revisions(_case({"crash_window_run": "../x"}), {})
