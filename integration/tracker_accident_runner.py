"""Run a track-conditioned video accident model in IncidentDesk's environment, exchanging source-bound files.

Only the owner's allowlisted public development original is sent to the provider.
The result contains observable accident/action proposals and no fault decision.
"""

from __future__ import annotations

import argparse
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from incident_report.ai.gemini import GeminiSettings, PublicResearchVideo
from incident_report.ai.google_video import GoogleVideoTransport
from incident_report.case_temporal import AccidentResult, SourceCitation
from incident_report.model_calls import ModelCall
from incident_report.reconstruction.accident_model import (
    PROMPT_VERSION,
    TemporalPacket,
    analyse_tracker_accident,
)
from pydantic import BaseModel, ConfigDict


class PublicManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    format: Literal["incidentdesk.public-research-clips/1"]
    clips: dict[str, str]


class AttemptJournal:
    """Append-only filesystem connector preserving failures as well as successful model responses."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, call: ModelCall) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(call.model_dump_json() + "\n")


def citations(
    packet: TemporalPacket, intervals: tuple[tuple[float, float], ...]
) -> tuple[SourceCitation, ...]:
    rows: list[SourceCitation] = []
    for index, (start, end) in enumerate(intervals):
        first = min(
            packet.source_frames, key=lambda frame: abs(frame.source_time - start)
        )
        last = min(packet.source_frames, key=lambda frame: abs(frame.source_time - end))
        rows.append(
            SourceCitation(
                item=index,
                start_frame=first.source_frame,
                start_source_time=first.source_time,
                end_frame=last.source_frame,
                end_source_time=last.source_time,
            )
        )
    return tuple(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--public-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(
            f"Refusing to overwrite temporal accident result: '{args.output}'."
        )
    payload = args.packet.read_bytes()
    packet = TemporalPacket.model_validate_json(payload)
    manifest = PublicManifest.model_validate_json(args.public_manifest.read_bytes())
    if packet.source_video_sha256 not in manifest.clips:
        raise ValueError(
            "This recording is not an owner-allowlisted public development clip; external analysis is refused."
        )
    source = Path(manifest.clips[packet.source_video_sha256])
    if hashlib.sha256(source.read_bytes()).hexdigest() != packet.source_video_sha256:
        raise ValueError(
            "Allowlisted original source SHA-256 does not match the tracker packet."
        )
    settings = GeminiSettings.from_env()
    transport = GoogleVideoTransport.from_env(settings)
    attempts = AttemptJournal(
        args.output.with_name(args.output.stem + ".attempts-" + uuid4().hex + ".jsonl")
    )
    try:
        assessment, calls, prompt_hash = analyse_tracker_accident(
            packet,
            PublicResearchVideo(source, True),
            settings,
            transport,
            attempts.record,
        )
    finally:
        transport.close()
    result = AccidentResult(
        format="incidentdesk.temporal-accident-result/1",
        created_at=datetime.now(UTC),
        source_video_sha256=packet.source_video_sha256,
        reconstruction_manifest_sha256=packet.reconstruction_manifest_sha256,
        observations_sha256=packet.observations_sha256,
        packet_sha256=hashlib.sha256(payload).hexdigest(),
        model=settings.model,
        prompt_version=PROMPT_VERSION,
        prompt_sha256=prompt_hash,
        assessment=assessment,
        contact_citations=citations(
            packet,
            tuple((row.start_seconds, row.end_seconds) for row in assessment.contacts),
        ),
        action_citations=citations(
            packet,
            tuple(
                (row.start_seconds, row.end_seconds)
                for row in assessment.observable_actions
            ),
        ),
        calls=calls,
        review_status="PROPOSED_BY_SYSTEM",
        fault_status="not_assessed",
        independently_verified=False,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(result.model_dump_json(indent=2) + "\n")
    print(
        f"{packet.case_id}: {assessment.classification}; {len(assessment.contacts)} contact hypotheses; {len(assessment.observable_actions)} source-linked actions; fault not assessed."
    )


if __name__ == "__main__":
    main()
