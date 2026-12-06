"""The display-only road photo: median background, horizon cut-off and placement bounds."""

import numpy as np

from integration.tools_worker.ground import _usable_rows, build_ground


def frames(count: int = 10) -> list[np.ndarray]:
    out = []
    for i in range(count):
        image = np.full((120, 160, 3), 90, np.uint8)
        image[60 + i % 3 : 70 + i % 3, (i * 13) % 140 : (i * 13) % 140 + 15] = 250  # a "moving car"
        out.append(image)
    return out


def test_image_plane_scale_keeps_the_whole_image_and_removes_moving_objects() -> None:
    images = frames()
    png, meta = build_ground(lambda i: images[i], len(images), np.diag([0.01, 0.01, 1.0]))
    assert meta["rectified"] is False
    assert np.allclose(meta["bounds"], [0, 0, 1.59, 1.19], atol=0.02)
    assert png.startswith(b"\x89PNG")


def test_perspective_drops_rows_near_the_horizon() -> None:
    # Horizon at row 25: rows just below it stretch without limit and are cut off.
    top, bottom = _usable_rows(np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0.02, -0.5]]), 160, 120)
    assert 25 < top < 120 and bottom == 120
    images = frames()
    _, meta = build_ground(lambda i: images[i], len(images), np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0.02, -0.5]]))
    assert meta["rectified"] is True


def test_quick_setup_photo_is_clipped_to_the_zone_around_the_clicked_corners() -> None:
    from integration.tools_worker.ground import focus_box

    focus = focus_box([(0, 0), (1, 0), (1, 4), (0, 4)])
    assert focus == (-10.0, -10.0, 11.0, 14.0)
    images = frames()
    homography = np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0.02, -0.5]])
    # This camera sees ground y from about 63 outward; keep only a box inside that view.
    _, meta = build_ground(lambda i: images[i], len(images), homography, (0.0, 65.0, 5.0, 80.0))
    x1, y1, x2, y2 = meta["bounds"]
    assert x1 >= 0.0 and y1 >= 65.0 and x2 <= 5.0 and y2 <= 80.0


def test_a_far_reference_row_keeps_more_of_the_far_road() -> None:
    homography = np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0.02, -0.5]])
    default_top, _ = _usable_rows(homography, 160, 120)
    far_top, _ = _usable_rows(homography, 160, 120, reference_row=60)
    assert far_top < default_top


def test_traffic_mask_drops_areas_no_road_user_crossed() -> None:
    from integration.tools_worker.ground import traffic_mask

    # Road users only in the upper half; a caption band at the bottom is never crossed.
    feet = [(float(x), float(y)) for x in range(20, 140, 10) for y in (20, 40, 55)]
    mask = traffic_mask(feet, [], 160, 120)
    assert mask is not None and mask[40, 80] == 255 and mask[110, 80] == 0
    assert traffic_mask(feet[:5], [], 160, 120) is None
