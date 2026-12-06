"""Explicit non-metric incident proposals from source-image tracks.

Pair proximity is divided by the contemporaneous mean box height. Stationarity
uses each road user's own box height. These are perspective-dependent image
ratios, never metres, calibrated road distances, or proof of physical contact.
"""

import math
from collections import defaultdict
from itertools import combinations
from statistics import mean
from typing import Literal

from pydantic import Field, model_validator

from minivision_reconstruct.incident.models import (
    EvidenceSignal,
    IncidentEvent,
    PhaseBounds,
)
from minivision_reconstruct.reconstruction.models import Artifact, Observation


class ImageIncidentConfig(Artifact):
    schema_version: Literal["1.0"]
    config_id: str
    distance_basis: Literal["pair_mean_source_box_height"]
    contact_distance_heights: float = Field(gt=0)
    near_miss_distance_heights: float = Field(gt=0)
    minimum_approach_change_heights: float = Field(gt=0)
    minimum_detection_confidence: float = Field(ge=0, le=1)
    pre_window_seconds: float = Field(gt=0)
    post_window_seconds: float = Field(gt=0)
    minimum_stationary_seconds: float = Field(gt=0)
    maximum_stationary_extent_heights: float = Field(gt=0)
    minimum_heading_path_heights: float = Field(gt=0)
    heading_jump_degrees: float = Field(gt=0, lt=180)
    maximum_visible_gap_frames: int = Field(ge=1)
    merge_gap_seconds: float = Field(gt=0)
    minimum_pair_frames: int = Field(ge=2)
    # Optional (absent = off, so earlier configs reproduce exactly). A road user whose track ends within
    # this many seconds after closest approach while the recording continues shows a tracking disruption
    # at contact; a track that starts there within `continuation_distance_heights` continues it.
    disruption_window_seconds: float | None = Field(default=None, gt=0)
    continuation_distance_heights: float | None = Field(default=None, gt=0)
    collision_rule: Literal[
        "stop_and_heading", "any_two_consequences", "stop_and_heading_or_both_stopped"
    ] = "stop_and_heading"

    @model_validator(mode="after")
    def ordered_distances(self) -> "ImageIncidentConfig":
        if self.contact_distance_heights >= self.near_miss_distance_heights:
            raise ValueError(
                "Image-space near-miss distance must exceed contact distance."
            )
        if (
            self.continuation_distance_heights is not None
            and self.disruption_window_seconds is None
        ):
            raise ValueError("Track continuation requires a disruption window.")
        if (
            self.collision_rule == "any_two_consequences"
            and self.disruption_window_seconds is None
        ):
            raise ValueError(
                "The any-two-consequences rule requires the disruption signal to be configured."
            )
        return self


def footpoint(observation: Observation) -> tuple[float, float]:
    if observation.bbox is None:
        raise ValueError("An image-space observation requires a source-image box.")
    x1, _, x2, y2 = observation.bbox
    return ((x1 + x2) / 2, y2)


def box_height(observation: Observation) -> float:
    if observation.bbox is None or observation.bbox[3] <= observation.bbox[1]:
        raise ValueError(
            "Image-space normalization requires a positive source-image box height."
        )
    return observation.bbox[3] - observation.bbox[1]


def _stationary_support(
    items: tuple[Observation, ...], config: ImageIncidentConfig
) -> tuple[int, ...]:
    for start, first in enumerate(items):
        selected: list[Observation] = []
        for item in items[start:]:
            if (
                selected
                and item.source_frame - selected[-1].source_frame
                > config.maximum_visible_gap_frames
            ):
                break
            selected.append(item)
            scale = mean(box_height(record) for record in selected)
            if any(
                math.dist(footpoint(record), footpoint(first)) / scale
                > config.maximum_stationary_extent_heights
                for record in selected
            ):
                break
            if (
                item.source_time - first.source_time
                >= config.minimum_stationary_seconds
            ):
                return tuple(record.source_frame for record in selected)
    return ()


def _heading_support(
    before: tuple[Observation, ...],
    after: tuple[Observation, ...],
    config: ImageIncidentConfig,
) -> tuple[int, ...]:
    if len(before) < 2 or len(after) < 2:
        return ()
    endpoints = (before[0], before[-1], after[0], after[-1])
    first = tuple(
        b - a
        for a, b in zip(footpoint(endpoints[0]), footpoint(endpoints[1]), strict=True)
    )
    second = tuple(
        b - a
        for a, b in zip(footpoint(endpoints[2]), footpoint(endpoints[3]), strict=True)
    )
    scale = mean(box_height(item) for item in endpoints)
    norms = (math.hypot(*first), math.hypot(*second))
    if min(norms) < config.minimum_heading_path_heights * scale:
        return ()
    cosine = max(
        -1.0,
        min(
            1.0,
            sum(a * b for a, b in zip(first, second, strict=True))
            / (norms[0] * norms[1]),
        ),
    )
    if math.degrees(math.acos(cosine)) < config.heading_jump_degrees:
        return ()
    return tuple(item.source_frame for item in endpoints)


