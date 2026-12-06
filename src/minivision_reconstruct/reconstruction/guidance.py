"""Source-bound report feedback: exact-frame review markers and bounded local recheck windows.

The JSON contract comes from the report component. Its findings are model proposals,
not measured geometry, reviewer decisions, or independent confirmation of guided output.
"""

import math
from typing import Literal

from pydantic import Field, model_validator

from minivision_reconstruct.reconstruction.models import Artifact, Marker, MarkerDocument, ReplayBundle, ReconstructionError


class ContactCue(Artifact):
    kind: Literal["vehicle_contact_vehicle", "vehicle_struck_pedestrian", "vehicle_overturned", "contact_other", "contact_window"]
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    subject: str
    other_party: str
    confidence: float | None = Field(ge=0, le=1)
    description: str

    @model_validator(mode="after")
    def ordered_interval(self) -> "ContactCue":
        if self.end_seconds < self.start_seconds:
            raise ValueError("Report contact interval ends before it starts.")
        return self


class ReconstructionGuidance(Artifact):
    format: Literal["incidentdesk.reconstruction-guidance/1"]
    source_video_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    report_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    report_run_id: str = Field(min_length=1)
    producer: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    incident_status: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    cues: tuple[ContactCue, ...]


class RecheckWindow(Artifact):
    first_frame: int = Field(ge=0)
    last_frame: int = Field(ge=0)
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)


def validate_guidance(bundle: ReplayBundle, guidance: ReconstructionGuidance) -> None:
    """Reject a different recording and out-of-clip citations before choosing frames."""
    if guidance.source_video_sha256 != bundle.manifest.source_video_sha256:
        raise ReconstructionError("Report guidance belongs to different footage; source SHA-256 must match.")
    if not bundle.source_frames:
        raise ReconstructionError("Report feedback requires a decoded source-frame index.")
    for cue in guidance.cues:
        if cue.end_seconds > bundle.manifest.duration_seconds:
            raise ReconstructionError(f"Report citation {cue.end_seconds} s exceeds source duration {bundle.manifest.duration_seconds} s.")


def recheck_windows(bundle: ReplayBundle, guidance: ReconstructionGuidance, padding_seconds: float) -> tuple[RecheckWindow, ...]:
    """Use report times only; a report without contact cues requests whole-clip review instead of suppressing alerts."""
    validate_guidance(bundle, guidance)
    if not math.isfinite(padding_seconds) or padding_seconds <= 0:
        raise ReconstructionError("Report recheck padding must be positive.")
    spans = sorted((max(0.0, cue.start_seconds - padding_seconds), cue.end_seconds + padding_seconds) for cue in guidance.cues)
    if not spans:
        spans = [(bundle.source_frames[0].source_time, bundle.source_frames[-1].source_time)]
    merged: list[tuple[float, float]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    windows: list[RecheckWindow] = []
    for start, end in merged:
        first = min(bundle.source_frames, key=lambda frame: (abs(frame.source_time - start), frame.source_frame))
        last = min(bundle.source_frames, key=lambda frame: (abs(frame.source_time - end), frame.source_frame))
        if windows and first.source_frame <= windows[-1].last_frame:
            previous = windows[-1]
            windows[-1] = RecheckWindow(first_frame=previous.first_frame, last_frame=last.source_frame, start_seconds=previous.start_seconds, end_seconds=last.source_time)
        else:
            windows.append(RecheckWindow(first_frame=first.source_frame, last_frame=last.source_frame, start_seconds=first.source_time, end_seconds=last.source_time))
    return tuple(windows)


def guidance_markers(bundle: ReplayBundle, guidance: ReconstructionGuidance) -> MarkerDocument:
    """Append AI-attributed markers, retaining the original cited times separately from nearest decoded frames."""
    validate_guidance(bundle, guidance)
    markers: list[Marker] = []
    prefix = f"video-report-{guidance.report_sha256}-"
    for index, cue in enumerate(guidance.cues):
        frame = min(bundle.source_frames, key=lambda row: (abs(row.source_time - cue.start_seconds), row.source_frame))
        note = (
            f"Unreviewed report-guided proposal. Report {guidance.report_run_id}, SHA-256 {guidance.report_sha256}. "
            f"Producer: {guidance.producer}; prompt: {guidance.prompt_version}. "
            f"Original cited interval: {cue.start_seconds:.6f}–{cue.end_seconds:.6f} s; "
            f"nearest decoded frame: {frame.source_frame} at {frame.source_time:.6f} s. "
            f"{cue.kind}: {cue.subject}; other party: {cue.other_party or 'unspecified'}; confidence: {cue.confidence}. "
            f"{cue.description} Participant-to-track identity and contact remain unverified. "
            "Guided results depend on this report; this is not independent agreement."
        )
        markers.append(Marker(marker_id=f"{prefix}{index}", source_frame=frame.source_frame, source_time=frame.source_time, position=None, track_ids=(), label=f"Video report · {cue.kind.replace('_', ' ')} · review"[:120], note=note[:2000], reviewer="AI video report (unreviewed)", created_at=guidance.created_at))
    if not markers:
        frame = bundle.source_frames[0]
        markers.append(Marker(marker_id=f"{prefix}review", source_frame=frame.source_frame, source_time=frame.source_time, position=None, track_ids=(), label=f"Video report · {guidance.incident_status} · whole-clip review"[:120], note=f"Report {guidance.report_run_id}, SHA-256 {guidance.report_sha256}, producer {guidance.producer}, prompt {guidance.prompt_version}: no timestamped contact cues. Review the whole clip. This does not establish absence of contact and must not suppress reconstruction proposals. No participant-to-track identity is established."[:2000], reviewer="AI video report (unreviewed)", created_at=guidance.created_at))
    retained = tuple(marker for marker in bundle.markers.markers if not marker.marker_id.startswith(prefix))
    return MarkerDocument(schema_version="1.0", markers=retained + tuple(markers))
