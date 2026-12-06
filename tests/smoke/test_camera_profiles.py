"""P05-01 camera profiles: fingerprint matching, invalidation and immutable revisions."""

import cv2
import numpy as np
import pytest

from minivision_reconstruct.camera_profiles import (
    ProfileGeometry, create_profile, find_profile, fingerprint_from_frames, latest_profiles, load_profile, match_profile,
    revise, save_profile,
)


def scene(seed=0, w=640, h=360):
    rng = np.random.default_rng(seed); img = np.full((h, w, 3), 90, np.uint8)
    for _ in range(25):  # fixed structures: lane marks, kerbs, buildings
        x1, y1 = int(rng.integers(0, w)), int(rng.integers(0, h)); x2, y2 = int(rng.integers(0, w)), int(rng.integers(0, h))
        cv2.line(img, (x1, y1), (x2, y2), tuple(int(c) for c in rng.integers(150, 255, 3)), 3)
    return img


def frames(base, brightness=0, traffic_seed=1, n=9):
    rng = np.random.default_rng(traffic_seed); out = []
    for _ in range(n):
        img = cv2.convertScaleAbs(base, alpha=1.0, beta=brightness).copy()
        x, y = int(rng.integers(0, base.shape[1] - 60)), int(rng.integers(0, base.shape[0] - 30))
        cv2.rectangle(img, (x, y), (x + 60, y + 30), (20, 20, 200), -1)   # a passing car
        out.append(img)
    return out


GEOM = ProfileGeometry(source="none", metric_claims_permitted=False)


def test_same_camera_other_light_and_traffic_matches():
    base = scene(); p = create_profile("cam", frames(base), GEOM)
    m = match_profile(p, fingerprint_from_frames(frames(base, brightness=-40, traffic_seed=7)))
    assert m.status == "match" and m.score > 0.7


def test_other_camera_and_moved_camera_are_refused():
    base = scene(); p = create_profile("cam", frames(base), GEOM)
    assert match_profile(p, fingerprint_from_frames(frames(scene(seed=5)))).status == "view_changed"
    shifted = [cv2.warpAffine(f, np.float32([[1, 0, 64], [0, 1, 0]]), (640, 360), borderMode=cv2.BORDER_REPLICATE) for f in frames(base)]
    assert match_profile(p, fingerprint_from_frames(shifted)).status == "view_changed"


def test_resolution_change_is_refused():
    base = scene(); p = create_profile("cam", frames(base), GEOM)
    small = [cv2.resize(f, (320, 180)) for f in frames(base)]
    assert match_profile(p, fingerprint_from_frames(small)).status == "resolution_changed"


def test_revisions_are_immutable_and_rejected_profiles_are_not_reused(tmp_path):
    base = scene(); p = create_profile("cam", frames(base), GEOM, source_case="case-1")
    path = save_profile(tmp_path, p)
    assert load_profile(path) == p
    with pytest.raises(ValueError):
        save_profile(tmp_path, p)                       # same revision twice
    rejected = revise(p, review_state="rejected")
    save_profile(tmp_path, rejected)
    assert latest_profiles(tmp_path)[0].revision == 2
    found, checks = find_profile(tmp_path, fingerprint_from_frames(frames(base)))
    assert found is None and checks[0]["status"] == "match"


def test_small_camera_rotation_is_flagged_as_moved():
    base = scene(); p = create_profile("cam", frames(base), GEOM)
    rot = cv2.getRotationMatrix2D((320, 180), 2.0, 1.0)
    turned = [cv2.warpAffine(f, rot, (640, 360), borderMode=cv2.BORDER_REPLICATE) for f in frames(base, traffic_seed=3)]
    m = match_profile(p, fingerprint_from_frames(turned))
    assert m.status == "view_changed" and "moved" in m.reason and m.best_warp != (0, 0, 0.0, 1.0)


def test_damaged_profile_is_reported_and_does_not_block_lookup(tmp_path):
    base = scene(); save_profile(tmp_path, create_profile("cam", frames(base), GEOM))
    bad = tmp_path / "camera-0000000000000000"; bad.mkdir(); (bad / "revision-001.json").write_text("{not json")
    found, checks = find_profile(tmp_path, fingerprint_from_frames(frames(base)))
    assert found is not None and found.camera_label == "cam"
    assert [c["status"] for c in checks] == ["unreadable", "match"]
