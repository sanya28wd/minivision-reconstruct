"""Conservative, auditable fragment association using endpoint position and local colour appearance.

Links are system hypotheses, never human corrections. Original runs remain immutable.
No velocity, speed, or identity outside this video is computed. Ambiguous endpoints
are left separate rather than assigned to the nearest available vehicle.
"""

from collections import Counter, defaultdict
from dataclasses import asdict, replace
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal

import cv2
import numpy as np
from numpy.typing import NDArray
from pydantic import Field

from minivision_reconstruct.domain.models import FrameRate, TrackRecord
from numpy import uint8
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.track_states import interpolate_short_gaps
from minivision_reconstruct.perception.review_workflow import load_track_records
from minivision_reconstruct.perception.tracking_workflow import _frame_rate, _load_case_manifest, _render_video
from minivision_reconstruct.reconstruction.models import Artifact, require_child, require_identifier
from minivision_reconstruct.reconstruction.storage import read_record, verify_hash
from minivision_reconstruct.video.reader import iter_frames


class FragmentConfig(Artifact):
    schema_version: Literal["1.0"]
    config_id: str
    maximum_gap_frames: int = Field(ge=1)
    maximum_endpoint_distance_diagonals: float = Field(gt=0)
    maximum_size_ratio: float = Field(ge=1)
    minimum_appearance_similarity: float = Field(ge=0, le=1)
    minimum_match_margin: float = Field(gt=0)
    minimum_fragment_observations: int = Field(ge=2)
    interpolation_max_gap_frames: int = Field(ge=0)


class FragmentLink(Artifact):
    previous_track_id: int
    following_track_id: int
    previous_source_frame: int
    following_source_frame: int
    appearance_similarity: float
    endpoint_distance_diagonals: float
    score: float
    status: Literal["PROPOSED_BY_SYSTEM"]


def record_box(record: TrackRecord) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = record.bbox_x1, record.bbox_y1, record.bbox_x2, record.bbox_y2
    if x1 is None or y1 is None or x2 is None or y2 is None:
        raise ValueError(f"Track {record.track_id}, source frame {record.frame_number} has no complete box.")
    return (float(x1), float(y1), float(x2), float(y2))


def visible_fragments(records: tuple[TrackRecord, ...]) -> dict[int, tuple[TrackRecord, ...]]:
    grouped: dict[int, list[TrackRecord]] = defaultdict(list)
    for record in records:
        if record.state in {"observed", "recovered", "manual"}:
            grouped[record.track_id].append(record)
    return {track: tuple(sorted(items, key=lambda item: item.frame_number)) for track, items in grouped.items()}


def colour_histogram(image: NDArray[uint8], box: tuple[float, float, float, float]) -> NDArray[np.float32]:
    """Describe one local vehicle crop without modifying the source image."""
    height, width = image.shape[:2]
    left, top, right, bottom = (
        max(0, int(box[0])),
        max(0, int(box[1])),
        min(width, math.ceil(box[2])),
        min(height, math.ceil(box[3])),
    )
    if right <= left or bottom <= top:
        raise ValueError(f"Appearance box {box} is empty inside source dimensions {(width, height)}.")
    hsv = cv2.cvtColor(image[top:bottom, left:right], cv2.COLOR_BGR2HSV)
    histogram = np.asarray(cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256]), dtype=np.float32)
    return cv2.normalize(histogram, np.empty_like(histogram), norm_type=cv2.NORM_L1).astype(np.float32)


def endpoint_appearance(
    video: Path, records: tuple[TrackRecord, ...], frame_rate: FrameRate | None
) -> dict[tuple[int, int], NDArray[np.float32]]:
    """Decode once and retain small endpoint histograms only; never retain the video's frames."""
    needed: dict[int, list[TrackRecord]] = defaultdict(list)
    for items in visible_fragments(records).values():
        for record in (items[0], items[-1]):
            needed[record.frame_number].append(record)
    features: dict[tuple[int, int], NDArray[np.float32]] = {}
    for frame in iter_frames(video, frame_rate):
        for record in needed.get(frame.number, ()):
            height, width = frame.image.shape[:2]
            x1, y1, x2, y2 = record_box(record)
            left, top, right, bottom = (
                max(0, int(x1)),
                max(0, int(y1)),
                min(width, math.ceil(x2)),
                min(height, math.ceil(y2)),
            )
            if right <= left or bottom <= top:
                raise ValueError(f"Invalid appearance crop for track {record.track_id}, frame {record.frame_number}.")
            features[(record.track_id, record.frame_number)] = colour_histogram(frame.image, (left, top, right, bottom))
        if needed and frame.number >= max(needed):
            break
    if any((record.track_id, record.frame_number) not in features for items in needed.values() for record in items):
        raise ValueError("Source video ended before all fragment endpoints could be read.")
    return features