def _consequence_signals(
    track: int, items: tuple[Observation, ...], peak: float, config: ImageIncidentConfig
) -> tuple[EvidenceSignal, ...]:
    before = tuple(
        item
        for item in items
        if peak - config.pre_window_seconds <= item.source_time <= peak
    )
    after = tuple(
        item
        for item in items
        if peak <= item.source_time <= peak + config.post_window_seconds
    )
    signals: list[EvidenceSignal] = []
    stop = _stationary_support(after, config)
    if stop:
        signals.append(
            EvidenceSignal(
                name="post_event_stop",
                kind="consequence",
                track_ids=(track,),
                source_frames=stop,
                supporting_event_ids=(),
                description="Observed source-image footpoints stay within the configured fraction of this road user's box height after proximity. This is image stationarity, not a metric measurement.",
            )
        )
    jump = _heading_support(before, after, config)
    if jump:
        signals.append(
            EvidenceSignal(
                name="heading_jump",
                kind="consequence",
                track_ids=(track,),
                source_frames=jump,
                supporting_event_ids=(),
                description="The observed image-plane path changes heading across the event window; perspective can distort this angle.",
            )
        )
    return tuple(signals)


def _disruption(
    track: int,
    partner: int,
    peak: float,
    by_track: dict[int, dict[int, Observation]],
    recording_end: float,
    config: ImageIncidentConfig,
) -> tuple[tuple[Observation, ...], EvidenceSignal | None]:
    """The track's observations (with a stitched continuation, if any) and its contact disruption signal.

    Disruption needs the track to end shortly after closest approach while the recording continues. It is
    common at real impacts (merged or occluded boxes) but occlusion alone can cause it, so it counts as one
    consequence and never decides a collision on its own.
    """
    items = tuple(by_track[track][frame] for frame in sorted(by_track[track]))
    if config.disruption_window_seconds is None:
        return items, None
    last = items[-1]
    window = config.disruption_window_seconds
    if (
        not peak <= last.source_time <= peak + window
        or recording_end - last.source_time < window
    ):
        return items, None
    continuation: tuple[Observation, ...] = ()
    if config.continuation_distance_heights is not None:
        scale = box_height(last)
        starts = []
        for other, frames in by_track.items():
            if other in (track, partner):
                continue
            first = frames[min(frames)]
            if last.source_time - 0.1 <= first.source_time <= last.source_time + window:
                gap = math.dist(footpoint(first), footpoint(last)) / mean(
                    (scale, box_height(first))
                )
                if gap <= config.continuation_distance_heights:
                    starts.append((gap, other))
        if starts:
            other = min(starts)[1]
            continuation = tuple(
                by_track[other][frame]
                for frame in sorted(by_track[other])
                if frame > last.source_frame
            )
    frames = (
        last.source_frame,
        *((continuation[0].source_frame,) if continuation else ()),
    )
    signal = EvidenceSignal(
        name="track_disruption_at_contact",
        kind="consequence",
        track_ids=(track,),
        source_frames=frames,
        supporting_event_ids=(),
        description="The tracker lost this road user's identity shortly after closest approach while the recording "
        "continued"
        + (
            ", and a track starting at the same image position is treated as its continuation"
            if continuation
            else ""
        )
        + ". Impacts often cause this; occlusion can too, so it is never sufficient alone.",
    )
    return (*items, *continuation), signal


def _image_event(
    case_id: str,
    pair: tuple[int, int],
    peak: Observation,
    partner: Observation,
    bounds: tuple[Observation, Observation],
    signals: tuple[EvidenceSignal, ...],
    collision: bool,
    dimensions: tuple[int, int],
    config: ImageIncidentConfig,
) -> IncidentEvent:
    width, height = dimensions
    if width <= 0 or height <= 0:
        raise ValueError("Image event locations require positive source dimensions.")
    first_point, second_point = footpoint(peak), footpoint(partner)
    location = (
        (first_point[0] + second_point[0]) / 2 / width,
        (first_point[1] + second_point[1]) / 2 / height,
    )
    window = (
        max(0, peak.source_time - config.pre_window_seconds),
        peak.source_time + config.post_window_seconds,
    )
    return IncidentEvent(
        event_id=f"{case_id}-image-{pair[0]}-{pair[1]}-{peak.source_frame}",
        case_id=case_id,
        event_type="collision_candidate" if collision else "near_miss_candidate",
        track_ids=pair,
        start_frame=bounds[0].source_frame,
        peak_frame=peak.source_frame,
        end_frame=bounds[1].source_frame,
        start_time=bounds[0].source_time,
        peak_time=peak.source_time,
        end_time=bounds[1].source_time,
        time_window=window,
        location=location,
        location_uncertainty=mean((box_height(peak), box_height(partner)))
        * 0.1
        / min(dimensions),
        unit="relative_units",
        signals=signals,
        conflict_id=None,
        phases=PhaseBounds(
            pre_event=(window[0], window[0]),
            event=window,
            post_event=(window[1], window[1]),
        ),
        predicted_collision_type="unknown",
        confidence="low",
        provenance="inferred",
        status="PROPOSED_BY_SYSTEM",
        created_by=f"image-incident {config.config_id}",
    )


