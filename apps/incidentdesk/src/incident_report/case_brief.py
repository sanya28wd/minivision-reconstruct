"""Source-bound, plain-language briefings for officers; producer outputs remain proposals."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from incident_report.case_fusion import CombinedEvidence, combine_case_findings
from incident_report.case_incident import incident_description
from incident_report.case_video_report import attached_report
from incident_report.cases import CaseRecord
from incident_report.domain import Report, Run, RunStatus
from incident_report.rules.models import FAULT_STATUS_COLORS, FaultStatus, PartyFault
from incident_report.storyline import build_summary

RECONSTRUCTION_MODEL = "Reconstruction model"
VIDEO_MODEL = "Gemini video analysis"
BOTH_MODELS = "Both models"
RULE_ENGINE = "Rule engine · from Gemini facts"
NOT_DETERMINED = "Not determined"


class BriefRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class BriefCitation(BriefRecord):
    view: str
    seconds: float
    frame: int | None
    url: str | None

    @property
    def clock(self) -> str:
        minutes, seconds = divmod(self.seconds, 60)
        return f"{int(minutes):02d}:{seconds:04.1f}"


class BriefLine(BriefRecord):
    text: str
    source: str
    status: str
    citation: BriefCitation | None


class EvidenceChannel(BriefRecord):
    name: str
    state: str
    description: str


class BriefRule(BriefRecord):
    party: str
    text: str
    status: str
    # Dubai Police form colour from the rule engine (pink / green / white) or grey for this report's abstention.
    colour: str
    citation: BriefCitation | None
    legal_references: tuple[str, ...]


class BriefFine(BriefRecord):
    """One official fine-schedule row the rule engine mapped to a party; figures are shown only as sourced."""

    party: str
    offence: str
    item_number: str
    aed: int | None
    black_points: int | None
    impound_days: int | None
    provisional: bool
    source_url: str
    citation: BriefCitation | None


class BriefReference(BriefRecord):
    """Case header: identifiers of the evidence, never an inferred location or incident time of day."""

    case_code: str
    received: str | None
    fingerprint: str


class CombinedFinding(BriefRecord):
    """One question answered by the model that is stronger at it, cross-checked by the other model.

    The choice of model per question is fixed in code (never a vote); a disagreement is shown, not resolved.
    """

    question: str
    answer: str
    method: str
    reason: str
    cross_check: str
    agreement: Literal["agree", "differ", "one_model", "none"]
    citation: BriefCitation | None


class ReconstructionResults(BriefRecord):
    """The reconstruction model's own results for the case, in one place."""

    available: bool
    track_count: int
    contacts: tuple[BriefLine, ...]
    proximity_alert_count: int
    geometry: str
    quality: str
    crash_window: str | None
    crash_alert: str | None
    limitations: tuple[str, ...]


class OfficerBrief(BriefRecord):
    heading: str
    summary: str
    outcome: str
    reference: BriefReference
    incident_description: BriefLine | None
    combined_evidence: CombinedEvidence
    recording: str
    duration: str
    parties: tuple[BriefLine, ...]
    sequence: tuple[BriefLine, ...]
    comparison: tuple[BriefLine, ...]
    rule_assessments: tuple[BriefRule, ...]
    fines: tuple[BriefFine, ...]
    proximity_alerts: tuple[BriefLine, ...]
    channels: tuple[EvidenceChannel, ...]
    limitations: tuple[str, ...]
    next_steps: tuple[str, ...]
    stills: tuple[BriefCitation, ...]
    # Older approved snapshots predate this table; they load with none.
    best_findings: tuple[CombinedFinding, ...] = ()


class VisualNote(BriefRecord):
    kind: Literal["visual_review"]
    category: Literal["participant", "event", "context"]
    description: str
    source_frame: int
    source_time: float
    source_video_sha256: str
    producer: str


class ContactCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)
    event_id: str
    event_type: str
    peak_time: float
    peak_frame: int
    time_window: tuple[float, float]
    track_ids: tuple[int, ...]


def bound_video_report(case: CaseRecord, analysis: Run | None) -> Report | None:
    """Only a valid completed report citing this recording belongs in its combined briefing."""
    imported = attached_report(case)
    if imported is not None:
        return imported
    if analysis is None or analysis.status is not RunStatus.SUCCEEDED or analysis.report is None:
        return None
    report = analysis.report
    if not report.is_valid or not any(view.sha256 == case.source_view.sha256 for view in report.views):
        return None
    return report


