"""Temporal support counts distinct source frames and keeps competing readings visible."""

from collections import defaultdict
from math import floor
from statistics import mean, median
from typing import Literal

from minivision_reconstruct.ocr.models import FieldKind, OcrAlternative, OcrConfig, OcrConsensus, OcrReading


def _clock_groups(
    candidates: dict[str, list[tuple[OcrReading, float | None]]], tolerance: float
) -> dict[str, list[tuple[OcrReading, float | None]]]:
    """Cluster circular clock offsets by their complete range, without arbitrary rounding boundaries."""
    entries = [entry for values in candidates.values() for entry in values]
    if not entries or any(offset is None for _, offset in entries):
        raise ValueError("Temporal timestamp voting requires a clock offset for every reading.")
    reference = next(offset for _, offset in entries if offset is not None)
    unwrapped = sorted(
        (
            (reading, reference + ((offset - reference + 43200) % 86400 - 43200))
            for reading, offset in entries
            if offset is not None
        ),
        key=lambda entry: entry[1],
    )
    groups: dict[str, list[tuple[OcrReading, float | None]]] = {}
    anchor = unwrapped[0][1]
    key = "0"
    for reading, offset in unwrapped:
        if offset - anchor > tolerance:
            anchor = offset
            key = str(len(groups))
        groups.setdefault(key, []).append((reading, offset))
    return groups


def temporal_consensus(readings: tuple[OcrReading, ...], config: OcrConfig) -> tuple[OcrConsensus, ...]:
    """Vote within fixed source-time windows; advancing clocks vote on their source-time offset.

    Several routes/destinations on one sign are compatible. Distinct clock offsets or
    speed-limit values in one region/window are conflicting and never silently selected.
    Confidence is the engine's mean reading score, not a calibrated probability.
    """
    groups: dict[tuple[str, FieldKind, int], dict[str, list[tuple[OcrReading, float | None]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for reading in readings:
        if reading.confidence < config.minimum_confidence:
            continue
        window = floor(reading.source_time / config.voting_window_seconds)
        for field in reading.fields:
            offset = None if field.clock_seconds is None else (field.clock_seconds - reading.source_time) % 86400
            key = (
                field.value
                if offset is None
                else str(
                    round(offset / config.timestamp_tolerance_seconds)
                    % round(86400 / config.timestamp_tolerance_seconds)
                )
            )
            groups[(reading.region_id, field.kind, window)][key].append((reading, offset))
    result: list[OcrConsensus] = []
    for (region, kind, window), candidates in sorted(groups.items()):
        if kind == "timestamp":
            candidates = _clock_groups(candidates, config.timestamp_tolerance_seconds)
        alternatives: list[OcrAlternative] = []
        for key, entries in sorted(candidates.items()):
            by_frame: dict[int, tuple[OcrReading, float | None]] = {}
            for reading, offset in entries:
                existing = by_frame.get(reading.source_frame)
                if existing is None or reading.confidence > existing[0].confidence:
                    by_frame[reading.source_frame] = (reading, offset)
            ordered = [by_frame[frame] for frame in sorted(by_frame)]
            offsets = [offset for _, offset in ordered if offset is not None]
            reading, first_offset = ordered[0]
            value = (
                key
                if first_offset is None
                else next(
                    field.value
                    for field in reading.fields
                    if field.kind == "timestamp"
                    and field.clock_seconds is not None
                    and abs(((field.clock_seconds - reading.source_time) % 86400) - (first_offset % 86400)) < 1e-6
                )
            )
            alternatives.append(
                OcrAlternative(
                    value=value,
                    reading_ids=tuple(reading.reading_id for reading, _ in ordered),
                    source_frames=tuple(reading.source_frame for reading, _ in ordered),
                    source_times=tuple(reading.source_time for reading, _ in ordered),
                    mean_confidence=mean(reading.confidence for reading, _ in ordered),
                    clock_offset_seconds=median(offsets) % 86400 if offsets else None,
                )
            )
        supported = any(len(item.source_frames) >= config.minimum_support_frames for item in alternatives)
        state: Literal["supported", "insufficient_support", "conflicting"] = (
            "conflicting"
            if kind in {"timestamp", "speed_limit"} and len(alternatives) > 1
            else "supported"
            if supported
            else "insufficient_support"
        )
        result.append(
            OcrConsensus(
                region_id=region,
                field=kind,
                window=(window * config.voting_window_seconds, (window + 1) * config.voting_window_seconds),
                state=state,
                alternatives=tuple(alternatives),
                status="PROPOSED_BY_SYSTEM",
            )
        )
    return tuple(result)
