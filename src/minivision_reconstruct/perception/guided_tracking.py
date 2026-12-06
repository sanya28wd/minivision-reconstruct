"""Full-clip tracking with source-bound report-window detections and explicit frame-level lineage.

The report selects detector effort, never accepted vehicle identity or collision truth.
Every frame is associated by the same frozen tracker, including frames outside report
windows and clips whose report missed contact. Candidate outputs remain separate runs.
"""

import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal

from pydantic import Field

from minivision_reconstruct.domain.models import RawDetection, TrackRecord
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector
from minivision_reconstruct.perception.configuration import load_detector_configuration
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.track_states import interpolate_short_gaps
from minivision_reconstruct.perception.tracking_configuration import (
    load_tracker_configuration,
)
from minivision_reconstruct.perception.tracking_workflow import (
    TrackingRunResult,
    _frame_rate,
    _load_case_manifest,
    _render_video,
    _write_manifest,
)
from minivision_reconstruct.reconstruction.guidance import (
    ReconstructionGuidance,
    recheck_windows,
)
from minivision_reconstruct.reconstruction.guided_recheck import (
    RecheckFrame,
    RecheckResult,
)
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector
from minivision_reconstruct.reconstruction.models import (
    Artifact,
    ReconstructionError,
    ReplayBundle,
    require_child,
    require_identifier,
)
from minivision_reconstruct.reconstruction.storage import (
    read_record,
    read_records,
    verify_hash,
    write_record,
)
from minivision_reconstruct.video.reader import iter_frames


class GuidedTrackingPlan(Artifact):
    format: Literal["minivision.guided-tracking-plan/1"]
    case_id: str
    baseline_reconstruction_run: str
    scene_revision: str
    marker_revision: str
    run_id: str
    recheck_directory: Path
    recheck_manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    outside_detector_config: Path
    outside_detector_config_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    tracker_config: Path
    tracker_config_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class FrameInput(Artifact):
    source_frame: int
    source_time: float
    detection_source: Literal["report_window_cache", "outside_window_inference"]
    detection_count: int
    inference_seconds: float


def validated_recheck(
    bundle: ReplayBundle,
    directory: Path,
    manifest_sha256: str,
    baseline_manifest_sha256: str,
) -> tuple[RecheckResult, dict[int, RecheckFrame]]:
    """Refuse modified caches, wrong recordings, duplicate/missing frames, and inaccurate window declarations."""
    verify_hash(directory / "manifest.json", manifest_sha256)
    result = read_record(directory / "manifest.json", RecheckResult)
    if (
        result.source_video_sha256 != bundle.manifest.source_video_sha256
        or result.reconstruction_manifest_sha256 != baseline_manifest_sha256
    ):
        raise ReconstructionError(
            "Report recheck does not belong to the selected source and baseline reconstruction."
        )
    for artifact in result.artifacts:
        verify_hash(
            require_child(directory / artifact.filename, directory), artifact.sha256
        )
    if {artifact.filename for artifact in result.artifacts} != {
        "guidance.json",
        "detections.jsonl",
    }:
        raise ReconstructionError(
            "Report recheck must seal its guidance and per-frame detections exactly once."
        )
    verify_hash(directory / "guidance.json", result.guidance_sha256)
    guidance = read_record(directory / "guidance.json", ReconstructionGuidance)
    if (
        result.report_sha256 != guidance.report_sha256
        or result.windows != recheck_windows(bundle, guidance, result.padding_seconds)
    ):
        raise ReconstructionError(
            "Report recheck windows or report fingerprint changed."
        )
    rows = read_records(directory / "detections.jsonl", RecheckFrame)
    indexed = {row.source_frame: row for row in rows}
    expected = {
        frame
        for window in result.windows
        for frame in range(window.first_frame, window.last_frame + 1)
    }
    if (
        len(rows) != len(indexed)
        or set(indexed) != expected
        or len(rows) != result.checked_frames
    ):
        raise ReconstructionError(
            "Report recheck must contain each declared source frame exactly once."
        )
    if sum(len(row.detections) for row in rows) != result.candidate_detections:
        raise ReconstructionError(
            "Report recheck detection count does not match its sealed frame records."
        )
    for row in rows:
        if (
            abs(row.source_time - bundle.source_frames[row.source_frame].source_time)
            > 1e-6
        ):
            raise ReconstructionError(
                f"Report recheck has incorrect source time at frame {row.source_frame}."
            )
        for detection in row.detections:
            x1, y1, x2, y2 = detection.bbox
            if (
                not 0 <= x1 < x2 <= bundle.manifest.source_width
                or not 0 <= y1 < y2 <= bundle.manifest.source_height
            ):
                raise ReconstructionError(
                    f"Report recheck has an invalid source-pixel box at frame {row.source_frame}."
                )
    return result, indexed


