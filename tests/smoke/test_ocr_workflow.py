"""Real local OCR smoke: video -> source citations -> temporal conflicts -> tamper refusal."""

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from minivision_reconstruct.evidence.case_store import ingest_case
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.ocr.models import OcrError
from minivision_reconstruct.ocr.parsing import parse_fields
from minivision_reconstruct.ocr.pipeline import extract_case_ocr, load_ocr_run
from minivision_reconstruct.reconstruction.models import ReconstructionError


def test_local_ocr_preserves_time_routes_votes_and_conflicting_signs(tmp_path: Path) -> None:
    source = tmp_path / "ocr-source.avi"
    writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*"MJPG"), 2, (1200, 360))
    assert writer.isOpened()
    for frame in range(6):
        image = np.full((360, 1200, 3), 255, dtype=np.uint8)
        cv2.putText(image, f"12:00:{frame // 2:02}", (30, 85), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(
            image, "E311 Dubai North Exit 12", (30, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (0, 0, 0), 3, cv2.LINE_AA
        )
        cv2.putText(
            image, "80" if frame < 4 else "60", (30, 300), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 3, cv2.LINE_AA
        )
        writer.write(image)
    writer.release()
    original_hash = sha256_file(source)
    cases = tmp_path / "cases"
    ingest_case(source, cases, "ocr-smoke", "ffprobe")
    config = json.loads(Path("configs/ocr.json").read_bytes())
    config.update(
        {
            "sample_interval_seconds": 0.5,
            "regions": [
                {"region_id": "clock", "purpose": "timestamp", "bounds": [0, 0, 1, 0.3], "page_segmentation_mode": 7},
                {
                    "region_id": "sign",
                    "purpose": "road_context",
                    "bounds": [0, 0.3, 1, 0.6],
                    "page_segmentation_mode": 7,
                },
                {
                    "region_id": "limit",
                    "purpose": "speed_limit",
                    "bounds": [0, 0.65, 0.3, 0.95],
                    "page_segmentation_mode": 7,
                },
            ],
        }
    )
    path = tmp_path / "ocr.json"
    path.write_text(json.dumps(config))
    output = extract_case_ocr(cases, "ocr-smoke", "ocr-001", path, "fixed-camera-1")
    manifest, readings, context = load_ocr_run(output, original_hash)
    assert manifest.sampled_frames == tuple(range(6))
    assert manifest.language_model_hashes.keys() == {"eng", "ara"}
    assert any(
        item.field == "route"
        and item.state == "supported"
        and any(choice.value == "E311" for choice in item.alternatives)
        for item in context
    )
    assert any(item.field == "speed_limit" and item.state == "conflicting" for item in context)
    assert any(
        item.field == "timestamp" and item.state == "supported" and len(item.alternatives) == 1 for item in context
    )
    assert all(
        reading.view_id == "fixed-camera-1" and reading.source_time == reading.source_frame / 2 for reading in readings
    )
    assert sha256_file(source) == original_hash
    assert {field.value for field in parse_fields("دبي E٣١١ مخرج ١٢", "road_context")} >= {"Dubai", "E311", "12"}
    assert not any(field.kind == "speed_limit" for field in parse_fields("80", "road_context"))
    with pytest.raises(OcrError, match="different source"):
        load_ocr_run(output, "0" * 64)
    with (output / "readings.jsonl").open("ab") as stream:
        stream.write(b"{}\n")
    with pytest.raises(ReconstructionError, match="Integrity mismatch"):
        load_ocr_run(output, original_hash)
