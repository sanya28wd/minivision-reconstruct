"""Stream case video into immutable, source-hash-bound OCR artifacts and temporal context."""

from datetime import UTC, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import cv2
from numpy import uint8
from numpy.typing import NDArray
from pydantic import TypeAdapter

from minivision_reconstruct.domain.models import EvidenceManifest, FrameRate
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.ocr.engine import TesseractConnector
from minivision_reconstruct.ocr.models import OcrConfig, OcrConsensus, OcrError, OcrManifest, OcrReading
from minivision_reconstruct.ocr.parsing import normalize_text, parse_fields
from minivision_reconstruct.ocr.voting import temporal_consensus
from minivision_reconstruct.reconstruction.models import ArtifactHash, require_child, require_identifier
from minivision_reconstruct.reconstruction.storage import read_record, read_records, verify_hash, write_record
from minivision_reconstruct.video.reader import iter_frames


def extract_case_ocr(cases_root: Path, case_id: str, run_id: str, config_path: Path, view_id: str) -> Path:
    """Process configured source-time samples and ROIs locally; originals and existing runs remain untouched."""
    require_identifier(case_id, "case ID")
    require_identifier(run_id, "OCR run")
    require_identifier(view_id, "source view")
    case = require_child(cases_root.resolve() / case_id, cases_root.resolve())
    evidence = TypeAdapter(EvidenceManifest).validate_json((case / "metadata/evidence_manifest.json").read_bytes())
    if evidence.case_id != case_id or evidence.frame_rate_numerator is None or evidence.frame_rate_denominator is None:
        raise OcrError(f"Case '{case_id}' needs matching evidence metadata and an explicit frame rate for OCR.")
    source = require_child(cases_root.resolve() / evidence.preserved_relative_path, case)
    verify_hash(source, evidence.preserved_sha256)
    config = read_record(config_path, OcrConfig)
    config_bytes = config_path.read_bytes()
    config_hash = sha256_file(config_path)
    implementation_paths = tuple(
        Path(__file__).parent / name for name in ("engine.py", "models.py", "parsing.py", "pipeline.py", "voting.py")
    )
    implementation_hashes = {path.name: sha256_file(path) for path in implementation_paths}
    root = case / "analysis/ocr"
    root.mkdir(parents=True, exist_ok=True)
    destination = root / run_id
    if destination.exists():
        raise OcrError(f"OCR run '{destination}' already exists. Select a new run ID.")
    engine = TesseractConnector(config)
    readings: list[OcrReading] = []
    sampled: list[int] = []
    next_time = 0.0
    count = 0
    rate = FrameRate(evidence.frame_rate_numerator, evidence.frame_rate_denominator)
    with TemporaryDirectory(prefix=".ocr-", dir=root) as temporary:
        staged = Path(temporary)
        with (staged / "readings.jsonl").open("x", encoding="utf-8") as stream:
            for frame in iter_frames(source, rate):
                count += 1
                if frame.timestamp_seconds + 1e-6 < next_time:
                    continue
                next_time += config.sample_interval_seconds
                sampled.append(frame.number)
                height, width = frame.image.shape[:2]
                for region in config.regions:
                    x1, y1, x2, y2 = (
                        round(value * dimension)
                        for value, dimension in zip(region.bounds, (width, height, width, height), strict=True)
                    )
                    crop = frame.image[y1:y2, x1:x2]
                    if crop.size == 0:
                        raise OcrError(f"OCR region '{region.region_id}' is empty at source frame {frame.number}.")
                    image = cast(
                        NDArray[uint8],
                        cv2.resize(
                            crop, None, fx=config.resize_factor, fy=config.resize_factor, interpolation=cv2.INTER_CUBIC
                        ),
                    )
                    scale_x, scale_y = image.shape[1] / crop.shape[1], image.shape[0] / crop.shape[0]
                    for text, confidence, box in engine.recognize(image, region.page_segmentation_mode):
                        reading = OcrReading(
                            reading_id=f"{run_id}-{frame.number}-{region.region_id}-{len(readings)}",
                            view_id=view_id,
                            source_video_sha256=evidence.preserved_sha256,
                            source_frame=frame.number,
                            source_time=frame.timestamp_seconds,
                            timestamp_source=frame.timestamp_source,
                            region_id=region.region_id,
                            bbox=(
                                x1 + round(box[0] / scale_x),
                                y1 + round(box[1] / scale_y),
                                x1 + round(box[2] / scale_x),
                                y1 + round(box[3] / scale_y),
                            ),
                            raw_text=text,
                            normalized_text=normalize_text(text),
                            confidence=confidence,
                            fields=parse_fields(text, region.purpose),
                            status="PROPOSED_BY_SYSTEM",
                        )
                        stream.write(reading.model_dump_json() + "\n")
                        readings.append(reading)
        if count != evidence.decoded_frame_count:
            raise OcrError(
                f"OCR decoded {count} frames, but source metadata records {evidence.decoded_frame_count}: {source}"
            )
        consensus = temporal_consensus(tuple(readings), config)
        (staged / "context.json").write_text(
            json.dumps(
                {"schema_version": "1.0", "context": [item.model_dump(mode="json") for item in consensus]},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (staged / "config.json").write_bytes(config_bytes)
        verify_hash(source, evidence.preserved_sha256)
        verify_hash(config_path, config_hash)
        for path in implementation_paths:
            verify_hash(path, implementation_hashes[path.name])
        manifest = OcrManifest(
            schema_version="1.0",
            case_id=case_id,
            run_id=run_id,
            view_id=view_id,
            source_video_sha256=evidence.preserved_sha256,
            source_frame_count=count,
            config_sha256=config_hash,
            engine_version=engine.version,
            pipeline_version="0.1.0+ocr-1",
            implementation_hashes=implementation_hashes,
            language_model_hashes=engine.model_hashes,
            sampled_frames=tuple(sampled),
            reading_count=len(readings),
            created_at=datetime.now(UTC).isoformat(),
            limitations=(
                "OCR text is unverified visual evidence, not an authoritative timestamp or road-rule record.",
                "Engine confidence and repeated readings are not calibrated probabilities of correctness.",
                "Raw text is retained; missing text, weak support and conflicting readings remain explicit.",
                "Speed limits are sign context only; no vehicle speed or speeding is inferred.",
                "No licence-plate, face, driver, or owner identification is performed.",
            ),
            artifacts=tuple(
                ArtifactHash(filename=path.name, sha256=sha256_file(path)) for path in sorted(staged.iterdir())
            ),
        )
        write_record(staged / "manifest.json", manifest)
        staged.rename(destination)
    return destination


def load_ocr_run(
    directory: Path, source_sha256: str
) -> tuple[OcrManifest, tuple[OcrReading, ...], tuple[OcrConsensus, ...]]:
    """Verify artifacts and source binding before including any OCR evidence in a view or export."""
    manifest = read_record(directory / "manifest.json", OcrManifest)
    if manifest.source_video_sha256 != source_sha256:
        raise OcrError("The OCR run belongs to different source footage.")
    names = [item.filename for item in manifest.artifacts]
    if len(names) != len(set(names)) or not {"readings.jsonl", "context.json", "config.json"} <= set(names):
        raise OcrError("The OCR manifest must bind its readings, temporal context and configuration exactly once.")
    for item in manifest.artifacts:
        verify_hash(require_child(directory / item.filename, directory), item.sha256)
    verify_hash(directory / "config.json", manifest.config_sha256)
    readings = read_records(directory / "readings.jsonl", OcrReading)
    context = TypeAdapter(tuple[OcrConsensus, ...]).validate_python(
        json.loads((directory / "context.json").read_bytes())["context"]
    )
    if len(readings) != manifest.reading_count or any(
        reading.source_video_sha256 != source_sha256
        or reading.view_id != manifest.view_id
        or reading.source_frame not in manifest.sampled_frames
        or reading.source_frame >= manifest.source_frame_count
        for reading in readings
    ):
        raise OcrError("The OCR readings do not match their source-bound manifest.")
    indexed = {reading.reading_id: reading for reading in readings}
    if len(indexed) != len(readings):
        raise OcrError("The OCR run contains duplicate reading IDs.")
    for consensus in context:
        for alternative in consensus.alternatives:
            if any(identity not in indexed for identity in alternative.reading_ids):
                raise OcrError("Temporal OCR context cites an unknown reading ID.")
            cited = tuple(indexed[identity] for identity in alternative.reading_ids)
            if (
                tuple(reading.source_frame for reading in cited) != alternative.source_frames
                or tuple(reading.source_time for reading in cited) != alternative.source_times
                or any(reading.region_id != consensus.region_id for reading in cited)
            ):
                raise OcrError("Temporal OCR citations differ from the raw source observations.")
    return manifest, readings, context