def _citation(case: CaseRecord, seconds: float, frame: int | None) -> BriefCitation:
    return BriefCitation(
        view=case.source_view.label or "Exterior camera",
        seconds=seconds,
        frame=frame,
        url=f"/cases/{case.case_id}?tab=tracks&frame={frame}" if frame is not None else None,
    )


def _visual_notes(case: CaseRecord) -> tuple[VisualNote, ...]:
    notes = tuple(
        VisualNote.model_validate(row) for row in case.result.observations if row.get("kind") == "visual_review"
    )
    if any(note.source_video_sha256 != case.source_view.sha256 for note in notes):
        raise ValueError("Visual review notes belong to a different original recording.")
    if any(not 0 <= note.source_frame < case.result.frame_count or note.source_time < 0 for note in notes):
        raise ValueError("Visual review notes must cite a frame inside the original recording.")
    return notes


def _contact_sequence(case: CaseRecord) -> tuple[BriefLine, ...]:
    rejected = {
        row["target_id"]
        for row in case.result.review_decisions
        if row.get("target_kind") == "event" and row.get("action") == "reject"
    }
    candidates = sorted(
        (
            ContactCandidate.model_validate(row)
            for row in case.result.events
            if row.get("event_type") in {"collision_candidate", "single_vehicle_candidate"}
            and row.get("event_id") not in rejected
        ),
        key=lambda row: row.peak_time,
    )
    groups: list[list[ContactCandidate]] = []
    for candidate in candidates:
        if (
            groups
            and candidate.time_window[0] <= max(item.time_window[1] for item in groups[-1])
            and any(set(candidate.track_ids) & set(item.track_ids) for item in groups[-1])
        ):
            groups = [*groups[:-1], [*groups[-1], candidate]]
        else:
            groups = [*groups, [candidate]]
    lines: list[BriefLine] = []
    for group in groups:
        event = group[0]
        corrections = [
            row
            for row in case.result.review_decisions
            if row.get("target_kind") == "event"
            and row.get("target_id") == event.event_id
            and row.get("action") == "modify"
        ]
        corrected_time = corrections[-1].get("modified_peak_time") if corrections else None
        seconds = float(corrected_time) if corrected_time is not None else event.peak_time
        frame = event.peak_frame if seconds == event.peak_time else None
        label = (
            "a possible single-vehicle incident"
            if event.event_type == "single_vehicle_candidate"
            else "possible contact between road users"
        )
        description = f"Trajectory analysis flags {label} for source-video review."
        if len(group) > 1:
            description += f" {len(group)} overlapping alerts are grouped here as one episode; they are not separate confirmed crashes."
        lines.append(
            BriefLine(
                text=description, source="Reconstruction", status="Proposal", citation=_citation(case, seconds, frame)
            )
        )
    return tuple(lines)


def _video_sequence(case: CaseRecord, report: Report) -> tuple[BriefLine, ...]:
    return tuple(
        BriefLine(
            text=item.text,
            source="Video analysis",
            status="Recorded observation",
            citation=_citation(case, item.timestamp_seconds, None),
        )
        for item in report.storyline
        if item.view_id == case.source_view.sha256
    )


def _limitations(case: CaseRecord, report: Report | None) -> tuple[str, ...]:
    measurement = (
        (
            "Positions follow an inferred road layout. Measured road distances, speed, and acceleration have not been established."
            if (case.result.calibration or {}).get("features")
            else "Paths show movement in the image. Measured road distances, speed, and acceleration have not been established."
        )
        if case.result.coordinate_unit != "m" or case.result.quality is None or not case.result.quality.scale_verified
        else "Road positions depend on the selected calibration. This report does not derive vehicle speed or acceleration."
    )
    issues = (
        ("Tracking gaps and uncertain positions can split one vehicle into several track identities.",)
        if case.result.quality is not None and case.result.quality.flagged_observations > 0
        else ()
    )
    independent = (
        ("A matching independent video-analysis report has not yet been supplied for this recording.",)
        if report is None
        else ()
    )
    return (
        measurement,
        *issues,
        *independent,
        "Injuries, driver identity, insurance details, and legal responsibility require separate officer verification.",
    )


