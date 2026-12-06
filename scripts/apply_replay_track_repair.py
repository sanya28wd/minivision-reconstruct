"""Apply a source-bound AI-assisted identity/gap repair as append-only review events.

The plan retains its AI attribution. Existing automatic tracks, label references and
review snapshots are never rewritten. Retrying the same plan reuses its event steps.
"""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from minivision_reconstruct.domain.models import ReviewAction
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.review_workflow import (
    append_review_event,
    load_track_records,
    open_review_context,
    read_review_events,
)


class GapRepair(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    track_id: int
    start_frame: int
    end_frame: int


class RepairActions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    primary_track: int
    duplicate_track: int
    prefer_duplicate_through_frame: int
    gaps: tuple[GapRepair, ...]


class RepairPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    schema_version: str
    case_id: str
    tracking_run: str
    source_video_sha256: str
    reviewer: str
    track_repair: RepairActions


def apply_plan(plan_path: Path, cases_root: Path, registry: Path, receipt: Path) -> Path:
    """Validate development provenance before appending an explicitly attributed repair sequence."""
    plan = RepairPlan.model_validate_json(plan_path.read_bytes())
    validate_development_source(registry, plan.source_video_sha256, "development")
    context = open_review_context(cases_root, plan.case_id, plan.tracking_run)
    if context.evidence_manifest.preserved_sha256 != plan.source_video_sha256:
        raise ValueError("Repair plan belongs to a different original recording.")
    original = load_track_records(context.source_records_path, plan.case_id, plan.tracking_run)
    repair = plan.track_repair
    duplicate_frames = {
        row.frame_number
        for row in original
        if row.track_id == repair.duplicate_track
        and row.bbox_x1 is not None
        and row.frame_number <= repair.prefer_duplicate_through_frame
    }
    primary_frames = {
        row.frame_number for row in original if row.track_id == repair.primary_track and row.bbox_x1 is not None
    }
    steps: list[tuple[ReviewAction, dict[str, object]]] = [
        ("delete_observation", {"track_id": repair.primary_track, "frame_number": frame})
        for frame in sorted(duplicate_frames & primary_frames)
    ]
    steps.append(("merge", {"primary_track_id": repair.primary_track, "secondary_track_id": repair.duplicate_track}))
    for gap in repair.gaps:
        # Replace an existing automatic interpolation explicitly so its origin is retained in the event history.
        interpolated = sorted(
            row.frame_number
            for row in original
            if row.track_id == gap.track_id
            and gap.start_frame <= row.frame_number <= gap.end_frame
            and row.state == "interpolated"
            and row.bbox_x1 is not None
        )
        steps.extend(
            ("delete_observation", {"track_id": gap.track_id, "frame_number": frame}) for frame in interpolated
        )
        timestamps = {
            str(frame): next(
                row.timestamp_seconds
                for row in original
                if row.frame_number == frame and row.state in {"observed", "recovered"}
            )
            for frame in range(gap.start_frame, gap.end_frame + 1)
        }
        steps.append(("repair_gap", {**gap.model_dump(), "timestamps": timestamps}))
    digest = sha256_file(plan_path)
    events = read_review_events(context.event_log_path, plan.case_id, plan.tracking_run)
    for index, (action, parameters) in enumerate(steps):
        payload = {
            **parameters,
            "repair_plan_sha256": digest,
            "repair_step": index,
            "note": "AI-assisted development correction; not independently human verified. Gap fills remain explicit interpolations.",
        }
        existing = tuple(
            event
            for event in events
            if event.payload.get("repair_plan_sha256") == digest and event.payload.get("repair_step") == index
        )
        if existing:
            if len(existing) != 1 or existing[0].action != action or existing[0].payload != payload:
                raise ValueError(f"Conflicting saved track repair step {index} for {plan.case_id}.")
        else:
            append_review_event(context, plan.reviewer, action, payload)
    result = {
        "format": "minivision.ai-assisted-track-repair/1",
        "human_verified": False,
        "plan_sha256": digest,
        "source_tracks_sha256": context.source_records_sha256,
        "source_video_sha256": plan.source_video_sha256,
        "reviewer": plan.reviewer,
        "events": [
            asdict(event)
            for event in read_review_events(context.event_log_path, plan.case_id, plan.tracking_run)
            if event.payload.get("repair_plan_sha256") == digest
        ],
    }
    if receipt.exists():
        if json.loads(receipt.read_bytes()) != result:
            raise ValueError("An existing repair receipt differs from the completed event sequence.")
    else:
        receipt.parent.mkdir(parents=True, exist_ok=True)
        with receipt.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(result, sort_keys=True, indent=2, allow_nan=False) + "\n")
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "cases-root", "registry", "receipt"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(apply_plan(args.plan, args.cases_root, args.registry, args.receipt))


if __name__ == "__main__":
    main()
