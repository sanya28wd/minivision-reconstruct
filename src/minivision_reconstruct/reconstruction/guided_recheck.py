"""Re-run local detections in report-selected windows, retaining candidates separately from accepted tracks.

Unmatched detections are review leads, not confirmed missing vehicles. Spatial overlaps
never establish the descriptive parties' identities or contact. No labels select windows.
"""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, TypeAdapter

from minivision_reconstruct.domain.models import DetectorProvenance, EvidenceManifest, FrameRate
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import _iou
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.workflow import _validated_records
from minivision_reconstruct.reconstruction.guidance import ReconstructionGuidance, RecheckWindow, recheck_windows
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector
from minivision_reconstruct.reconstruction.models import Artifact, ArtifactHash, Observation, ReconstructionError, ReconstructionManifest
from minivision_reconstruct.reconstruction.storage import read_record, verify_hash, write_record
from minivision_reconstruct.video.reader import iter_frames


class CandidateDetection(Artifact):
    class_name: str
    bbox: tuple[float, float, float, float]
    confidence: float = Field(ge=0, le=1)
    overlapping_track_ids: tuple[int, ...]


class RecheckFrame(Artifact):
    source_frame: int
    source_time: float
    inference_seconds: float
    detections: tuple[CandidateDetection, ...]
    unavailable_track_ids: tuple[int, ...]
    interpolated_track_ids: tuple[int, ...]


class RecheckResult(Artifact):
    format: Literal["minivision.report-guided-recheck/1"]
    source_video_sha256: str
    reconstruction_manifest_sha256: str
    guidance_sha256: str
    report_sha256: str
    detector_config_sha256: str
    detector: DetectorProvenance
    padding_seconds: float
    overlap_threshold: float
    windows: tuple[RecheckWindow, ...]
    checked_frames: int
    candidate_detections: int
    detections_without_track_overlap: int
    frames_with_unavailable_tracks: int
    review_status: Literal["unreviewed"]
    independent_confirmation: Literal[False]
    limitations: tuple[str, ...]
    artifacts: tuple[ArtifactHash, ...]


def detection_candidates(boxes: tuple[tuple[str, tuple[float, float, float, float], float], ...], observations: tuple[Observation, ...], overlap_threshold: float) -> tuple[CandidateDetection, ...]:
    """Retain all same-class spatial overlaps; ambiguous identities are never resolved by choosing one."""
    return tuple(CandidateDetection(
        class_name=name, bbox=box, confidence=confidence,
        overlapping_track_ids=tuple(sorted(row.track_id for row in observations if row.bbox is not None and row.state not in {"lost", "interpolated"} and row.class_name == name and _iou(box, row.bbox) >= overlap_threshold)),
    ) for name, box, confidence in boxes)