def _rule_explanation(party: PartyFault) -> str:
    if party.status is not FaultStatus.CANNOT_DETERMINE:
        return f"{party.party_description}: {party.reason.replace('_', ' ')}"
    checks = tuple(
        description
        for marker, description in (
            ("movement", "the vehicles' movements"),
            ("approach_control_faced", "the signs or signals facing each approach"),
            ("signal_state", "the signal indication at the crossing time"),
            ("pair_relation", "the vehicles' positions relative to one another"),
            ("conflict_zone_type", "the road or junction layout"),
        )
        if marker in party.reason
    )
    text = f"Responsibility for {party.party_description} is unresolved on the available evidence."
    return text + (
        " Further checks are needed on " + ", ".join(checks) + "."
        if checks
        else " Officer examination of the cited evidence is required."
    )


def _rule_considerations(report: Report) -> tuple[BriefRule, ...]:
    views = {view.sha256: view.label or view.filename for view in report.views}
    return tuple(
        BriefRule(
            party=party.party_description,
            text=_rule_explanation(party),
            status=party.status.display_label,
            colour=FAULT_STATUS_COLORS[party.status],
            citation=BriefCitation(
                view=views[party.cited_facts[0].view_id],
                seconds=party.cited_facts[0].timestamp_seconds,
                frame=None,
                url=None,
            )
            if party.cited_facts
            else None,
            legal_references=tuple(
                dict.fromkeys(
                    (
                        *((f"{party.legal_source} · {party.article}",) if party.legal_source and party.article else ()),
                        *(f"{finding.legal_source} · {finding.article}" for finding in party.findings),
                    )
                )
            ),
        )
        for party in report.parties
    )


def _fines(report: Report) -> tuple[BriefFine, ...]:
    views = {view.sha256: view.label or view.filename for view in report.views}
    return tuple(
        BriefFine(
            party=violation.party_description,
            offence=violation.name_en,
            item_number=violation.item_number,
            aed=violation.aed,
            black_points=violation.black_points,
            impound_days=violation.impound_days,
            provisional=violation.is_provisional,
            source_url=violation.source_url,
            citation=BriefCitation(
                view=views.get(violation.cited_facts[0].view_id, "Source view"),
                seconds=violation.cited_facts[0].timestamp_seconds,
                frame=None,
                url=None,
            )
            if violation.cited_facts
            else None,
        )
        for violation in report.violations
    )


def _proximity_alerts(case: CaseRecord) -> tuple[BriefLine, ...]:
    """Near-miss proposals are kept for review but listed apart from findings: most are track-loss artefacts."""
    rejected = {
        row["target_id"]
        for row in case.result.review_decisions
        if row.get("target_kind") == "event" and row.get("action") == "reject"
    }
    alerts = sorted(
        (
            ContactCandidate.model_validate(row)
            for row in case.result.events
            if row.get("event_type") == "near_miss_candidate" and row.get("event_id") not in rejected
        ),
        key=lambda row: row.peak_time,
    )
    return tuple(
        BriefLine(
            text="Road users " + " and ".join(str(track) for track in alert.track_ids) + " came close in the image.",
            source="Reconstruction",
            status="Proximity alert · not a finding",
            citation=_citation(case, alert.peak_time, alert.peak_frame),
        )
        for alert in alerts
    )


def _case_reference(case: CaseRecord) -> BriefReference:
    return BriefReference(
        case_code="ID-" + case.case_id.hex[:8].upper(),
        received=case.created_at.strftime("%d %b %Y"),
        fingerprint=case.source_view.sha256[:12],
    )


