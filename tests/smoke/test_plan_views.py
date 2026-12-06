"""P05-04 / P05-06: the illustrated plan across layouts, geometry states, viewports, print and export.

Every view must state its geometry (image coordinates / inferred and unmeasured / measured), keep the original camera
evidence beside the plan, draw road users at their exact source positions, and carry the state into exports.
"""

import json
from pathlib import Path
import socket

import cv2
import numpy as np
from playwright.sync_api import sync_playwright
import pytest

from minivision_reconstruct.reconstruction.demo import create_controlled_demo, create_demo_gallery
from minivision_reconstruct.reconstruction.export import export_reconstruction, geometry_state
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector

VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "tablet": {"width": 820, "height": 1180}, "phone": {"width": 390, "height": 844}}
BADGE = {"image_plane": "Image coordinates · layout required", "inferred": "Inferred layout · unmeasured", "measured": "Measured road plane"}

MOUNT = """async base => {
  document.body.innerHTML = '<div class="host"><div class="replay-root"></div></div>';
  const style = document.createElement('link'); style.rel = 'stylesheet'; style.href = base + '/assets/workspace.css'; document.head.append(style);
  await new Promise(done => { style.onload = done; style.onerror = done; });
  const mount = (await import(base + '/assets/workspace.js')).default;
  mount({parentElement:document.querySelector('.host'), data:{bundle_url:base+'/bundle',video_url:base+'/video',frame_url:base+'/frame/',reviewer:'Plan view check',seek:null},setStateValue:()=>{},setTriggerValue:()=>{}});
}"""

EXACT = """async base => {
  const r = await import(base + '/assets/renderer.js'); const bundle = await (await fetch(base + '/bundle')).json(); const index = r.indexBundle(bundle);
  const exact = bundle.observations.filter(o => o.position !== null).every(o => JSON.stringify(index.steady.get(o.track_id).get(o.source_frame).position) === JSON.stringify(o.position));
  const gaps = bundle.observations.filter(o => o.position === null).every(o => !index.steady.get(o.track_id).has(o.source_frame));
  return {exact, gaps};
}"""

INKED = """sel => { const c = document.querySelector(sel); const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let lo = 255, hi = 0; for (let i = 0; i < d.length; i += 4 * 97) { const v = d[i] + d[i+1] + d[i+2]; lo = Math.min(lo, v); hi = Math.max(hi, v); } return hi - lo; }"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def cases(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("plan-views") / "cases"
    root.mkdir()
    return (create_controlled_demo(root, "controlled-evidence", 2, 4, "ffmpeg", "ffprobe"), *create_demo_gallery(root, "ffmpeg", "ffprobe"))


def media_for(case) -> ReplayMediaConnector:
    media = ReplayMediaConnector(case.reconstruction_directory.parents[3], case.reconstruction_directory, "initial", "initial", free_port())
    media.start()
    return media


def variant_route(page, base: str, state: str) -> None:
    """Serve the same case in another geometry state (the label logic is what is under test)."""
    if state == "inferred":
        return

    def handle(route):
        bundle = json.loads(route.fetch().text())
        if state == "image_plane":
            bundle["presentation"] = {**bundle["presentation"], "coordinate_space": "image_plane", "vehicle_width": None}
        else:
            bundle["quality"] = {**bundle["quality"], "scale_verified": True}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(bundle))
    page.route(base + "/bundle", handle)


def test_every_layout_state_viewport_and_print(cases, tmp_path: Path) -> None:
    failures: list[str] = []
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        for case in cases:
            name = case.reconstruction_directory.parts[-4]
            media = media_for(case)
            try:
                for state in ("inferred", "image_plane", "measured"):
                    for view, size in VIEWPORTS.items():
                        page = browser.new_page(viewport=size)
                        errors: list[str] = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        variant_route(page, media.base_url, state)
                        page.goto(media.base_url + "/health")
                        page.evaluate(MOUNT, media.base_url)
                        page.locator(".replay-root[data-source-frame='0']").wait_for(timeout=20000)
                        page.wait_for_timeout(300)
                        tag = f"{name}/{state}/{view}"
                        badge = page.locator(".badge")
                        if badge.inner_text().strip() != BADGE[state] or not badge.is_visible():
                            failures.append(f"{tag}: state label {badge.inner_text()!r} visible={badge.is_visible()}")
                        box = badge.bounding_box()
                        if box is None or box["x"] < 0 or box["x"] + box["width"] > size["width"] + 1:
                            failures.append(f"{tag}: state label outside the screen {box}")
                        if state == "image_plane" and "Calibrate the road plane" not in page.locator(".layout-notice").inner_text():
                            failures.append(f"{tag}: image-coordinate notice missing")
                        if not page.locator(".quality-details summary").inner_text().startswith("Reconstruction quality"):
                            failures.append(f"{tag}: quality state missing")
                        for canvas in (".camera", ".road"):
                            if not page.locator(canvas).is_visible() or page.evaluate(INKED, canvas) < 30:
                                failures.append(f"{tag}: {canvas} canvas blank or hidden")
                        if view == "desktop":
                            exact = page.evaluate(EXACT, media.base_url)
                            if exact != {"exact": True, "gaps": True}:
                                failures.append(f"{tag}: positions not source-exact {exact}")
                            page.emulate_media(media="print")
                            page.wait_for_timeout(200)
                            if not page.locator(".badge").is_visible() or not page.locator(".camera").is_visible():
                                failures.append(f"{tag}: print view drops the state label or camera evidence")
                            page.emulate_media(media="screen")
                        if errors:
                            failures.append(f"{tag}: page errors {errors[:2]}")
                        if view == "phone" and state == "inferred":
                            page.screenshot(path=str(tmp_path / f"{name}-phone.png"), full_page=True)
                        page.close()
            finally:
                media.close()
        browser.close()
    assert failures == [], "\n".join(failures)


def test_export_carries_geometry_state_and_source_frame(cases, tmp_path: Path) -> None:
    case = cases[0]
    media = media_for(case)
    try:
        expected = geometry_state(media.bundle)
        destination = export_reconstruction(media, tmp_path / "export", "initial", "initial", 21, "ffmpeg", lambda done, total: None)
    finally:
        media.close()
    state = json.loads((destination / "geometry_state.json").read_text())
    assert state == expected and state["geometry"] == "Inferred layout - unmeasured" and state["scale_verified"] == "false"
    manifest = json.loads((destination / "manifest.json").read_text())
    assert "geometry_state.json" in {a["filename"] for a in manifest["artifacts"]}
    assert (destination / "quality.json").exists()
    for name in ("snapshot.png", "birds_eye_snapshot.png"):
        image = cv2.imread(str(destination / name))
        stripe = image[-44:, :, :]
        assert stripe.mean() < 90 and (stripe > 200).any(), name          # dark caption band with white text
    capture = cv2.VideoCapture(str(destination / "birds_eye.mp4"))
    ok, frame = capture.read()
    capture.release()
    assert ok and frame[-44:, :, :].mean() < 90 and (frame[-44:, :, :] > 200).any()
