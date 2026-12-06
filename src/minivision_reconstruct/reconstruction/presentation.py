"""Display metadata from source-bound calibration; illustrative sizes never establish measurements."""

import cv2
import numpy as np
from numpy.typing import NDArray

from minivision_reconstruct.domain.models import CalibrationDocument
from minivision_reconstruct.reconstruction.models import ReconstructionError, ReplayBundle, ReplayPresentation


def matrix_rows(matrix: NDArray[np.float64]) -> tuple[tuple[float, float, float], ...]:
    """Serialize one three-by-three projection without losing its coordinate scale."""
    return tuple((float(row[0]), float(row[1]), float(row[2])) for row in matrix)


def presentation_metadata(calibration: CalibrationDocument, bundle: ReplayBundle) -> ReplayPresentation:
    """Recognize image normalization and estimate a stable symbol width from available car boxes."""
    matrix: NDArray[np.float64] = np.asarray(calibration.homography, dtype=np.float64)
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ReconstructionError(f"Calibration '{calibration.calibration_id}' must provide a finite three-by-three presentation matrix.")
    scale: float = float(matrix[0, 0])
    unit_factor: float = 0.3048 if calibration.world_unit == "ft" else 1.0
    image_to_scene: NDArray[np.float64] = np.diag([unit_factor, unit_factor, 1.0]) @ matrix
    try:
        scene_to_image: NDArray[np.float64] = np.linalg.inv(image_to_scene)
    except np.linalg.LinAlgError as error:
        raise ReconstructionError(f"Calibration '{calibration.calibration_id}' has a singular presentation matrix: {matrix_rows(image_to_scene)}.") from error
    image_normalization: bool = (
        calibration.mode == "non_metric"
        and matrix[2, 2] != 0
        and scale / matrix[2, 2] > 0
        and np.allclose(matrix, np.diag([scale, scale, matrix[2, 2]]), rtol=1e-6, atol=1e-9)
    )
    if image_normalization:
        return ReplayPresentation(coordinate_space="image_plane", vehicle_width=None, image_to_scene=matrix_rows(image_to_scene), scene_to_image=matrix_rows(scene_to_image))
    excluded: set[tuple[int, int]] = {
        (item.source_frame, item.track_id)
        for item in bundle.quality.observation_flags
        if "outside_validity_area" in item.flags or "outside_mapped_road" in item.flags
    } if bundle.quality is not None else set()
    widths: list[float] = []
    for item in bundle.observations:
        if item.class_name != "car" or item.bbox is None or item.position is None:
            continue
        if (item.source_frame, item.track_id) in excluded:
            continue
        x1, _y1, x2, y2 = item.bbox
        edge: NDArray[np.float64] = np.asarray([[[x1, y2], [x2, y2]]], dtype=np.float64)
        projected: NDArray[np.float64] = cv2.perspectiveTransform(edge, matrix)[0]
        width: float = float(np.linalg.norm(projected[1] - projected[0]))
        if np.isfinite(width) and width > 0:
            widths.append(width)
    typical: float | None = float(np.median(widths)) * unit_factor if len(widths) >= 5 else None
    return ReplayPresentation(coordinate_space="road_plane", vehicle_width=typical, image_to_scene=matrix_rows(image_to_scene), scene_to_image=matrix_rows(scene_to_image))