def build_case_brief(case: CaseRecord, analysis: Run | None, comparisons: tuple[dict[str, Any], ...]) -> OfficerBrief:
    """Combine same-recording findings without turning machine agreement into officer approval."""
    report = bound_video_report(case, analysis)
    description = incident_description(case)
    notes = _visual_notes(case)
    contact_lines = _contact_sequence(case)
    video_lines = _video_sequence(case, report) if report is not None else ()
    visual_lines = tuple(
        BriefLine(
            text=note.description,
            source=note.producer,
            status="AI-assisted draft",
            citation=_citation(case, note.source_time, note.source_frame),
        )
        for note in notes
        if note.category == "event"
    )
    if visual_lines:
        focus = visual_lines[len(visual_lines) // 2].citation
        if focus is not None:
            contact_lines = tuple(
                sorted(
                    contact_lines,
                    key=lambda line: abs(line.citation.seconds - focus.seconds) if line.citation else float("inf"),
                )
            )[:2]
    parties = (
        tuple(
            BriefLine(
                text=party.description,
                source="Video analysis",
                status="Identity unverified",
                citation=_citation(case, party.timestamp_seconds, None),
            )
            for party in report.facts.parties
            if party.view_id == case.source_view.sha256
        )
        if report is not None and report.facts is not None
        else ()
    )
    if not parties:
        parties = tuple(
            BriefLine(
                text=note.description,
                source=note.producer,
                status="AI-assisted description",
                citation=_citation(case, note.source_time, note.source_frame),
            )
            for note in notes
            if note.category == "participant"
        )
    ordered = tuple(
        sorted(
            (*video_lines, *visual_lines, *contact_lines),
            key=lambda line: line.citation.seconds if line.citation is not None else -1,
        )
    )
    sequence = ordered[:10]
    if visual_lines:
        summary = visual_lines[len(visual_lines) // 2].text
        if len(visual_lines) > 1:
            summary += " " + visual_lines[-1].text
    elif report is not None:
        summary = build_summary(report)
    elif contact_lines:
        summary = "The reconstruction identifies a possible incident in this recording. Contact, the involved vehicles, and the circumstances still require source-video review."
    else:
        summary = "The original recording is available for examination. The current automated evidence does not establish a confirmed collision."
    compared = tuple(
        BriefLine(
            text=row["reason"],
            source="Same-recording cross-check",
            status={
                "agree": "Consistent",
                "cannot_compare": "Not yet comparable",
                "model_miss": "Different findings",
                "tracker_miss": "Tracking did not identify contact",
                "disagree": "Different findings",
            }.get(row["state"], "Needs review"),
            citation=_citation(case, float(row["producer_time"]), row["producer_frame"])
            if row.get("producer_time") is not None
            else None,
        )
        for row in comparisons
    )
    independent_state = "Available" if report is not None else "Awaiting matching report"
    channels: tuple[EvidenceChannel, ...] = (
        EvidenceChannel(
            name=RECONSTRUCTION_MODEL,
            state="Available" if case.result.reconstruction_run else "Not yet built",
            description="Tracks movement and identifies episodes to inspect. Repeated alerts are grouped; uncertain identities remain visible.",
        ),
        EvidenceChannel(
            name=VIDEO_MODEL,
            state=independent_state,
            description=f"Saved {report.provenance} observations for this original recording."
            if report is not None
            else "Import a saved Gemini analysis of this exact video to combine the two methods. Reports from other clips stay separate.",
        ),
    )
    if notes:
        channels = (
            *channels,
            EvidenceChannel(
                name="Visual briefing",
                state="AI-assisted draft",
                description="Source-linked visual notes prepared for this development demonstration; independent human confirmation is pending.",
            ),
        )
    steps: tuple[str, ...] = (
        "Inspect the cited contact interval and confirm which road users are involved.",
        "Resolve tracking gaps and link track identities to the described vehicles.",
        "Check the visible traffic controls and obtain any additional camera or witness evidence.",
    )
    if report is None:
        steps = (
            *steps,
            "Add the matching saved video-analysis report before assessing agreement between the two methods.",
        )
    moments = tuple(
        line.citation
        for line in (*visual_lines, *contact_lines)
        if line.citation is not None and line.citation.frame is not None
    )
    stills = tuple(dict.fromkeys(moment.frame for moment in moments))[:3]
    combined = combine_case_findings(case, report, analysis, comparisons)
    return OfficerBrief(
        heading="Incident examination brief",
        summary=summary,
        outcome="Draft · officer review required",
        reference=_case_reference(case),
        combined_evidence=combined,
        best_findings=_best_findings(case, report, combined),
        incident_description=BriefLine(
            text=description.note,
            source=description.reported_by + " · user report; source frame linked by AI-assisted review",
            status=description.label,
            citation=_citation(case, description.source_time, description.source_frame),
        )
        if description is not None
        else None,
        recording=case.source_view.label or "Fixed-camera CCTV",
        duration=f"{case.source_view.duration_seconds:.1f} seconds"
        if case.source_view.duration_seconds is not None
        else "Duration not recorded",
        parties=parties,
        sequence=sequence,
        comparison=compared,
        rule_assessments=_rule_considerations(report) if report is not None else (),
        fines=_fines(report) if report is not None else (),
        proximity_alerts=_proximity_alerts(case),
        channels=channels,
        limitations=_limitations(case, report),
        next_steps=steps,
        stills=tuple(next(moment for moment in moments if moment.frame == frame) for frame in stills),
    )


def _geometry_state(case: CaseRecord) -> str:
    quality = case.result.quality
    if case.result.coordinate_unit == "m" and quality is not None and quality.scale_verified:
        return "Measured road plane"
    if (case.result.calibration or {}).get("features"):
        return "Inferred road layout · unmeasured"
    return "Image coordinates · unmeasured"


def _crash_window_summary(case: CaseRecord) -> str | None:
    window = case.result.crash_window
    if not window:
        return None
    counts = window.get("identity_counts") or {}
    text = (
        f"Tracked through the crash at {float(window['crash_time_seconds']):.2f} s: "
        f"{int(counts.get('kept', 0))} kept their identity, {int(counts.get('relinked', 0))} re-linked, "
        f"{int(counts.get('estimated', 0))} estimated, {int(counts.get('uncertain', 0))} uncertain."
    )
    uncertain = window.get("uncertain_identities") or []
    if uncertain:
        text += " Paths of " + ", ".join(f"#{int(t)}" for t in uncertain) + " are not continuous through the impact."
    return text


def _crash_alert_proposals(case: CaseRecord) -> list[dict[str, Any]]:
    scan = case.result.crash_alert or {}
    return sorted(scan.get("proposals") or [], key=lambda p: float(p["source_time_seconds"]))


def _crash_alert_summary(case: CaseRecord) -> str | None:
    """The whole-clip crash-alert scan in one sentence; a proposal for review, never a finding."""
    scan = case.result.crash_alert
    if not scan:
        return None
    proposals = _crash_alert_proposals(case)
    seconds = float(scan["covered_seconds"][1])
    if not proposals:
        return f"Crash-alert scan of {seconds:.1f} s: no possible collision proposed (this does not show that no crash happened)."
    times = ", ".join(f"{float(p['source_time_seconds']):.2f} s" for p in proposals)
    return f"Crash-alert scan of {seconds:.1f} s: possible collision at {times}, confirmed by the track check; for review only."


def _crash_alert_citation(case: CaseRecord) -> BriefCitation | None:
    proposals = _crash_alert_proposals(case)
    if not proposals:
        return None
    return _citation(case, float(proposals[0]["source_time_seconds"]), int(proposals[0]["source_frame"]))


def reconstruction_results(case: CaseRecord) -> ReconstructionResults:
    """Everything the reconstruction model proposes for this case, without the video analysis."""
    available = case.result.reconstruction_run is not None
    quality = case.result.quality
    return ReconstructionResults(
        available=available,
        track_count=case.result.track_count,
        contacts=_contact_sequence(case) if available else (),
        proximity_alert_count=len(_proximity_alerts(case)) if available else 0,
        geometry=_geometry_state(case),
        quality="Not assessed"
        if quality is None
        else "Ready for review"
        if quality.review_allowed
        else "Review blocked by quality checks",
        crash_window=_crash_window_summary(case),
        crash_alert=_crash_alert_summary(case),
        limitations=(
            "Track numbers are tracker identities, not verified vehicles.",
            "Contact candidates are proposals from tracked positions; the model is weak at detecting contact on its "
            "own, so a missing candidate does not show that no collision happened.",
            "No speed or acceleration is derived from the video.",
        ),
    )


def _plain_fact(text: str) -> str:
    """'conflict_zone_type: signalised_junction' -> 'Conflict zone type: signalised junction.' (wording unchanged)."""
    if ":" in text and " " not in text.split(":", 1)[0]:
        key, value = text.split(":", 1)
        text = f"{key.replace('_', ' ').capitalize()}: {value.strip().replace('_', ' ')}"
    return text if text.endswith(".") else text + "."


def _fault_answer(report: Report) -> str:
    labels = {party.status.display_label for party in report.parties}
    if len(report.parties) > 1 and len(labels) == 1:
        return f"All {len(report.parties)} parties: {labels.pop()}"
    return "; ".join(f"{party.party_description}: {party.status.display_label}" for party in report.parties)


def _best_findings(case: CaseRecord, report: Report | None, combined: CombinedEvidence) -> tuple[CombinedFinding, ...]:
    """Answer each question from the model that is stronger at it; the other model is the cross-check.

    Fixed allocation: contact and what people did come from the video analysis (it reads the image content);
    contact time, positions and paths come from the reconstruction model (frame-exact, tracked). Fault comes only
    from the rule engine on the video analysis's facts. Disagreements are shown, never voted away.
    """
    built = case.result.reconstruction_run is not None
    contacts = _contact_sequence(case) if built else ()
    first_contact = contacts[0].citation if contacts else None
    video = report.incident_status if report is not None else None
    video_contact = report.summary_citation if report is not None else None
    video_citation = _citation(case, video_contact.timestamp_seconds, None) if video_contact is not None else None
    rows: list[CombinedFinding] = []

    # 1. Did a collision happen?
    recon_says = (
        "a collision candidate was proposed"
        if contacts
        else "no collision candidate (this does not show absence of contact)"
        if built
        else "reconstruction not built yet"
    )
    alert = _crash_alert_summary(case)
    if alert:
        recon_says += ". " + alert[0].lower() + alert[1:].rstrip(".")
    alert_citation = _crash_alert_citation(case)
    if video is None:
        rows.append(
            CombinedFinding(
                question="Did a collision happen?",
                answer="Possible contact proposed · needs the video analysis"
                if contacts or alert_citation
                else "Not established",
                method=RECONSTRUCTION_MODEL if contacts or alert_citation else NOT_DETERMINED,
                reason="The Gemini video analysis for this recording is not available yet; contact is normally judged from it.",
                cross_check=f"{RECONSTRUCTION_MODEL}: {recon_says}.",
                agreement="one_model" if contacts or alert_citation else "none",
                citation=first_contact or alert_citation,
            )
        )
    elif video == "Collision" and contacts:
        rows.append(
            CombinedFinding(
                question="Did a collision happen?",
                answer="Yes · reported by both models",
                method=BOTH_MODELS,
                reason="Gemini reads contact from the video; the reconstruction model independently proposes contact from tracked positions.",
                cross_check=combined.same_event_detail,
                agreement="agree",
                citation=video_citation or first_contact,
            )
        )
    elif video in {"No Incident", "No collision"} and contacts:
        rows.append(
            CombinedFinding(
                question="Did a collision happen?",
                answer="Not established · the models differ",
                method=NOT_DETERMINED,
                reason="Neither model overrides the other. Inspect the cited interval.",
                cross_check=f"{VIDEO_MODEL}: {video}. {RECONSTRUCTION_MODEL}: {recon_says}.",
                agreement="differ",
                citation=first_contact,
            )
        )
    else:
        answer = {"Collision": "Yes · contact reported", "Cannot Determine": "Cannot determine"}.get(
            video, "No collision reported"
        )
        rows.append(
            CombinedFinding(
                question="Did a collision happen?",
                answer=answer,
                method=VIDEO_MODEL,
                reason="Contact is judged from the image content by the video analysis; the reconstruction model's contact detector is a cross-check.",
                cross_check=f"{RECONSTRUCTION_MODEL}: {recon_says}.",
                agreement="differ"
                if (video == "Collision" and built) or (video in {"No Incident", "No collision"} and alert_citation)
                else "one_model",
                citation=video_citation or (alert_citation if video in {"No Incident", "No collision"} else None),
            )
        )

    # 2. When did contact happen?
    if combined.same_event == "confirmed" and first_contact is not None:
        rows.append(
            CombinedFinding(
                question="When did contact happen?",
                answer=f"{first_contact.clock} · source frame {first_contact.frame}",
                method=RECONSTRUCTION_MODEL,
                reason="Frame-exact time from tracked positions; it falls inside the Gemini contact interval.",
                cross_check=f"{VIDEO_MODEL}: same contact, same two road users.",
                agreement="agree",
                citation=first_contact,
            )
        )
    elif video_citation is not None:
        citation = video_citation
        rows.append(
            CombinedFinding(
                question="When did contact happen?",
                answer=f"About {citation.clock}",
                method=VIDEO_MODEL,
                reason="The reconstruction has not been matched to this contact, so the video analysis time is used.",
                cross_check=f"{RECONSTRUCTION_MODEL}: "
                + (
                    f"candidate at {first_contact.clock}; {combined.same_event_detail}"
                    if first_contact
                    else "no matching candidate."
                ),
                agreement="differ" if combined.same_event == "different_time" else "one_model",
                citation=citation,
            )
        )
    elif first_contact is not None:
        rows.append(
            CombinedFinding(
                question="When did contact happen?",
                answer=f"Possibly {first_contact.clock} · source frame {first_contact.frame} · proposal",
                method=RECONSTRUCTION_MODEL,
                reason="Only the reconstruction model proposes a contact time.",
                cross_check=f"{VIDEO_MODEL}: "
                + ("no contact reported." if report is not None else "not available yet."),
                agreement="one_model",
                citation=first_contact,
            )
        )

    # 3. Which road users were involved?
    parties = (
        [p for p in report.facts.parties if p.view_id == case.source_view.sha256]
        if report is not None and report.facts is not None
        else []
    )
    candidate_tracks = next(
        (
            tuple(row.get("track_ids") or ())
            for row in case.result.events
            if row.get("event_type") in {"collision_candidate", "single_vehicle_candidate"}
        ),
        (),
    )
    if parties:
        rows.append(
            CombinedFinding(
                question="Which road users were involved?",
                answer="; ".join(p.description for p in parties[:3])
                + (f" (+{len(parties) - 3} more)" if len(parties) > 3 else ""),
                method=VIDEO_MODEL,
                reason="Vehicle descriptions (colour, type) come from the image content.",
                cross_check=f"{RECONSTRUCTION_MODEL}: "
                + (
                    "tracks "
                    + " and ".join(f"#{t}" for t in candidate_tracks)
                    + (
                        " are mapped to these parties."
                        if combined.same_event == "confirmed"
                        else " are not yet mapped to these parties."
                    )
                    if candidate_tracks
                    else "no contact tracks to map."
                ),
                agreement="agree" if combined.same_event == "confirmed" else "one_model",
                citation=_citation(case, parties[0].timestamp_seconds, None),
            )
        )
    elif candidate_tracks:
        rows.append(
            CombinedFinding(
                question="Which road users were involved?",
                answer="Tracks " + " and ".join(f"#{t}" for t in candidate_tracks) + " · identities unverified",
                method=RECONSTRUCTION_MODEL,
                reason="No video-analysis party descriptions are available.",
                cross_check=f"{VIDEO_MODEL}: "
                + ("no parties reported." if report is not None else "not available yet."),
                agreement="one_model",
                citation=first_contact,
            )
        )

    # 4. How did they move?
    if built:
        movement = f"{case.result.track_count} tracked road users · {_geometry_state(case).lower()}."
        crash = _crash_window_summary(case)
        rows.append(
            CombinedFinding(
                question="How did they move before and through the crash?",
                answer=movement + (" " + crash if crash else ""),
                method=RECONSTRUCTION_MODEL,
                reason="Tracked positions at every source frame, with gaps kept visible; the video analysis gives a narrative only.",
                cross_check=f"{VIDEO_MODEL}: "
                + (
                    f"{len(report.storyline)} cited steps in its sequence."
                    if report is not None
                    else "not available yet."
                ),
                agreement="one_model",
                citation=first_contact,
            )
        )

    # 5. Driver actions, signals and road conditions
    if report is not None and report.facts is not None:
        behaviour = [f for f in report.facts.behaviour_observations if f.view_id == case.source_view.sha256]
        conditions = [f for f in report.facts.location_conditions if f.view_id == case.source_view.sha256]
        if behaviour or conditions:
            shown = [_plain_fact(f.description) for f in (*behaviour, *conditions)][:2]
            rows.append(
                CombinedFinding(
                    question="What did drivers do, and what controlled the road?",
                    answer=" ".join(shown)
                    + (
                        f" ({len(behaviour) + len(conditions)} observations in total.)"
                        if len(behaviour) + len(conditions) > 2
                        else ""
                    ),
                    method=VIDEO_MODEL,
                    reason="Signals, indicators, lane markings and conditions are read from the image content.",
                    cross_check=f"{RECONSTRUCTION_MODEL}: tracks positions only; it does not read signals or driver actions.",
                    agreement="one_model",
                    citation=_citation(case, (behaviour or conditions)[0].timestamp_seconds, None),
                )
            )

    # 6. Fault (advisory)
    if report is not None and report.parties:
        rows.append(
            CombinedFinding(
                question="Fault status (advisory)",
                answer=_fault_answer(report),
                method=RULE_ENGINE,
                reason="Fault comes only from the official rules applied to cited video facts. The officer confirms or overrides each status.",
                cross_check=f"{RECONSTRUCTION_MODEL}: its contribution proposals are never used for fault.",
                agreement="one_model",
                citation=None,
            )
        )
    else:
        rows.append(
            CombinedFinding(
                question="Fault status (advisory)",
                answer="Not determined by this report",
                method=NOT_DETERMINED,
                reason="Fault needs reviewed video facts read by the rule engine.",
                cross_check=f"{RECONSTRUCTION_MODEL}: its contribution proposals are never used for fault.",
                agreement="none",
                citation=None,
            )
        )

    # 7. Speed
    rows.append(
        CombinedFinding(
            question="How fast were they going?",
            answer="Not derived",
            method=NOT_DETERMINED,
            reason="Neither model measures speed from this video.",
            cross_check="Road positions are " + _geometry_state(case).lower() + ".",
            agreement="none",
            citation=None,
        )
    )
    return tuple(rows)


def build_sample_brief(report: Report) -> OfficerBrief:
    """Present a recorded Gemini analysis sample without attaching unrelated reconstruction evidence."""
    views = {view.sha256: view.label or view.filename for view in report.views}
    parties = (
        tuple(
            BriefLine(
                text=party.description,
                source="Recorded video analysis",
                status="Identity unverified",
                citation=BriefCitation(
                    view=views[party.view_id], seconds=party.timestamp_seconds, frame=None, url=None
                ),
            )
            for party in report.facts.parties
        )
        if report.facts is not None
        else ()
    )
    sequence = tuple(
        BriefLine(
            text=item.text,
            source="Recorded video analysis",
            status="Recorded observation",
            citation=BriefCitation(view=views[item.view_id], seconds=item.timestamp_seconds, frame=None, url=None),
        )
        for item in report.storyline
    )
    return OfficerBrief(
        heading="Recorded video examination",
        summary=build_summary(report),
        outcome=report.incident_status,
        reference=BriefReference(
            case_code="SAMPLE-" + report.run_id.hex[:6].upper(),
            received=None,
            fingerprint=report.views[0].sha256[:12] if report.views else "unavailable",
        ),
        combined_evidence=CombinedEvidence(
            state="partial",
            label="Partial combined report · reconstruction not supplied",
            reconstruction="Not attached",
            video_analysis=report.incident_status,
            summary="This saved video analysis requires a reconstruction of the same original recording before the two methods can be combined.",
            disagreements=(),
            same_event="not_applicable",
            same_event_detail="The original recording for this sample is not available, so no reconstruction can be compared with it.",
        ),
        incident_description=None,
        recording="Research footage · saved Gemini analysis",
        duration="Original video not included",
        parties=parties,
        sequence=sequence,
        comparison=(),
        rule_assessments=_rule_considerations(report),
        fines=_fines(report),
        proximity_alerts=(),
        channels=(
            EvidenceChannel(
                name=VIDEO_MODEL,
                state="Recorded result",
                description=f"Replayed through the current report engine. Producer: {report.provenance}.",
            ),
            EvidenceChannel(
                name=RECONSTRUCTION_MODEL,
                state="Not attached",
                description="A matching reconstruction of this recording is required for a combined finding.",
            ),
        ),
        limitations=(
            "This example contains authentic recorded model responses. The original research video is not included in this checkout.",
            "This demonstration is not an officer-approved determination of liability.",
        ),
        next_steps=(
            "Supply the original recording and a reconstruction with its matching source fingerprint to combine this analysis.",
        ),
        stills=(),
    )
