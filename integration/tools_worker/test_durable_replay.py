"""Real renderer/filesystem recovery after losing a worker's in-memory state and final acknowledgement."""

from pathlib import Path
import json
from uuid import uuid4

from integration.tools_worker.app import create_app
from integration.tools_worker.test_worker import request
from minivision_reconstruct.reconstruction.demo import create_controlled_demo
from minivision_reconstruct.reconstruction.storage import load_bundle, revision_ids
from minivision_reconstruct.reconstruction.guidance import ReconstructionGuidance, recheck_windows


def test_scene_save_recovers_without_duplicate_revision_after_restart(tmp_path: Path) -> None:
    root = (tmp_path / "cases").resolve()
    demo = create_controlled_demo(root,"durable-synthetic",2,4,"ffmpeg","ffprobe")
    run = demo.reconstruction_directory
    identity = uuid4()
    body = {"protocol":"durable-replay-1","action":"scene_save","action_id":str(identity),"scene_revision":"initial","marker_revision":"initial","reviewer":"Synthetic recovery reviewer","reason":"Technical recovery test; not an incident determination.","document":load_bundle(run,"initial","initial").scene.model_dump(mode="json")}
    path = f"/cases/{demo.case_id}/replay/{run.name}"
    first = request(create_app(root,"test-local-token"),path,data=body)
    assert first.status_code == 200,first.text
    before = revision_ids(run,"scenes")
    recovered = request(create_app(root,"test-local-token"),path + "/completed",data=body)
    assert recovered.status_code == 200 and recovered.json() == first.json()
    (run / ".replay-actions" / identity.hex / "completed.json").unlink()
    resumed = request(create_app(root,"test-local-token"),path + "/completed",data=body)
    assert resumed.status_code == 200 and resumed.json() == first.json()
    assert revision_ids(run,"scenes") == before


def test_snapshot_recovers_the_same_atomic_png_after_restart(tmp_path: Path) -> None:
    root = (tmp_path / "cases").resolve()
    demo = create_controlled_demo(root,"snapshot-synthetic",2,4,"ffmpeg","ffprobe")
    run = demo.reconstruction_directory
    identity = uuid4()
    body = {"protocol":"durable-replay-1","action":"snapshot_request","action_id":str(identity),"scene_revision":"initial","marker_revision":"initial","reviewer":"Synthetic recovery reviewer","reason":"Technical renderer recovery check.","source_frame":21}
    path = f"/cases/{demo.case_id}/replay/{run.name}"
    first = request(create_app(root,"test-local-token"),path,data=body)
    assert first.status_code == 200,first.text
    image = run / "snapshots" / first.json()["snapshot"]
    content = image.read_bytes()
    (run / ".replay-actions" / identity.hex / "completed.json").unlink()
    resumed = request(create_app(root,"test-local-token"),path + "/completed",data=body)
    assert resumed.status_code == 200 and resumed.json() == first.json()
    assert image.read_bytes() == content and len(list((run / "snapshots").glob("*.png"))) == 1


def test_video_export_recovers_without_rerendering_and_carries_quality(tmp_path: Path) -> None:
    root = (tmp_path / "cases").resolve()
    demo = create_controlled_demo(root,"video-synthetic",2,4,"ffmpeg","ffprobe")
    run = demo.reconstruction_directory
    identity = uuid4()
    body = {"protocol":"durable-replay-1","action":"reconstruction_export","action_id":str(identity),"scene_revision":"initial","marker_revision":"initial","reviewer":"Synthetic recovery reviewer","reason":"Technical video recovery check.","source_frame":21}
    path = f"/cases/{demo.case_id}/replay/{run.name}"
    first = request(create_app(root,"test-local-token"),path,data=body)
    assert first.status_code == 200,first.text
    exported = run / "exports" / first.json()["export"]
    manifest = json.loads((exported / "manifest.json").read_bytes())
    assert "quality.json" in {artifact["filename"] for artifact in manifest["artifacts"]}
    before = (exported / "comparison.mp4").stat().st_mtime_ns
    (run / ".replay-actions" / identity.hex / "completed.json").unlink()
    resumed = request(create_app(root,"test-local-token"),path + "/completed",data=body)
    assert resumed.status_code == 200 and resumed.json() == first.json()
    assert (exported / "comparison.mp4").stat().st_mtime_ns == before


def test_report_feedback_keeps_source_timing_baseline_and_recovers_exactly(tmp_path: Path) -> None:
    root = (tmp_path / "cases").resolve()
    demo = create_controlled_demo(root,"report-guidance-synthetic",2,4,"ffmpeg","ffprobe")
    run = demo.reconstruction_directory
    original = load_bundle(run,"initial","initial")
    observation_bytes = (run / "observations.jsonl").read_bytes()
    identity = uuid4()
    guidance = {"format":"incidentdesk.reconstruction-guidance/1","source_video_sha256":original.manifest.source_video_sha256,"report_sha256":"a" * 64,"report_run_id":str(uuid4()),"producer":"synthetic technical fixture","prompt_version":"synthetic","incident_status":"Collision","created_at":"2026-11-21T00:00:00Z","cues":[{"kind":"vehicle_contact_vehicle","start_seconds":0.413,"end_seconds":0.413,"subject":"Light car","other_party":"Dark car","confidence":0.7,"description":"Contact needs review."}]}
    body = {"protocol":"durable-replay-1","action":"report_guidance","action_id":str(identity),"scene_revision":"initial","marker_revision":"initial","reviewer":"Synthetic feedback reviewer","reason":"Inspect cited evidence without accepting model identities.","guidance":guidance}
    path = f"/cases/{demo.case_id}/replay/{run.name}"
    first = request(create_app(root,"test-local-token"),path,data=body)
    assert first.status_code == 200,first.text
    result = first.json()
    saved = load_bundle(run,"initial",result["revision"])
    assert saved.markers.markers[:-1] == original.markers.markers
    marker = saved.markers.markers[-1]
    assert marker.source_frame == 10 and marker.source_time == 0.4
    assert "0.413000" in marker.note and "unreviewed" in marker.reviewer
    assert marker.position is None and marker.track_ids == ()
    assert saved.observations == original.observations
    assert (run / "observations.jsonl").read_bytes() == observation_bytes
    before = revision_ids(run,"markers")
    (run / ".replay-actions" / identity.hex / "completed.json").unlink()
    resumed = request(create_app(root,"test-local-token"),path + "/completed",data=body)
    assert resumed.status_code == 200 and resumed.json() == result
    assert revision_ids(run,"markers") == before
    assert result["independent_confirmation"] is False
    negative = ReconstructionGuidance.model_validate({**guidance,"incident_status":"No Incident","cues":[]})
    windows = recheck_windows(original,negative,1.5)
    assert len(windows) == 1 and windows[0].first_frame == 0
    assert windows[0].last_frame == original.source_frames[-1].source_frame
    refused = request(create_app(root,"test-local-token"),path,data={**body,"action_id":str(uuid4()),"guidance":{**guidance,"source_video_sha256":"b" * 64}})
    assert refused.status_code == 422
    assert revision_ids(run,"markers") == before