def propose_fragment_links(
    records: tuple[TrackRecord, ...], features: dict[tuple[int, int], NDArray[np.float32]], config: FragmentConfig
) -> tuple[FragmentLink, ...]:
    """Require class, time, size, position, appearance and reciprocal, unambiguous best matches."""
    fragments = {
        track: items
        for track, items in visible_fragments(records).items()
        if len(items) >= config.minimum_fragment_observations
    }
    candidates: list[FragmentLink] = []
    for previous, first in sorted(fragments.items()):
        end = first[-1]
        a = record_box(end)
        for following, second in sorted(fragments.items()):
            start = second[0]
            gap = start.frame_number - end.frame_number - 1
            if previous == following or not 0 <= gap <= config.maximum_gap_frames or end.class_name != start.class_name:
                continue
            b = record_box(start)
            size_a, size_b = math.hypot(a[2] - a[0], a[3] - a[1]), math.hypot(b[2] - b[0], b[3] - b[1])
            if min(size_a, size_b) <= 0 or max(size_a, size_b) / min(size_a, size_b) > config.maximum_size_ratio:
                continue
            distance = math.dist(((a[0] + a[2]) / 2, (a[1] + a[3]) / 2), ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)) / (
                (size_a + size_b) / 2
            )
            similarity = 1 - cv2.compareHist(
                features[(previous, end.frame_number)],
                features[(following, start.frame_number)],
                cv2.HISTCMP_BHATTACHARYYA,
            )
            if (
                distance > config.maximum_endpoint_distance_diagonals
                or similarity < config.minimum_appearance_similarity
            ):
                continue
            score = (
                similarity
                - distance / config.maximum_endpoint_distance_diagonals
                - gap / (config.maximum_gap_frames + 1) * 0.1
            )
            candidates.append(
                FragmentLink(
                    previous_track_id=previous,
                    following_track_id=following,
                    previous_source_frame=end.frame_number,
                    following_source_frame=start.frame_number,
                    appearance_similarity=similarity,
                    endpoint_distance_diagonals=distance,
                    score=score,
                    status="PROPOSED_BY_SYSTEM",
                )
            )
    result: list[FragmentLink] = []
    for candidate in candidates:
        outgoing = sorted(
            (link for link in candidates if link.previous_track_id == candidate.previous_track_id),
            key=lambda link: -link.score,
        )
        incoming = sorted(
            (link for link in candidates if link.following_track_id == candidate.following_track_id),
            key=lambda link: -link.score,
        )
        if outgoing[0] != candidate or incoming[0] != candidate:
            continue
        if any(
            len(options) > 1 and options[0].score - options[1].score < config.minimum_match_margin
            for options in (outgoing, incoming)
        ):
            continue
        result.append(candidate)
    return tuple(sorted(result, key=lambda link: link.following_source_frame))


def apply_fragment_links(
    records: tuple[TrackRecord, ...], links: tuple[FragmentLink, ...], run_id: str, maximum_gap: int
) -> tuple[TrackRecord, ...]:
    """Remap accepted hypotheses in a derived run while preserving real gaps as unavailable/interpolated."""
    parents = {link.following_track_id: link.previous_track_id for link in links}
    mapping: dict[int, int] = {}
    for identity in {record.track_id for record in records}:
        current = identity
        seen: set[int] = set()
        while current in parents:
            if current in seen:
                raise ValueError("Fragment links contain a cycle.")
            seen.add(current)
            current = parents[current]
        mapping[identity] = current
    priorities = {"manual": 4, "observed": 3, "recovered": 3, "interpolated": 2, "lost": 1, "occluded": 1}
    selected: dict[tuple[int, int], TrackRecord] = {}
    starts = {link.following_track_id: link.following_source_frame for link in links}
    for record in records:
        key = (mapping[record.track_id], record.frame_number)
        state = "recovered" if starts.get(record.track_id) == record.frame_number else record.state
        candidate = replace(record, track_id=key[0], run_id=run_id, state=state)
        existing = selected.get(key)
        if (
            existing is not None
            and existing.state in {"observed", "recovered", "manual"}
            and candidate.state in {"observed", "recovered", "manual"}
        ):
            raise ValueError(f"Fragment association would combine two visible observations at source frame {key[1]}.")
        if existing is None or priorities[candidate.state] > priorities[existing.state]:
            selected[key] = candidate
    starts_by_track: dict[int, int] = {}
    gaps_by_track: dict[int, int] = {}
    finalized: list[TrackRecord] = []
    for key in sorted(selected, key=lambda key: (key[1], key[0])):
        record = selected[key]
        starts_by_track.setdefault(record.track_id, record.frame_number)
        gap = gaps_by_track.get(record.track_id, 0) + 1 if record.state == "lost" else 0
        gaps_by_track[record.track_id] = gap
        finalized.append(
            replace(
                record,
                track_age_frames=record.frame_number - starts_by_track[record.track_id] + 1,
                gap_length_frames=gap,
            )
        )
    ordered = tuple(finalized)
    return interpolate_short_gaps(ordered, maximum_gap)


