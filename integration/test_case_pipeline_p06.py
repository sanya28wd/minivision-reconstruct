"""Phase 6 worker operations: crash_window and camera_profile, called as the app calls them (JSON on stdin)."""

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CASE = "case-" + "ab" * 16


@pytest.fixture()
def env(tmp_path):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg/ffprobe not on PATH")
    sys.path[:0] = [str(REPO / "src"), str(REPO)]
    from minivision_reconstruct.incident.staged_fixture import create_incident_case
    cases, evidence, exports, profiles = (tmp_path / n for n in ("cases", "evidence", "exports", "profiles"))
    for p in (cases, evidence, exports, profiles):
        p.mkdir()
    create_incident_case(cases, CASE, "rear_end", 1, 0.0, ffmpeg, ffprobe)
    sha = json.loads((cases / CASE / "metadata/evidence_manifest.json").read_text())["preserved_sha256"]
    variables = {**os.environ, "PYTHONPATH": f"{REPO}{os.pathsep}{REPO / 'src'}",
                 "INCIDENTDESK_CASES_ROOT": str(cases), "INCIDENT_EVIDENCE_DIR": str(evidence), "INCIDENTDESK_EVIDENCE_EXPORTS_ROOT": str(exports),
                 "INCIDENTDESK_DETECTOR_CONFIG": str(REPO / "configs/yolov8n_tracking.json"), "INCIDENTDESK_TRACKER_CONFIG": str(REPO / "configs/botsort_p03_noreid_nofuse.json"),
                 "INCIDENTDESK_MOVEMENT_CONFIG": str(REPO / "configs/movement.json"), "INCIDENTDESK_INCIDENT_CONFIG": str(REPO / "configs/incident.json"),
                 "INCIDENTDESK_IMAGE_INCIDENT_CONFIG": str(REPO / "configs/incident_image.json"), "INCIDENTDESK_OCR_CONFIG": str(REPO / "configs/ocr.json"),
                 "RECONSTRUCTION_FFMPEG": ffmpeg, "RECONSTRUCTION_FFPROBE": ffprobe,
                 "INCIDENTDESK_CRASH_WINDOW_DETECTOR_CONFIG": str(REPO / "configs/yolov8n_tracking.json"),
                 "INCIDENTDESK_CRASH_WINDOW_TRACKER_CONFIG": str(REPO / "configs/botsort_p03_noreid_nofuse.json"),
                 "INCIDENTDESK_CRASH_WINDOW_CONTACT_CONFIG": str(REPO / "configs/contact_identity.json"), "INCIDENTDESK_CAMERA_PROFILES_ROOT": str(profiles)}
    return {"vars": variables, "sha": sha, "cases": cases, "profiles": profiles}


def call(env, operation, parameters, operation_id=None, calibration_revision=None, sha=None, variables=None):
    body = {"case_id": CASE, "operation_id": str(operation_id or uuid.uuid4()), "sha256": sha or env["sha"], "tracking_run": None,
            "calibration_revision": calibration_revision, "parameters": parameters}
    return subprocess.run([sys.executable, "-m", "integration.case_pipeline", operation], input=json.dumps(body), text=True,
                          capture_output=True, cwd=REPO, env=variables or env["vars"], timeout=900)


def test_crash_window_operation_is_idempotent_and_validates(env):
    op = uuid.uuid4()
    first = call(env, "crash_window", {"crash_time_seconds": 3.0, "crash_time_source": "officer", "before_seconds": 1, "after_seconds": 1}, op)
    assert first.returncode == 0, first.stderr[-2000:]
    out = json.loads(first.stdout)
    assert out["crash_window_run"] == "crash-window-" + op.hex and out["crash_time_source"] == "officer"
    again = call(env, "crash_window", {"crash_time_seconds": 3.0, "crash_time_source": "officer", "before_seconds": 1, "after_seconds": 1}, op)
    assert again.returncode == 0 and json.loads(again.stdout) == out          # same operation: same answer, nothing re-run
    bad = call(env, "crash_window", {"crash_time_seconds": 3.0, "crash_time_source": "guess"})
    assert bad.returncode != 0 and "officer or alert_model" in bad.stderr
    outside = call(env, "crash_window", {"crash_time_seconds": 9999.0, "crash_time_source": "officer"})
    assert outside.returncode != 0 and "outside the uploaded clip" in outside.stderr


