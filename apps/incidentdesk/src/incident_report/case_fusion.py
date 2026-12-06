"""Combine same-recording pipeline findings without hiding missing inputs or voting on legal fault."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from incident_report.cases import CaseRecord, CaseStage
from incident_report.domain import Report, Run, RunStatus

SameEvent = Literal["confirmed", "different_time", "not_established", "not_applicable"]
_DIFFERENT_TIME = {"disagree_time", "differs_no_interval"}


class CombinedEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    state: Literal["both_available", "partial", "processing", "unavailable"]
    label: str
    reconstruction: str
    video_analysis: str
    summary: str
    disagreements: tuple[str, ...]
    # Whether both contact findings describe one event: same source time and the same reviewer-mapped pair.
    same_event: SameEvent
    same_event_detail: str


def _same_event(comparisons: Sequence[Mapping[str, Any]]) -> tuple[SameEvent, str]:
    """Read the same-recording cross-check; only its 'agree' state establishes the same time and the same pair."""
    rows = [row for row in comparisons if row.get("item") == "Contact time"]
    agreed = [row for row in rows if row.get("state") == "agree" and row.get("producer_time") is not None]
    if agreed:
        seconds = float(agreed[0]["producer_time"])
        return (
            "confirmed",
            f"Same event: the reconstruction contact peak at {seconds:.1f} s falls inside the video-analysis contact "
            "interval, and its two tracks are reviewer-mapped to the two parties the video analysis names.",
        )
    apart = [row for row in rows if row.get("state") in _DIFFERENT_TIME]
    if apart:
        gaps = [abs(float(row["difference_seconds"])) for row in apart if row.get("difference_seconds") is not None]
        gap = f" by {min(gaps):.1f} s" if gaps else ""
        return (
            "different_time",
            f"Both methods report contact, but their contact times differ{gap}. They may describe different events; "
            "inspect both cited intervals before treating them as one collision.",
        )
    reasons = tuple(dict.fromkeys(str(row.get("reason")) for row in rows if row.get("reason")))
    detail = (
        "Not yet established that both methods describe the same event: " + "; ".join(reasons) + "."
        if reasons
        else "Not yet established that both methods describe the same event: the same-recording cross-check has no "
        "contact-time comparison for this case."
    )
    return "not_established", detail


def combine_case_findings(
    case: CaseRecord, report: Report | None, run: Run | None, comparisons: Sequence[Mapping[str, Any]]
) -> CombinedEvidence:
    """Read both immutable outputs; availability and agreement never imply officer verification.

    `comparisons` are the same-recording cross-check rows (`reconstruction.cross_check.compare_view`). A joint
    contact finding is called the same event only when that cross-check matched source time and the mapped pair.
    """
    not_applicable = "Same-event comparison applies only when both methods report contact."
    retained = case.result.reconstruction_run is not None and case.result.import_id is not None
    reconstructed = retained and not case.busy and case.stage in {CaseStage.READY, CaseStage.PACKAGE_PENDING}
    collision = any(
        row.get("event_type") in {"collision_candidate", "single_vehicle_candidate"} for row in case.result.events
    )
    proximity = any(row.get("event_type") == "near_miss_candidate" for row in case.result.events)
    reconstruction = (
        "Collision candidate proposed"
        if reconstructed and collision
        else "Proximity alerts only; contact not established by the tracker"
        if reconstructed and proximity
        else "No collision candidate proposed; this does not establish absence of contact"
        if reconstructed
        else "A prior reconstruction is retained; finish the current changes and rebuild before combining findings"
        if retained
        else "Tracking and reconstruction are not yet complete"
    )
    if report is None:
        processing = run is not None and run.status is RunStatus.PROCESSING
        return CombinedEvidence(
            state="processing" if processing else "partial" if reconstructed else "unavailable",
            label="Partial combined report · video analysis pending"
            if processing
            else "Partial combined report · video analysis unavailable",
            reconstruction=reconstruction,
            video_analysis="Processing" if processing else "No valid matching video-analysis output",
            summary="The reconstruction is available independently. A valid video-analysis result for this exact recording is required before the report can combine both methods."
            if reconstructed
            else "The two pipeline outputs are not yet available together. Completed findings remain visible while the other branch is pending or unavailable.",
            disagreements=(),
            same_event="not_applicable",
            same_event_detail=not_applicable,
        )
    if not report.is_valid or len(report.views) != 1 or report.views[0].sha256 != case.source_view.sha256:
        raise ValueError("Combined findings require a valid video analysis of this case's exact original recording.")
    video = report.incident_status
    disagreements: tuple[str, ...] = ()
    same_event: SameEvent = "not_applicable"
    same_event_detail = not_applicable
    if not reconstructed:
        return CombinedEvidence(
            state="partial",
            label="Partial combined report · reconstruction pending",
            reconstruction=reconstruction,
            video_analysis=video,
            summary="The video-analysis result is available. Tracking, calibration and reconstruction must finish before both methods can be compared.",
            disagreements=(),
            same_event="not_applicable",
            same_event_detail=not_applicable,
        )
    if video == "Collision" and not collision:
        disagreements = (
            "The Gemini video analysis reports contact, while the reconstruction model did not produce a collision candidate. Inspect the cited source frames; the tracker's proximity alerts do not establish that a collision was avoided.",
        )
        summary = "The methods disagree about contact. Both original findings are retained for review; this report does not turn that disagreement into a near-miss conclusion."
    elif collision and video in {"No Incident", "No collision"}:
        disagreements = (
            "The reconstruction proposes a collision, while the Gemini video analysis does not report one. Inspect the cited interval and resolve the difference before making a finding.",
        )
        summary = "The methods disagree about contact. Neither output overrides the other automatically."
    elif collision and video == "Collision":
        same_event, same_event_detail = _same_event(comparisons)
        summary = {
            "confirmed": "Both methods report contact at the same source time between the same two mapped road users. This is agreement between two automated methods; it is not officer verification and does not establish responsibility.",
            "different_time": "Both methods report contact, but at different source times. Neither finding is merged into the other; inspect both intervals.",
        }.get(
            same_event,
            "Both methods report contact in this recording, but the cross-check has not yet shown that they describe the same event. Map the reconstruction tracks to the reported parties to complete the comparison.",
        )
    elif video == "Cannot Determine":
        summary = "The Gemini video analysis cannot determine whether contact occurred. Reconstruction proposals remain separate evidence for source-video review."
    else:
        summary = "Neither method supplies a jointly verified collision finding. Their outputs are available together, but missing candidates do not prove that no collision occurred."
    return CombinedEvidence(
        state="both_available",
        label="Combined report · both pipeline results available",
        reconstruction=reconstruction,
        video_analysis=video,
        summary=summary,
        disagreements=disagreements,
        same_event=same_event,
        same_event_detail=same_event_detail,
    )