def refine_tracking_case(cases_root: Path, case_id: str, source_run: str, run_id: str, config_path: Path) -> Path:
    """Publish a new reviewed-input-compatible tracking run, retaining its original run and link provenance."""
    for value in (case_id, source_run, run_id):
        require_identifier(value, "tracking identifier")
    started = perf_counter()
    case = require_child(cases_root.resolve() / case_id, cases_root.resolve())
    source = case / "analysis/tracks" / source_run
    source_manifest_hash = sha256_file(source / "run_manifest.json")
    manifest = json.loads((source / "run_manifest.json").read_bytes())
    evidence = _load_case_manifest(case, case_id)
    video = require_child(cases_root.resolve() / evidence.preserved_relative_path, case)
    verify_hash(video, evidence.preserved_sha256)
    if (
        manifest["evidence_sha256"] != evidence.preserved_sha256
        or manifest["case_id"] != case_id
        or manifest["run_id"] != source_run
    ):
        raise ValueError("The fragment source run does not match the selected evidence.")
    verify_hash(source / "tracks.jsonl", manifest["tracks_sha256"])
    records = load_track_records(source / "tracks.jsonl", case_id, source_run)
    config = read_record(config_path, FragmentConfig)
    config_hash = sha256_file(config_path)
    links = propose_fragment_links(records, endpoint_appearance(video, records, _frame_rate(evidence)), config)
    refined = apply_fragment_links(records, links, run_id, config.interpolation_max_gap_frames)
    destination = case / "analysis/tracks" / run_id
    if destination.exists():
        raise ValueError(f"Tracking run '{destination}' already exists.")
    with TemporaryDirectory(prefix=".fragments-", dir=destination.parent) as temporary:
        staged = Path(temporary)
        (staged / "tracks.jsonl").write_text(
            "".join(json.dumps(asdict(record), sort_keys=True) + "\n" for record in refined)
        )
        (staged / "fragment_links.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "source_run": source_run,
                    "source_manifest_sha256": source_manifest_hash,
                    "links": [link.model_dump(mode="json") for link in links],
                },
                sort_keys=True,
                indent=2,
            )
            + "\n"
        )
        (staged / "fragment_config.json").write_bytes(config_path.read_bytes())
        _render_video(video, evidence, refined, staged / "tracking.avi")
        result = {
            **manifest,
            "run_id": run_id,
            "tracks_sha256": sha256_file(staged / "tracks.jsonl"),
            "tracking_video_sha256": sha256_file(staged / "tracking.avi"),
            "total_tracks": len({record.track_id for record in refined}),
            "source_tracking_manifest_sha256": source_manifest_hash,
            "fragment_links_sha256": sha256_file(staged / "fragment_links.json"),
            "fragment_config_sha256": config_hash,
            "state_counts": dict(sorted(Counter(record.state for record in refined).items())),
            "refinement_processing_seconds": perf_counter() - started,
            "end_to_end_processing_seconds": manifest["end_to_end_processing_seconds"] + perf_counter() - started,
        }
        (staged / "run_manifest.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
        verify_hash(video, evidence.preserved_sha256)
        verify_hash(source / "run_manifest.json", source_manifest_hash)
        verify_hash(config_path, config_hash)
        staged.rename(destination)
    return destination