def test_camera_profile_lookup_and_save_require_reviewed_calibration(env):
    look = call(env, "camera_profile", {"action": "lookup"})
    assert look.returncode == 0, look.stderr[-2000:]
    assert json.loads(look.stdout) == {"profile": None, "checks": [], "applied": False}
    refused = call(env, "camera_profile", {"action": "save", "camera_label": "Junction 4", "reviewer": "test"})
    assert refused.returncode != 0 and "reviewed calibration" in refused.stderr
    revision = sorted((env["cases"] / CASE / "analysis/calibration").glob("revision-*"))[0].name
    saved = call(env, "camera_profile", {"action": "save", "camera_label": "Junction 4", "reviewer": "test"}, calibration_revision=revision)
    assert saved.returncode == 0, saved.stderr[-2000:]
    assert json.loads(saved.stdout)["created"] is True
    found = json.loads(call(env, "camera_profile", {"action": "lookup"}).stdout)
    assert found["profile"]["camera_label"] == "Junction 4" and found["applied"] is False and found["checks"][0]["status"] == "match"


# ---------------------------------------------------------------- P06-03 / P06-04 failure modes

WINDOW = {"crash_time_seconds": 3.0, "crash_time_source": "officer", "before_seconds": 1, "after_seconds": 1}


def test_wrong_source_hash_is_refused_by_both_operations(env):
    for operation, parameters in (("crash_window", WINDOW), ("camera_profile", {"action": "lookup"})):
        r = call(env, operation, parameters, sha="0" * 64)
        assert r.returncode != 0 and "does not match the original uploaded video" in r.stderr


def test_unconfigured_server_refuses(env):
    bare = {k: v for k, v in env["vars"].items() if not k.startswith(("INCIDENTDESK_CRASH_WINDOW", "INCIDENTDESK_CAMERA_PROFILES"))}
    assert "not configured" in call(env, "crash_window", WINDOW, variables=bare).stderr
    assert "not configured" in call(env, "camera_profile", {"action": "lookup"}, variables=bare).stderr


def test_malformed_crash_window_parameters_are_explained(env):
    for bad in ({"crash_time_source": "officer"}, {**WINDOW, "crash_time_seconds": "soon"}, {**WINDOW, "after_seconds": "nan"},
                {**WINDOW, "before_seconds": 0}, {**WINDOW, "after_seconds": 31}):
        r = call(env, "crash_window", bad)
        assert r.returncode != 0 and ("numbers of seconds" in r.stderr or "0-30 s" in r.stderr), (bad, r.stderr[-300:])
    assert "lookup or save" in call(env, "camera_profile", {"action": "delete"}).stderr


def test_replay_under_changed_configuration_is_rejected_as_stale(env, tmp_path):
    op = uuid.uuid4()
    assert call(env, "crash_window", WINDOW, op).returncode == 0
    tracker = json.loads((REPO / "configs/botsort_p03_noreid_nofuse.json").read_text())
    tracker["track_high_thresh"] = 0.2
    changed = tmp_path / "tracker-changed.json"; changed.write_text(json.dumps(tracker))
    variables = {**env["vars"], "INCIDENTDESK_CRASH_WINDOW_TRACKER_CONFIG": str(changed)}
    # the operation journal or the run manifest must refuse; the stored run is never reported as made by the new setting
    r = call(env, "crash_window", WINDOW, op, variables=variables)
    assert r.returncode != 0
    run = env["cases"] / CASE / "analysis/tracks" / ("crash-window-" + op.hex)
    assert json.loads((run / "run_manifest.json").read_text())["tracker_configuration"]["track_high_thresh"] != 0.2


def test_saving_the_same_view_twice_does_not_duplicate_the_profile(env):
    revision = sorted((env["cases"] / CASE / "analysis/calibration").glob("revision-*"))[0].name
    first = json.loads(call(env, "camera_profile", {"action": "save", "camera_label": "J4", "reviewer": "t"}, calibration_revision=revision).stdout)
    second = json.loads(call(env, "camera_profile", {"action": "save", "camera_label": "J4", "reviewer": "t"}, calibration_revision=revision).stdout)
    assert first["created"] is True and second["created"] is False
    assert len(list(env["profiles"].glob("camera-*"))) == 1