def propose_image_incidents(
    observations: tuple[Observation, ...],
    case_id: str,
    dimensions: tuple[int, int],
    config: ImageIncidentConfig,
) -> tuple[IncidentEvent, ...]:
    """Fuse normalized proximity, approach, and observed consequences; overlap alone is never evidence of a crash.

    Consequences are searched across the full post-event window, including visible
    segments after a gap. Missing and interpolated boxes never prove a consequence.
    Single-vehicle impacts and collision subtype remain unassessed in this mode.
    """
    by_track: dict[int, dict[int, Observation]] = defaultdict(dict)
    for item in observations:
        if (
            item.bbox is not None
            and item.state in {"observed", "recovered", "manual"}
            and item.detection_confidence is not None
            and item.detection_confidence >= config.minimum_detection_confidence
        ):
            box_height(item)
            by_track[item.track_id][item.source_frame] = item
    result: list[IncidentEvent] = []
    recording_end = max(
        (item.source_time for frames in by_track.values() for item in frames.values()),
        default=0.0,
    )
    for first, second in combinations(sorted(by_track), 2):
        shared = sorted(by_track[first].keys() & by_track[second].keys())
        if len(shared) < config.minimum_pair_frames:
            continue
        distances = {
            frame: math.dist(
                footpoint(by_track[first][frame]), footpoint(by_track[second][frame])
            )
            / mean(
                (
                    box_height(by_track[first][frame]),
                    box_height(by_track[second][frame]),
                )
            )
            for frame in shared
        }
        groups: list[list[int]] = []
        for frame in shared:
            if distances[frame] > config.near_miss_distance_heights:
                continue
            if (
                not groups
                or by_track[first][frame].source_time
                - by_track[first][groups[-1][-1]].source_time
                > config.merge_gap_seconds
            ):
                groups.append([])
            groups[-1].append(frame)
        for group in groups:
            if len(group) < config.minimum_pair_frames:
                continue
            closest = min(group, key=lambda frame: distances[frame])
            peak = by_track[first][closest]
            earlier = [
                frame
                for frame in shared
                if peak.source_time - config.pre_window_seconds
                <= by_track[first][frame].source_time
                < peak.source_time
            ]
            if (
                not earlier
                or max(distances[frame] for frame in earlier) - distances[closest]
                < config.minimum_approach_change_heights
            ):
                continue
            consequences: tuple[EvidenceSignal, ...] = ()
            for track, partner in ((first, second), (second, first)):
                items, disruption = _disruption(
                    track, partner, peak.source_time, by_track, recording_end, config
                )
                consequences += _consequence_signals(
                    track, items, peak.source_time, config
                )
                consequences += (disruption,) if disruption else ()
            independent = {signal.name for signal in consequences}
            stopped = {
                track
                for signal in consequences
                if signal.name == "post_event_stop"
                for track in signal.track_ids
            }
            if config.collision_rule == "any_two_consequences":
                required = (
                    len(
                        independent
                        & {
                            "post_event_stop",
                            "heading_jump",
                            "track_disruption_at_contact",
                        }
                    )
                    >= 2
                )
            elif config.collision_rule == "stop_and_heading_or_both_stopped":
                required = {"post_event_stop", "heading_jump"} <= independent or {
                    first,
                    second,
                } <= stopped
            else:
                required = {"post_event_stop", "heading_jump"} <= independent
            collision = (
                distances[closest] <= config.contact_distance_heights and required
            )
            proximity = EvidenceSignal(
                name="closest_approach",
                kind="proximity",
                track_ids=(first, second),
                source_frames=(earlier[0], closest),
                supporting_event_ids=(),
                description=f"Source footpoint separation decreased to {distances[closest]:.3f} contemporaneous mean box heights. This is an image ratio, not physical contact or metres.",
            )
            result.append(
                _image_event(
                    case_id,
                    (first, second),
                    peak,
                    by_track[second][closest],
                    (by_track[first][group[0]], by_track[first][group[-1]]),
                    (proximity, *consequences),
                    collision,
                    dimensions,
                    config,
                )
            )
    return tuple(sorted(result, key=lambda event: (event.peak_time, event.event_id)))
