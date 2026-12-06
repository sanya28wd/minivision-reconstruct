"""Top-down road photo for the replay map: a median background warped through the case calibration.

Display only. The median of evenly sampled source frames removes moving road users; the calibration
homography (image pixels -> scene units) places that background on the scene plane. Far-field rows near
the horizon are cut off because they stretch without limit. Nothing here changes evidence or positions.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

SAMPLES = 25
LONGEST_SIDE = 1600
MAX_STRETCH = 4.0  # drop far rows whose ground pixel is over 4x coarser than at the reference row
FOCUS_GROW = 2.5  # the photo may extend 2.5x the clicked area's larger side beyond it (display only)
TRAFFIC_MARGIN = 0.035  # traffic-area mask grows by this fraction of the image width
_cache: dict[tuple[str, str], tuple[bytes, bytes]] = {}
_lock = threading.Lock()


def _background(read: Callable[[int], np.ndarray], frame_count: int) -> np.ndarray:
    picks = sorted({round(i * (frame_count - 1) / max(1, SAMPLES - 1)) for i in range(SAMPLES)})
    frames = [read(i) for i in picks]
    return np.median(np.stack(frames), axis=0).astype(np.uint8)


def _usable_rows(homography: np.ndarray, width: int, height: int, reference_row: float | None = None) -> tuple[int, int]:
    """Image rows whose ground projection is finite and no more than MAX_STRETCH times coarser than the reference row.

    The reference is the far edge of the clicked calibration area when known (the plane is checked up to there), else
    the image bottom.
    """
    rows = np.arange(height, dtype=np.float64)
    columns = np.full_like(rows, width / 2)
    w = homography[2, 0] * columns + homography[2, 1] * rows + homography[2, 2]
    finite = np.sign(w) == np.sign(w[-1])
    here = cv2.perspectiveTransform(np.stack([columns, rows], 1)[None], homography)[0]
    below = cv2.perspectiveTransform(np.stack([columns, rows + 1], 1)[None], homography)[0]
    stretch = np.linalg.norm(below - here, axis=1)
    row = height - 2 if reference_row is None else int(min(height - 2, max(0, reference_row)))
    near = stretch[row] if np.isfinite(stretch[row]) and stretch[row] > 0 else np.nanmin(stretch[finite])
    usable = finite & np.isfinite(stretch) & (stretch <= MAX_STRETCH * near)
    top = height - 1
    while top > 0 and usable[top - 1]:
        top -= 1
    return top, height


def focus_box(control: list[tuple[float, float]] | None) -> tuple[float, float, float, float] | None:
    """A plane fitted to a few clicked points is only trustworthy near them: their box grown by 1.5x its larger side."""
    if not control:
        return None
    xs, ys = [p[0] for p in control], [p[1] for p in control]
    grow = FOCUS_GROW * max(max(xs) - min(xs), max(ys) - min(ys))
    return min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow


def traffic_mask(footpoints: list[tuple[float, float]], extra: list[tuple[float, float]], width: int, height: int) -> np.ndarray | None:
    """Image area where road users were tracked (plus the clicked calibration area), grown by a margin.

    Keeps the road photo to the roadway: verges, buildings and burned-in TV captions that no vehicle crosses drop out.
    """
    points = np.array(footpoints + extra, dtype=np.float32)
    if len(footpoints) < 20:
        return None
    mask = np.zeros((height, width), np.uint8)
    cv2.fillConvexPoly(mask, cv2.convexHull(points).astype(np.int32), 255)
    grow = max(3, round(TRAFFIC_MARGIN * width))
    return cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))


def build_ground(read: Callable[[int], np.ndarray], frame_count: int, homography: np.ndarray, focus: tuple[float, float, float, float] | None = None, reference_row: float | None = None, mask: np.ndarray | None = None) -> tuple[bytes, dict]:
    image = _background(read, frame_count)
    height, width = image.shape[:2]
    top, bottom = _usable_rows(homography, width, height, reference_row)
    if top >= bottom - 2:
        raise ValueError("The calibration leaves no usable road area in the camera image.")
    xs, ys = np.meshgrid(np.linspace(0, width - 1, 60), np.linspace(top, bottom - 1, 60))
    world = cv2.perspectiveTransform(np.stack([xs.ravel(), ys.ravel()], 1)[None].astype(np.float64), homography)[0]
    finite = np.isfinite(world).all(1)
    x1, y1 = world[finite].min(0)
    x2, y2 = world[finite].max(0)
    if focus is not None:
        x1, y1, x2, y2 = max(x1, focus[0]), max(y1, focus[1]), min(x2, focus[2]), min(y2, focus[3])
        if x2 <= x1 or y2 <= y1:
            raise ValueError("The calibrated area is not visible in the camera image.")
    span = max(x2 - x1, y2 - y1)
    out_w = max(2, round(LONGEST_SIDE * (x2 - x1) / span))
    out_h = max(2, round(LONGEST_SIDE * (y2 - y1) / span))
    # Output pixel (u, v) <-> scene point (x1 + u * sx, y1 + v * sy); map each back into the camera image.
    sx, sy = (x2 - x1) / out_w, (y2 - y1) / out_h
    gu, gv = np.meshgrid(np.arange(out_w) + 0.5, np.arange(out_h) + 0.5)
    points = np.stack([x1 + gu * sx, y1 + gv * sy, np.ones_like(gu)], -1)
    back = points @ np.linalg.inv(homography).T
    w = back[..., 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        u, v = back[..., 0] / w, back[..., 1] / w
    reference = np.linalg.inv(homography) @ np.append(cv2.perspectiveTransform(np.array([[[width / 2, height - 1]]], float), homography)[0, 0], 1)
    valid = (np.sign(w) == np.sign(reference[2])) & (u >= 0) & (u <= width - 1) & (v >= top) & (v <= bottom - 1)
    map_u = np.where(valid, u, -1).astype(np.float32)
    map_v = np.where(valid, v, -1).astype(np.float32)
    warped = cv2.remap(image, map_u, map_v, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    alpha = (valid * 255).astype(np.uint8)
    if mask is not None:
        alpha = np.minimum(alpha, cv2.remap(mask, map_u, map_v, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT))
    alpha = cv2.GaussianBlur(alpha, (0, 0), 3)
    encoded, png = cv2.imencode(".png", np.dstack([warped, alpha]))
    if not encoded:
        raise ValueError("Cannot encode the road photo.")
    perspective = abs(homography[2, 0]) > 1e-9 or abs(homography[2, 1]) > 1e-9
    return png.tobytes(), {
        "bounds": [float(x1), float(y1), float(x2), float(y2)],
        "rectified": bool(perspective),
        "samples": SAMPLES,
        "masked_to_traffic": mask is not None,
        "note": "Median background of sampled source frames, warped for display; not evidence.",
    }


def footpoints(tracks: Path) -> list[tuple[float, float]]:
    """Bottom-centre image points of observed road-user boxes."""
    points = []
    for line in tracks.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("state", "observed") != "observed" or row.get("bbox_y2") is None:
            continue
        points.append(((row["bbox_x1"] + row["bbox_x2"]) / 2, row["bbox_y2"]))
    return points


def typical_vehicle_width(tracks: Path, homography: np.ndarray, focus: tuple[float, float, float, float] | None = None) -> float | None:
    """Median ground width of car box bottom edges, in scene units; sizes display symbols only."""
    edges = []
    for line in tracks.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("class_name") != "car" or row.get("state", "observed") != "observed":
            continue
        pair = np.array([[[row["bbox_x1"], row["bbox_y2"]], [row["bbox_x2"], row["bbox_y2"]]]], dtype=np.float64)
        a, b = cv2.perspectiveTransform(pair, homography)[0]
        middle = (a + b) / 2
        if focus is not None and not (focus[0] <= middle[0] <= focus[2] and focus[1] <= middle[1] <= focus[3]):
            continue
        edges.append(float(np.linalg.norm(b - a)))
    return float(np.median(edges)) if len(edges) >= 5 else None


def ground_assets(key: tuple[str, str], read: Callable[[int], np.ndarray], frame_count: int, calibration: Path, tracks: Path | None = None) -> tuple[bytes, bytes]:
    with _lock:
        if key in _cache:
            return _cache[key]
    document = json.loads(calibration.read_bytes())
    homography = np.asarray(document["homography"], dtype=np.float64)
    perspective = abs(homography[2, 0]) > 1e-9 or abs(homography[2, 1]) > 1e-9
    control = document.get("control_points", [])
    focus = focus_box([(p["world_x"], p["world_y"]) for p in control]) if perspective else None
    reference_row = min(p["image_y"] for p in control) if perspective and control else None
    mask = None
    if tracks is not None:
        sample = read(0)
        clicked = [(float(p["image_x"]), float(p["image_y"])) for p in control]
        mask = traffic_mask(footpoints(tracks), clicked, sample.shape[1], sample.shape[0])
    png, meta = build_ground(read, frame_count, homography, focus, reference_row, mask)
    meta["vehicle_width"] = typical_vehicle_width(tracks, homography, focus) if tracks is not None else None
    result = (png, json.dumps(meta).encode())
    with _lock:
        if len(_cache) > 16:
            _cache.clear()
        _cache[key] = result
    return result