def test_build_crash_time_is_optional_and_validated():
    sys.path[:0] = [str(REPO / "src"), str(REPO)]
    from types import SimpleNamespace
    from integration.case_pipeline import Request, crash_contact
    evidence = SimpleNamespace(duration_seconds=10.0)
    def request(parameters):
        return Request.model_validate({"case_id": CASE, "operation_id": str(uuid.uuid4()), "sha256": "a" * 64, "tracking_run": None,
                                       "calibration_revision": None, "parameters": parameters})
    assert crash_contact(request({}), evidence) is None
    assert crash_contact(request({"crash_time_seconds": 4.2, "crash_time_source": "officer"}), evidence) == (4.2, "officer")
    for bad in ({"crash_time_seconds": 4.2}, {"crash_time_seconds": "x", "crash_time_source": "officer"},
                {"crash_time_seconds": 99, "crash_time_source": "alert_model"}, {"crash_time_seconds": "nan", "crash_time_source": "officer"}):
        with pytest.raises(ValueError):
            crash_contact(request(bad), evidence)


def test_lookup_offers_the_reviewed_calibration_points_but_never_applies_them(env):
    revision_dir = sorted((env["cases"] / CASE / "analysis/calibration").glob("revision-*"))[0]
    unreviewed = call(env, "camera_profile", {"action": "save", "camera_label": "J4", "reviewer": "t"}, calibration_revision=revision_dir.name)
    assert unreviewed.returncode == 0, unreviewed.stderr[-2000:]
    assert json.loads(call(env, "camera_profile", {"action": "lookup"}).stdout)["profile"]["calibration"] is None   # never offered
    shutil.rmtree(env["profiles"]); env["profiles"].mkdir()
    (revision_dir / "quality_review.json").write_text("{}")                 # the save step only checks that a review exists
    saved = call(env, "camera_profile", {"action": "save", "camera_label": "J4", "reviewer": "t"}, calibration_revision=revision_dir.name)
    assert saved.returncode == 0 and json.loads(saved.stdout)["review_state"] == "reviewed"
    found = json.loads(call(env, "camera_profile", {"action": "lookup"}).stdout)
    assert found["applied"] is False
    offered = found["profile"]["calibration"]
    document = json.loads((revision_dir / "calibration.json").read_text())
    assert offered["control_points"] == document["control_points"] and offered["validation_points"] == document["validation_points"]
    assert offered["source_case"] == CASE and offered["mode"] == document["mode"]
    # the file it came from changed: nothing is offered
    (revision_dir / "calibration.json").write_text(json.dumps({**document, "validation_tolerance": 99.0}))
    assert json.loads(call(env, "camera_profile", {"action": "lookup"}).stdout)["profile"]["calibration"] is None


# ---------------------------------------------------------------- P05-02b automatic calibration on long recordings

def test_auto_calibration_refuses_recordings_shorter_than_validated(env):
    r = call(env, "camera_profile", {"action": "auto_calibrate", "camera_label": "J4", "reviewer": "t"})
    assert r.returncode != 0 and "at least 15 minutes" in r.stderr


