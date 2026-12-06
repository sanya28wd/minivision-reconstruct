"""P05-01: versioned camera profiles, reused for known cameras and invalidated when the camera or view changes.

A profile records what a fixed camera's geometry rests on: resolution, crop and lens assumptions, the geometry source
(a reviewed manual calibration, an automatic relative calibration, or none), the image area where that geometry is
valid, and its review state. It also stores a *view fingerprint*: an edge map of the median background, which survives
lighting changes and passing traffic but not a moved, zoomed or replaced camera.

Revisions are immutable files ``<root>/<profile_id>/revision-NNN.json``; a change is a new revision.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Literal

import cv2
import numpy as np

FINGERPRINT_SIZE = (160, 90)            # width, height of the stored edge map
DEFAULT_MATCH_THRESHOLD = 0.46          # same fixed scene: best-aligned agreement (P05-01 amendment 1, development midpoint)
MOVE_GAIN_THRESHOLD = 0.04              # camera moved: a warp improves agreement by at least this (development midpoint)
ALIGN_TOLERANCE_PX = 1
# Warp search: shifts (fingerprint px), rotations (degrees) and scales about the image centre.
_WARPS = tuple((tx, ty, r, s) for tx in range(-6, 7, 2) for ty in range(-4, 5, 2) for r in (-3.0, -1.5, 0.0, 1.5, 3.0)
               for s in (0.95, 1.0, 1.05))
_IDENTITY = (0, 0, 0.0, 1.0)
GeometrySource = Literal["manual_calibration", "auto_relative", "none"]
ReviewState = Literal["unreviewed", "reviewed", "rejected"]


@dataclass(frozen=True)
class ViewFingerprint:
    width: int                       # source resolution
    height: int
    edges_png_b64: str               # FINGERPRINT_SIZE binary edge map of the median background, PNG, base64
    frames_used: int


@dataclass(frozen=True)
class ProfileGeometry:
    source: GeometrySource
    metric_claims_permitted: bool    # true only for a reviewed metric manual calibration
    calibration_sha256: str | None = None   # manual calibration document
    vp1: tuple[float, float] | None = None  # automatic relative calibration
    vp2: tuple[float, float] | None = None
    focal_px: float | None = None
    principal_point: tuple[float, float] | None = None
    status_label: str = "image space (unmeasured)"


@dataclass(frozen=True)
class CameraProfile:
    profile_id: str
    revision: int
    camera_label: str
    created_at: str
    fingerprint: ViewFingerprint
    geometry: ProfileGeometry
    validity_polygon: tuple[tuple[float, float], ...]   # image area where the geometry may be used
    crop: str = "full frame, no crop"
    lens: str = "pinhole; principal point at the image centre; no distortion model"
    review_state: ReviewState = "unreviewed"
    source_cases: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ProfileMatch:
    status: Literal["match", "resolution_changed", "view_changed"]
    score: float                     # best-aligned agreement (same fixed scene if >= threshold)
    threshold: float
    reason: str
    unwarped_score: float = 0.0      # agreement with no warp
    best_warp: tuple[float, float, float, float] = _IDENTITY   # (dx px, dy px, degrees, scale) on the fingerprint grid


# ---------------------------------------------------------------- fingerprints

def median_background(frames: Iterable[np.ndarray], limit: int = 25) -> tuple[np.ndarray, int]:
    """Median of up to ``limit`` BGR or grey frames: passing vehicles drop out, the fixed scene stays."""
    stack = []
    for image in frames:
        grey = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        stack.append(grey)
        if len(stack) >= limit:
            break
    if not stack:
        raise ValueError("no frames for a view fingerprint")
    return np.median(np.stack(stack), axis=0).astype(np.uint8), len(stack)


def _edge_map(grey: np.ndarray) -> np.ndarray:
    small = cv2.resize(grey, FINGERPRINT_SIZE, interpolation=cv2.INTER_AREA)
    small = cv2.equalizeHist(small)
    v = float(np.median(small))
    return (cv2.Canny(small, int(max(0, 0.66 * v)), int(min(255, 1.33 * v))) > 0).astype(np.uint8)


def fingerprint_from_frames(frames: Iterable[np.ndarray]) -> ViewFingerprint:
    frames = list(frames)
    height, width = frames[0].shape[:2]
    background, used = median_background(frames)
    ok, png = cv2.imencode(".png", _edge_map(background) * 255)
    if not ok:
        raise ValueError("could not encode the view fingerprint")
    return ViewFingerprint(width, height, base64.b64encode(png.tobytes()).decode("ascii"), used)


def _decode(fp: ViewFingerprint) -> np.ndarray:
    data = np.frombuffer(base64.b64decode(fp.edges_png_b64), np.uint8)
    return (cv2.imdecode(data, cv2.IMREAD_GRAYSCALE) > 0).astype(np.uint8)


def view_similarity(a: ViewFingerprint, b: ViewFingerprint, tolerance_px: int = 2) -> float:
    """Chance-corrected edge agreement (about 0 for unrelated scenes, 1 for identical ones).

    For each map: the share of its edge pixels with an edge of the other map within ``tolerance_px``, minus the share
    expected by chance (the area the other map's tolerance band covers), scaled so a perfect match is 1. The smaller of
    the two directions is returned.
    """
    ea, eb = _decode(a), _decode(b)
    kernel = np.ones((2 * tolerance_px + 1, 2 * tolerance_px + 1), np.uint8)
    da, db = cv2.dilate(ea, kernel), cv2.dilate(eb, kernel)
    na, nb = int(ea.sum()), int(eb.sum())
    if na == 0 or nb == 0:
        return 0.0

    def corrected(hit: float, band: float) -> float:
        return (hit - band) / (1.0 - band) if band < 1.0 else 0.0

    return float(min(corrected((ea & db).sum() / na, db.mean()), corrected((eb & da).sum() / nb, da.mean())))


def _agreement(ea: np.ndarray, eb: np.ndarray, tolerance_px: int) -> float:
    kernel = np.ones((2 * tolerance_px + 1, 2 * tolerance_px + 1), np.uint8)
    da, db = cv2.dilate(ea, kernel), cv2.dilate(eb, kernel)
    na, nb = int(ea.sum()), int(eb.sum())
    if na == 0 or nb == 0:
        return 0.0
    corrected = lambda hit, band: (hit - band) / (1.0 - band) if band < 1.0 else 0.0   # noqa: E731
    return float(min(corrected((ea & db).sum() / na, db.mean()), corrected((eb & da).sum() / nb, da.mean())))


def _warp(edges: np.ndarray, w: tuple[float, float, float, float]) -> np.ndarray:
    h, wd = edges.shape
    m = cv2.getRotationMatrix2D((wd / 2, h / 2), w[2], w[3]); m[:, 2] += (w[0], w[1])
    return (cv2.warpAffine(edges * 255, m, (wd, h), flags=cv2.INTER_NEAREST) > 0).astype(np.uint8)


def view_alignment(a: ViewFingerprint, b: ViewFingerprint) -> tuple[float, float, tuple[float, float, float, float]]:
    """(unwarped agreement, best agreement over small shifts/rotations/zooms, best warp), 1 px tolerance.

    The same camera aligns best with no warp; a moved or zoomed camera aligns best at its displacement; an unrelated
    scene aligns poorly under every warp.
    """
    ea, eb = _decode(a), _decode(b)
    unwarped = _agreement(ea, eb, ALIGN_TOLERANCE_PX)
    best, warp = unwarped, _IDENTITY
    for w in _WARPS:
        if w == _IDENTITY:
            continue
        s = _agreement(_warp(ea, w), eb, ALIGN_TOLERANCE_PX)
        if s > best:
            best, warp = s, w
    return unwarped, best, warp


def match_profile(profile: CameraProfile, upload: ViewFingerprint, threshold: float = DEFAULT_MATCH_THRESHOLD,
                  move_gain: float = MOVE_GAIN_THRESHOLD) -> ProfileMatch:
    fp = profile.fingerprint
    if (fp.width, fp.height) != (upload.width, upload.height):
        return ProfileMatch("resolution_changed", 0.0, threshold,
                            f"profile is {fp.width}x{fp.height}, upload is {upload.width}x{upload.height}")
    unwarped, best, warp = view_alignment(fp, upload)
    r = lambda v: round(float(v), 4)   # noqa: E731
    if best < threshold:
        return ProfileMatch("view_changed", r(best), threshold, "the fixed scene does not match the profile (different or replaced camera)",
                            r(unwarped), warp)
    if best - unwarped >= move_gain:
        return ProfileMatch("view_changed", r(best), threshold,
                            f"same scene, but the camera moved or zoomed (best alignment at shift {warp[0]},{warp[1]} px of "
                            f"{FINGERPRINT_SIZE[0]}x{FINGERPRINT_SIZE[1]}, rotation {warp[2]} deg, scale {warp[3]})", r(unwarped), warp)
    return ProfileMatch("match", r(best), threshold, "same resolution and fixed scene, no camera movement detected", r(unwarped), warp)


# ---------------------------------------------------------------- storage

def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_profile_id(camera_label: str, fingerprint: ViewFingerprint) -> str:
    digest = hashlib.sha256((camera_label + fingerprint.edges_png_b64).encode()).hexdigest()
    return "camera-" + digest[:16]


def save_profile(root: Path, profile: CameraProfile) -> Path:
    """Write an immutable revision; refuses to overwrite and requires revisions in order."""
    directory = root / profile.profile_id
    directory.mkdir(parents=True, exist_ok=True)
    existing = sorted(directory.glob("revision-*.json"))
    expected = len(existing) + 1
    if profile.revision != expected:
        raise ValueError(f"profile {profile.profile_id}: next revision must be {expected}, got {profile.revision}")
    path = directory / f"revision-{profile.revision:03d}.json"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(asdict(profile), indent=2, sort_keys=True) + "\n")
    return path


def load_profile(path: Path) -> CameraProfile:
    value = json.loads(path.read_text(encoding="utf-8"))
    value["fingerprint"] = ViewFingerprint(**value["fingerprint"])
    g = value["geometry"]
    for key in ("vp1", "vp2", "principal_point"):
        if g.get(key) is not None:
            g[key] = tuple(g[key])
    value["geometry"] = ProfileGeometry(**g)
    value["validity_polygon"] = tuple(tuple(p) for p in value["validity_polygon"])
    value["source_cases"] = tuple(value.get("source_cases", ()))
    value["notes"] = tuple(value.get("notes", ()))
    return CameraProfile(**value)


def _latest(root: Path) -> list[tuple[Path, CameraProfile | Exception]]:
    out: list[tuple[Path, CameraProfile | Exception]] = []
    for directory in sorted(p for p in root.glob("camera-*") if p.is_dir()):
        revisions = sorted(directory.glob("revision-*.json"))
        if revisions:
            try:
                out.append((revisions[-1], load_profile(revisions[-1])))
            except Exception as error:   # a damaged revision is reported, never silently used or allowed to block others
                out.append((revisions[-1], error))
    return out


def latest_profiles(root: Path) -> list[CameraProfile]:
    """Latest revision of every readable profile (damaged ones are skipped; find_profile reports them)."""
    return [p for _, p in _latest(root) if isinstance(p, CameraProfile)]


def find_profile(root: Path, upload: ViewFingerprint, threshold: float = DEFAULT_MATCH_THRESHOLD) -> tuple[CameraProfile | None, list[dict]]:
    """Best usable (not rejected) profile for an upload, plus every comparison for the audit trail."""
    checks, best = [], None
    for path, profile in _latest(root):
        if not isinstance(profile, CameraProfile):
            checks.append({"profile_id": path.parent.name, "revision": path.name, "status": "unreadable",
                           "reason": f"profile revision could not be read ({type(profile).__name__}); not used"})
            continue
        result = match_profile(profile, upload, threshold)
        checks.append({"profile_id": profile.profile_id, "revision": profile.revision, **asdict(result)})
        if result.status == "match" and profile.review_state != "rejected" and (best is None or result.score > best[1]):
            best = (profile, result.score)
    return (best[0] if best else None), checks


def revise(profile: CameraProfile, **changes) -> CameraProfile:
    """Next immutable revision with the given fields changed."""
    value = {**{f: getattr(profile, f) for f in profile.__dataclass_fields__}, **changes, "revision": profile.revision + 1, "created_at": _now()}
    return CameraProfile(**value)


def create_profile(camera_label: str, frames: list[np.ndarray], geometry: ProfileGeometry,
                   validity_polygon: tuple[tuple[float, float], ...] | None = None, source_case: str | None = None) -> CameraProfile:
    fp = fingerprint_from_frames(frames)
    polygon = validity_polygon or ((0.0, 0.0), (float(fp.width), 0.0), (float(fp.width), float(fp.height)), (0.0, float(fp.height)))
    return CameraProfile(new_profile_id(camera_label, fp), 1, camera_label, _now(), fp, geometry, polygon,
                         source_cases=(source_case,) if source_case else ())