def run_guided_tracking(cases_root: Path, plan_path: Path, registry: Path) -> Path:
    """Publish one immutable full-clip candidate; no baseline evidence, report or human label is modified."""
    started = perf_counter()
    implementation_paths = (
        Path(__file__),
        *(
            Path(__file__).parent / name
            for name in (
                "bytetrack.py",
                "track_states.py",
                "tracking_workflow.py",
                "detector.py",
                "configuration.py",
                "tracking_configuration.py",
            )
        ),
    )
    implementation_hashes = {path: sha256_file(path) for path in implementation_paths}
    registry_hash = sha256_file(registry)
    plan = read_record(plan_path, GuidedTrackingPlan)
    for identifier in (
        plan.case_id,
        plan.run_id,
        plan.baseline_reconstruction_run,
        plan.scene_revision,
        plan.marker_revision,
    ):
        require_identifier(identifier, "guided tracking identifier")
    case = require_child(cases_root.resolve() / plan.case_id, cases_root.resolve())
    evidence = _load_case_manifest(case, plan.case_id)
    validate_development_source(registry, evidence.preserved_sha256, "development")
    baseline = require_child(
        case / "analysis/reconstruction" / plan.baseline_reconstruction_run, case
    )
    media = ReplayMediaConnector(
        cases_root, baseline, plan.scene_revision, plan.marker_revision, 0
    )
    recheck, cache = validated_recheck(
        media.bundle,
        plan.recheck_directory,
        plan.recheck_manifest_sha256,
        sha256_file(baseline / "manifest.json"),
    )
    for path, digest in (
        (plan.outside_detector_config, plan.outside_detector_config_sha256),
        (plan.tracker_config, plan.tracker_config_sha256),
    ):
        verify_hash(path, digest)
    detector_config = load_detector_configuration(plan.outside_detector_config)
    if detector_config.frame_stride != 1:
        raise ReconstructionError(
            "Guided full-clip tracking requires frame_stride=1 outside report windows."
        )
    tracker_config = load_tracker_configuration(plan.tracker_config)
    appearance_weights = (
        Path(tracker_config.reid_weights_path)
        if tracker_config.with_reid and tracker_config.reid_weights_path is not None
        else None
    )
    appearance_hash = (
        sha256_file(appearance_weights) if appearance_weights is not None else None
    )
    destination = case / "analysis/tracks" / plan.run_id
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ReconstructionError(
            f"Guided tracking run already exists: '{destination}'. Choose a new run ID."
        )
    detector = YoloDetector(detector_config)
    tracker = ByteTrackConnector(tracker_config)
    raw_records: list[TrackRecord] = []
    count = 0
    with TemporaryDirectory(
        prefix=".guided-tracking-", dir=destination.parent
    ) as temporary:
        staged = Path(temporary)
        with (staged / "frame_inputs.jsonl").open("x", encoding="utf-8") as stream:
            for frame in iter_frames(media.video_path, _frame_rate(evidence)):
                if (
                    frame.number >= len(media.bundle.source_frames)
                    or abs(
                        frame.timestamp_seconds
                        - media.bundle.source_frames[frame.number].source_time
                    )
                    > 1e-6
                ):
                    raise ReconstructionError(
                        f"Source frame index changed during guided tracking at frame {frame.number}."
                    )
                cached = cache.get(frame.number)
                if cached is None:
                    detections, elapsed = detector.detect(
                        frame.image, plan.case_id, frame.number
                    )
                    input_frame = FrameInput(
                        source_frame=frame.number,
                        source_time=frame.timestamp_seconds,
                        detection_source="outside_window_inference",
                        detection_count=len(detections),
                        inference_seconds=elapsed,
                    )
                else:
                    detections = tuple(
                        RawDetection(
                            label=item.class_name,
                            confidence=item.confidence,
                            x1=item.bbox[0],
                            y1=item.bbox[1],
                            x2=item.bbox[2],
                            y2=item.bbox[3],
                        )
                        for item in cached.detections
                    )
                    input_frame = FrameInput(
                        source_frame=frame.number,
                        source_time=frame.timestamp_seconds,
                        detection_source="report_window_cache",
                        detection_count=len(detections),
                        inference_seconds=cached.inference_seconds,
                    )
                raw_records.extend(
                    tracker.update(
                        detections,
                        plan.case_id,
                        plan.run_id,
                        frame.number,
                        frame.timestamp_seconds,
                        frame.image,
                    )
                )
                stream.write(input_frame.model_dump_json() + "\n")
                count += 1
        if count != evidence.decoded_frame_count or count != len(
            media.bundle.source_frames
        ):
            raise ReconstructionError(
                f"Guided tracking decoded {count} frames; expected {evidence.decoded_frame_count}."
            )
        records = interpolate_short_gaps(
            tuple(raw_records), tracker_config.interpolation_max_gap_frames
        )
        with (staged / "tracks.jsonl").open("x", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(asdict(record), sort_keys=True) + "\n")
        _render_video(media.video_path, evidence, records, staged / "tracking.avi")
        verify_hash(media.video_path, evidence.preserved_sha256)
        verify_hash(registry, registry_hash)
        verify_hash(plan.outside_detector_config, plan.outside_detector_config_sha256)
        verify_hash(plan.tracker_config, plan.tracker_config_sha256)
        verify_hash(detector_config.weights_path, detector.provenance.weight_sha256)
        for path, digest in implementation_hashes.items():
            verify_hash(path, digest)
        if appearance_weights is not None and appearance_hash is not None:
            verify_hash(appearance_weights, appearance_hash)
        write_record(
            staged / "guidance.json",
            read_record(
                plan.recheck_directory / "guidance.json", ReconstructionGuidance
            ),
        )
        write_record(staged / "guided_plan.json", plan)
        result = TrackingRunResult(
            track_records_path=staged / "tracks.jsonl",
            tracking_video_path=staged / "tracking.avi",
            run_manifest_path=staged / "run_manifest.json",
            total_frames=count,
            total_tracks=len({record.track_id for record in records}),
            state_counts=dict(Counter(record.state for record in records)),
            processing_seconds=perf_counter() - started,
            provenance=detector.provenance,
        )
        _write_manifest(
            result, plan.case_id, plan.run_id, evidence, detector_config, tracker_config
        )
        value = json.loads(result.run_manifest_path.read_bytes())
        value["guided_tracking"] = {
            "status": "PROPOSED_BY_SYSTEM",
            "review_status": "unreviewed",
            "independent_confirmation": False,
            "baseline_reconstruction_manifest_sha256": sha256_file(
                baseline / "manifest.json"
            ),
            "plan_sha256": sha256_file(staged / "guided_plan.json"),
            "frame_inputs_sha256": sha256_file(staged / "frame_inputs.jsonl"),
            "guidance_sha256": sha256_file(staged / "guidance.json"),
            "report_sha256": recheck.report_sha256,
            "recheck_manifest_sha256": plan.recheck_manifest_sha256,
            "cached_detector": asdict(recheck.detector),
            "cached_detector_config_sha256": recheck.detector_config_sha256,
            "report_window_frames": len(cache),
            "outside_window_frames": count - len(cache),
            "detection_policy": "Report-selected frames use sealed high-resolution detections; all remaining source frames use detector_configuration. One tracker processes the complete clip without resetting at report boundaries.",
            "implementation_sha256": implementation_hashes[Path(__file__)],
            "implementation_files": {
                path.name: digest for path, digest in implementation_hashes.items()
            },
            "registry_sha256": registry_hash,
            "appearance_weights_sha256": appearance_hash,
        }
        result.run_manifest_path.write_text(
            json.dumps(value, sort_keys=True, indent=2) + "\n"
        )
        staged.rename(destination)
    return destination
