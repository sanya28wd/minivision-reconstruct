"""P03-06d/c product step: track the seconds around a known crash with the crash-window detector, and state each
track's identity across the impact honestly.

The ordinary all-frame tracking run is left as it is. This adds a separate run ``analysis/tracks/<run_id>`` covering only
``crash_time - before .. crash_time + after`` with its own detector/tracker configuration (the P03-06 selected setting),
plus ``identity.json``:

States are given per vehicle identity (tracker IDs joined by the contact pass count as one identity):

* ``kept``       - observed within 1 s before and within 1 s after the crash time under one tracker ID
* ``relinked``   - observed before and after, but only because the contact pass (P03-06a) joined two tracker IDs
* ``estimated``  - spans the crash only through estimates placed on a merged box (estimates are never observations)
* ``uncertain``  - starts or ends within 1 s of the crash time with nothing linking it: the report must show a gap
* ``outside``    - does not come within 1 s of the crash time

Track records keep the evidence-v1 TrackRecord schema and states (observed / recovered / lost / interpolated). Contact
estimates are *not* written as track records; they are listed in ``identity.json`` with their source tracker ID.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from minivision_reconstruct.domain.errors import TrackingError, TrackingRunExistsError
from minivision_reconstruct.domain.models import DetectorConfiguration, TrackRecord, TrackerConfiguration
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.bytetrack import ByteTrackConnector
from minivision_reconstruct.perception.contact_identity import ContactParameters, resolve_contacts
from minivision_reconstruct.perception.detector import YoloDetector
from minivision_reconstruct.perception.track_states import interpolate_short_gaps
from minivision_reconstruct.perception.tracking_workflow import _frame_rate, _load_case_manifest, _verify_evidence_hash
from minivision_reconstruct.video.reader import iter_frames

CRASH_WINDOW_SCHEMA = "1.0"


@dataclass(frozen=True)
class CrashWindowResult:
    run_directory: Path
    frames: int
    tracks: int
    identity_counts: dict[str, int]
    processing_seconds: float


def identity_states(frames: dict[int, list[tuple[int, tuple]]], fps: float, crash_frame: int,
                    contact: ContactParameters | None) -> tuple[dict[int, dict], list[dict], list[dict]]:
    """Per vehicle identity (after the contact pass, if any): its state across the crash, the tracker IDs it is made
    of, and the contact events and estimates. Without the contact pass every tracker ID is its own identity."""
    one = max(1, round(fps))
    events, estimates = [], []
    owner: dict[tuple[int, int], int] = {(f, tid): tid for f, rows in frames.items() for tid, _ in rows}
    est_frames: dict[int, list[int]] = defaultdict(list)
    if contact is not None:
        out, ev = resolve_contacts(frames, fps, contact)
        events = [{"kind": e.kind, "frame": e.frame, "carrier": e.carrier, "members": list(e.members), **e.detail} for e in ev]
        for o in out:
            if o.state == "contact_estimated":
                estimates.append({"frame": o.frame, "identity": o.track_id, "box": list(o.box), "placed_on_track": o.source_track_id})
                est_frames[o.track_id].append(o.frame)
            elif o.state == "observed":
                owner[(o.frame, o.source_track_id)] = o.track_id
    obs: dict[int, list[int]] = defaultdict(list); parts: dict[int, set[int]] = defaultdict(set)
    for (f, tid), ident in owner.items():
        obs[ident].append(f); parts[ident].add(tid)
    states = {}
    for ident in sorted(set(obs) | set(est_frames)):
        fs = obs.get(ident, []); es = est_frames.get(ident, [])
        before = any(crash_frame - one <= f < crash_frame for f in fs)
        after = any(crash_frame < f <= crash_frame + one for f in fs)
        before_e = before or any(crash_frame - one <= f < crash_frame for f in es)
        after_e = after or any(crash_frame < f <= crash_frame + one for f in es)
        allf = fs + es
        if before and after:
            state = "relinked" if len(parts[ident]) > 1 else "kept"
        elif before_e and after_e:
            state = "estimated"
        elif not allf or max(allf) < crash_frame - one or min(allf) > crash_frame + one:
            state = "outside"
        else:
            state = "uncertain"
        states[ident] = {"state": state, "tracker_ids": sorted(parts[ident]), "first_frame": min(allf) if allf else None,
                         "last_frame": max(allf) if allf else None, "estimated_frames": len(es)}
    return states, events, estimates


def run_crash_window(cases_root: Path, case_id: str, run_id: str, crash_time_seconds: float, before_seconds: float, after_seconds: float,
                     detector_configuration: DetectorConfiguration, tracker_configuration: TrackerConfiguration,
                     contact: ContactParameters | None = None) -> CrashWindowResult:
    if crash_time_seconds < 0 or before_seconds <= 0 or after_seconds <= 0:
        raise TrackingError("Crash time must be non-negative and the window must extend both before and after it.")
    case_directory = cases_root / case_id
    manifest = _load_case_manifest(case_directory, case_id)
    evidence_path = case_directory / manifest.preserved_relative_path.split("/", 1)[1]
    _verify_evidence_hash(evidence_path, manifest, case_id)
    run_directory = case_directory / "analysis" / "tracks" / run_id
    if run_directory.exists():
        raise TrackingRunExistsError(f"Tracking run '{run_id}' already exists for case '{case_id}'.")
    run_directory.parent.mkdir(parents=True, exist_ok=True)
    started = perf_counter()
    detector = YoloDetector(detector_configuration); tracker = ByteTrackConnector(tracker_configuration)
    lo, hi = crash_time_seconds - before_seconds, crash_time_seconds + after_seconds
    records: list[TrackRecord] = []; crash_frame, fps_frames, n = None, [], 0
    for frame in iter_frames(evidence_path, _frame_rate(manifest)):
        if frame.timestamp_seconds < lo:
            continue
        if frame.timestamp_seconds > hi:
            break
        if crash_frame is None and frame.timestamp_seconds >= crash_time_seconds:
            crash_frame = frame.number
        detections, _ = detector.detect(frame.image, case_id, frame.number)
        records.extend(tracker.update(detections, case_id, run_id, frame.number, frame.timestamp_seconds, frame.image))
        fps_frames.append(frame.timestamp_seconds); n += 1
    if n < 2 or crash_frame is None:
        raise TrackingError(f"The crash window {lo:.2f}-{hi:.2f} s contains no usable frames of this clip.")
    fps = (n - 1) / (fps_frames[-1] - fps_frames[0]) if fps_frames[-1] > fps_frames[0] else 25.0
    records_t = interpolate_short_gaps(tuple(records), tracker_configuration.interpolation_max_gap_frames)
    observed: dict[int, list] = defaultdict(list)
    for r in records_t:
        if r.state in ("observed", "recovered") and r.bbox_x1 is not None:
            observed[r.frame_number].append((r.track_id, (r.bbox_x1, r.bbox_y1, r.bbox_x2, r.bbox_y2)))
    states, events, estimates = identity_states(dict(observed), fps, crash_frame, contact)
    counts: dict[str, int] = defaultdict(int)
    for s in states.values():
        counts[s["state"]] += 1
    with TemporaryDirectory(prefix=".crash-window-", dir=run_directory.parent) as temporary:
        staged = Path(temporary)
        with (staged / "tracks.jsonl").open("x", encoding="utf-8") as stream:
            for record in records_t:
                stream.write(json.dumps(asdict(record), sort_keys=True) + "\n")
        identity = {"schema_version": CRASH_WINDOW_SCHEMA, "crash_frame": crash_frame, "crash_time_seconds": crash_time_seconds,
                    "rule": "kept = same ID observed within 1 s before and after the crash time; relinked/estimated come from the contact pass; uncertain = starts or ends within 1 s of the crash with no link (show as a gap)",
                    "tracks": {str(k): v for k, v in sorted(states.items())}, "contact_events": events, "contact_estimates": estimates,
                    "estimates_are_observations": False}
        (staged / "identity.json").write_text(json.dumps(identity, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        run_manifest = {"schema_version": CRASH_WINDOW_SCHEMA, "kind": "crash_window", "case_id": case_id, "run_id": run_id,
                        "evidence_sha256": manifest.preserved_sha256, "window_seconds": [lo, hi], "crash_time_seconds": crash_time_seconds,
                        "frames": n, "detector": asdict(detector.provenance),
                        "detector_configuration": {**asdict(detector_configuration), "weights_path": str(detector_configuration.weights_path)},
                        "tracker_configuration": asdict(tracker_configuration), "contact_parameters": asdict(contact) if contact else None,
                        "tracks_sha256": sha256_file(staged / "tracks.jsonl"), "identity_sha256": sha256_file(staged / "identity.json"),
                        "identity_counts": dict(counts), "identity_scope": "Track IDs are stable only within this crash-window run.",
                        "processing_seconds": perf_counter() - started}
        (staged / "run_manifest.json").write_text(json.dumps(run_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        _verify_evidence_hash(evidence_path, manifest, case_id)
        staged.rename(run_directory)
    return CrashWindowResult(run_directory, n, len(states), dict(counts), perf_counter() - started)