def run_guided_recheck(cases_root: Path, run_directory: Path, scene_revision: str, marker_revision: str, guidance_path: Path, guidance_sha256: str, detector_config_path: Path, registry: Path, output: Path, padding_seconds: float, overlap_threshold: float) -> Path:
    """Audit every source frame in report windows using explicit local weights; publish an immutable result."""
    if not 0 < overlap_threshold <= 1:
        raise ReconstructionError("Detection overlap threshold must be in (0, 1].")
    if output.exists():
        raise ReconstructionError(f"Guided recheck output already exists: '{output}'. Choose a new run directory.")
    manifest = read_record(run_directory / "manifest.json", ReconstructionManifest)
    validate_development_source(registry, manifest.source_video_sha256, "development")
    media = ReplayMediaConnector(cases_root, run_directory, scene_revision, marker_revision, 0)
    verify_hash(guidance_path, guidance_sha256)
    guidance = read_record(guidance_path, ReconstructionGuidance)
    windows = recheck_windows(media.bundle, guidance, padding_seconds)
    evidence = TypeAdapter(EvidenceManifest).validate_json((cases_root / manifest.case_id / "metadata/evidence_manifest.json").read_bytes())
    if evidence.frame_rate_numerator is None or evidence.frame_rate_denominator is None:
        raise ReconstructionError("Report-guided recheck requires the original source frame rate.")
    configuration = load_detector_configuration(detector_config_path)
    if configuration.frame_stride != 1:
        raise ReconstructionError("Report-guided recheck must inspect every frame; configure frame_stride=1.")
    detector = YoloDetector(configuration)
    by_frame: dict[int, list[Observation]] = defaultdict(list)
    for row in media.bundle.observations:
        by_frame[row.source_frame].append(row)
    frame_count = candidate_count = unmatched_count = gap_frames = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".guided-recheck-", dir=output.parent) as temporary:
        staged = Path(temporary)
        write_record(staged / "guidance.json", guidance)
        with (staged / "detections.jsonl").open("x", encoding="utf-8") as stream:
            for frame in iter_frames(media.video_path, FrameRate(evidence.frame_rate_numerator, evidence.frame_rate_denominator)):
                if frame.number > windows[-1].last_frame:
                    break
                if not any(window.first_frame <= frame.number <= window.last_frame for window in windows):
                    continue
                source = media.bundle.source_frames[frame.number]
                if abs(source.source_time - frame.timestamp_seconds) > 1e-6:
                    raise ReconstructionError(f"Decoded timestamp changed at frame {frame.number}: expected {source.source_time}, received {frame.timestamp_seconds}.")
                height, width = frame.image.shape[:2]
                if (width, height) != (manifest.source_width, manifest.source_height):
                    raise ReconstructionError(f"Decoded dimensions changed at source frame {frame.number}.")
                raw, elapsed = detector.detect(frame.image, manifest.case_id, frame.number)
                records = _validated_records(raw, manifest.case_id, frame.number, source.source_time, width, height, detector.provenance, elapsed)
                boxes = tuple((row.class_name, (row.bbox_x1, row.bbox_y1, row.bbox_x2, row.bbox_y2), row.confidence) for row in records)
                observations = tuple(by_frame[frame.number])
                candidates = detection_candidates(boxes, observations, overlap_threshold)
                gaps = tuple(row.track_id for row in observations if row.state == "lost")
                result = RecheckFrame(source_frame=frame.number, source_time=source.source_time, inference_seconds=elapsed, detections=candidates, unavailable_track_ids=gaps, interpolated_track_ids=tuple(row.track_id for row in observations if row.state == "interpolated"))
                stream.write(result.model_dump_json() + "\n")
                frame_count += 1
                candidate_count += len(candidates)
                unmatched_count += sum(not candidate.overlapping_track_ids for candidate in candidates)
                gap_frames += bool(gaps)
        expected_frames = sum(window.last_frame - window.first_frame + 1 for window in windows)
        if frame_count != expected_frames:
            raise ReconstructionError(f"Guided recheck decoded {frame_count} selected frames; expected {expected_frames}.")
        verify_hash(media.video_path, manifest.source_video_sha256)
        result = RecheckResult(
            format="minivision.report-guided-recheck/1", source_video_sha256=manifest.source_video_sha256,
            reconstruction_manifest_sha256=sha256_file(run_directory / "manifest.json"),
            guidance_sha256=sha256_file(staged / "guidance.json"), report_sha256=guidance.report_sha256,
            detector_config_sha256=sha256_file(detector_config_path), detector=detector.provenance,
            padding_seconds=padding_seconds, overlap_threshold=overlap_threshold, windows=windows,
            checked_frames=frame_count, candidate_detections=candidate_count, detections_without_track_overlap=unmatched_count,
            frames_with_unavailable_tracks=gap_frames, review_status="unreviewed", independent_confirmation=False,
            limitations=("Report-guided output depends on the video analysis and is not independent corroboration.", "Unmatched detections can be false positives, changed boxes or missing tracks; they are not verified recovery or detection recall.", "No candidate is assigned to a descriptive report party. Existing positions, identities, proposals and reviews are retained.", "No metric geometry, physical contact, speed or fault is established by this recheck."),
            artifacts=tuple(ArtifactHash(filename=name, sha256=sha256_file(staged / name)) for name in ("guidance.json", "detections.jsonl")),
        )
        write_record(staged / "manifest.json", result)
        staged.rename(output)
    return output