def _synthetic_extract(folder, size=(1920, 1080)):
    """Straight vehicle paths toward two orthogonal vanishing points (main road + crossing traffic), as an extract."""
    import numpy as np
    folder.mkdir(parents=True)
    pp = np.array(size, float) / 2
    vp1, vp2 = pp + (300.0, -2000.0), pp + (-6000.0, 400.0)         # (vp1-pp).(vp2-pp) < 0: f = sqrt(-dot)
    rows, tid = [], 0
    for vp, n in ((vp1, 40), (vp2, 40)):
        for k in range(n):
            start = np.array([100.0 + 1700.0 * k / n, 1050.0]) if vp is vp1 else np.array([1900.0, 400.0 + 600.0 * k / n])
            for i in range(40):
                p = start + (vp - start) * (0.012 * i)
                rows.append({"frame": i, "time": i / 12.5, "id": tid, "cls": 2, "conf": 0.9, "box": [0, 0, 1, 1], "foot": [float(p[0]), float(p[1])]})
            tid += 1
    (folder / "tracks.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    np.save(folder / "edges.npy", np.zeros((0, 5), np.float32))
    (folder / "meta.json").write_text(json.dumps({"fps": 25.0, "size": list(size), "step": 2, "frames_processed": 11250, "last_frame": 22499, "edges": 0}))
    return vp1, vp2, pp


def test_auto_calibrate_offers_relative_geometry_and_never_metric(tmp_path, monkeypatch):
    sys.path[:0] = [str(REPO / "src"), str(REPO)]
    import math
    from types import SimpleNamespace
    import numpy as np
    from integration import case_pipeline as cp
    from minivision_reconstruct.camera_profiles import latest_profiles
    calls = []
    def fake_extract(video, weights, output, device=None):
        calls.append(output); _synthetic_extract(output)
        return json.loads((output / "meta.json").read_text())
    monkeypatch.setattr(cp.auto_calibration, "extract", fake_extract)
    profiles = tmp_path / "profiles"; profiles.mkdir(); case = tmp_path / "case"; case.mkdir()
    settings = SimpleNamespace(camera_profiles=profiles, repository=REPO, cases=tmp_path)
    evidence = SimpleNamespace(duration_seconds=1200.0, preserved_relative_path="case/original.mp4")
    request = cp.Request.model_validate({"case_id": CASE, "operation_id": str(uuid.uuid4()), "sha256": "a" * 64, "tracking_run": None,
                                         "calibration_revision": None, "parameters": {"action": "auto_calibrate", "camera_label": "Ring road", "reviewer": "t"}})
    frames = [np.full((1080, 1920, 3), 90, np.uint8)]
    out = cp.auto_calibrate(request, settings, case, evidence, frames)
    assert out["applied"] is False and out["created"] is True
    summary = out["auto_calibration"]
    assert summary["status"] == "calibrated" and summary["relative_only"] is True and summary["metric_claims_permitted"] is False
    vp1, vp2, pp = _synthetic_extract(tmp_path / "expected")
    assert math.isclose(summary["focal_px"], math.sqrt(-float(np.dot(vp1 - pp, vp2 - pp))), rel_tol=0.02)
    [profile] = latest_profiles(profiles)
    assert profile.geometry.source == "auto_relative" and profile.geometry.metric_claims_permitted is False
    assert profile.review_state == "unreviewed" and "highway" in profile.geometry.status_label
    assert cp.auto_calibrate(request, settings, case, evidence, frames) == out and len(calls) == 1   # same operation: stored answer


def test_worker_auto_calibration_matches_the_evaluated_script():
    extract = REPO.parent / "outputs/accuracy-improvement/phase-5-001/P05-02b/extract-brno/session1_left"
    if not extract.exists():
        pytest.skip("Brno development extract not on this machine")
    sys.path[:0] = [str(REPO / "src"), str(REPO / "scripts")]
    from minivision_reconstruct.auto_calibration import calibrate_extract
    evaluated = {r["view"]: r for r in json.loads((extract.parents[1] / "eval/results.json").read_text())["views"]}["session1_left"]
    found = calibrate_extract(extract)
    assert found["status"] == "calibrated" and found["vp1"] == evaluated["vp1"] and found["vp2"] == evaluated["vp2"] and found["focal_px"] == evaluated["focal_px"]


def test_crash_alert_scan_writes_proposals_only_and_replays_idempotently(env):
    """P04-08 scan on the staged clip with the real adopted models (about a minute on MPS or CPU)."""
    if not all((REPO / p).is_file() for p in ("models/a6-finetune-mvit-p005.pt", "models/yolov8n.pt", "models/yolov8x.pt")):
        pytest.skip("crash-alert model files are not present")
    variables = {**env["vars"], "INCIDENTDESK_CRASH_ALERT_CONFIG": str(REPO / "configs/crash_alert_p04_08.json")}
    assert "not configured" in call(env, "crash_alert", {}).stderr  # off unless the server sets the configuration
    assert "does not match the original uploaded video" in call(env, "crash_alert", {}, sha="0" * 64, variables=variables).stderr
    op = uuid.uuid4()
    first = call(env, "crash_alert", {}, op, variables=variables)
    assert first.returncode == 0, first.stderr[-2000:]
    out = json.loads(first.stdout)
    assert out["crash_alert_run"] == "crash-alert-" + op.hex and out["producer"] == "crash-alert-p04-08" and out["windows"] >= 1
    assert all(p["event_type"] == "collision_candidate" and p["review_status"] == "proposal" for p in out["proposals"])
    run = env["cases"] / CASE / "analysis/crash_alert" / out["crash_alert_run"]
    manifest = json.loads((run / "run_manifest.json").read_text())
    assert manifest["stage1_candidates"] == out["stage1_candidates"] and manifest["proposals"] == len(out["proposals"])
    assert "does not show that no crash happened" in manifest["no_proposal_means"]
    again = call(env, "crash_alert", {}, op, variables=variables)
    assert again.returncode == 0 and json.loads(again.stdout) == out  # same operation: same answer, nothing re-run
    (run / "proposals.json").write_text((run / "proposals.json").read_text() + " ")
    assert call(env, "crash_alert", {}, op, variables=variables).returncode != 0  # altered output is refused
