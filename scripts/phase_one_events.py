"""Score the four selected full-clip native incident runs against released impact times.

No new inference or human review is performed. One fixed primary proposal is chosen
without looking at truth. Missing participant/negative/geometry references stay null.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import UUID

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.evidence.phase_one import ReleasedImpactReference
from minivision_reconstruct.evidence.phase_zero import write_json
from minivision_reconstruct.incident.combined_evaluation import CONTACT, primary
from minivision_reconstruct.incident.models import IncidentEvent, IncidentManifest
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.models import require_child


def score_selected_events(
    registry: Path,
    references: Path,
    snapshot: Path,
    corpus: Path,
    cases: Path,
    output: Path,
) -> Path:
    if output.exists():
        raise FileExistsError(output)
    truth: dict[str, ReleasedImpactReference] = {
        row.clip_id: row
        for line in references.read_text().splitlines()
        if (row := ReleasedImpactReference.model_validate_json(line))
    }
    selected = json.loads(snapshot.read_bytes())
    if selected["read_only"] is not True:
        raise ValueError("Expected a read-only case selection snapshot.")
    source_cases = {
        UUID(row["case_id"].removeprefix("case-")): row
        for row in json.loads(corpus.read_bytes())["cases"]
        if row["split"] == "development"
    }
    rows: list[dict[str, object]] = []
    hashes: dict[str, str] = {
        str(path): sha256_file(path)
        for path in (registry, references, snapshot, corpus)
    }
    for selection in selected["cases"]:
        identifier: UUID = UUID(selection["case_id"])
        source = source_cases[identifier]
        reference: ReleasedImpactReference = truth[source["clip_id"]]
        if reference.source_video_sha256 != source["source_video_sha256"]:
            raise ValueError("Selected corpus/reference source hashes differ.")
        validate_development_source(
            registry, reference.source_video_sha256, "development"
        )
        case: Path = cases / ("case-" + identifier.hex)
        evidence_path: Path = case / "metadata/evidence_manifest.json"
        evidence = json.loads(evidence_path.read_bytes())
        if evidence["source_sha256"] != reference.source_video_sha256:
            raise ValueError(f"Native case evidence/source mismatch: {identifier}")
        run: Path = require_child(
            case / "analysis/incident" / selection["selection"]["incident_run"], case
        )
        manifest_path: Path = run / "manifest.json"
        manifest: IncidentManifest = IncidentManifest.model_validate_json(
            manifest_path.read_bytes()
        )
        if manifest.case_id != "case-" + identifier.hex or manifest.run_id != run.name:
            raise ValueError(f"Native incident manifest/run mismatch: {identifier}")
        for artifact in manifest.artifacts:
            path: Path = require_child(run / artifact.filename, run)
            if sha256_file(path) != artifact.sha256:
                raise ValueError(f"Native incident artifact hash mismatch: {path}")
            hashes[str(path)] = artifact.sha256
        for path in (evidence_path, manifest_path):
            hashes[str(path)] = sha256_file(path)
        events: tuple[IncidentEvent, ...] = tuple(
            IncidentEvent.model_validate_json(line)
            for line in (run / "events.jsonl").read_text().splitlines()
        )
        if len(events) != manifest.event_count:
            raise ValueError(f"Native incident event count mismatch: {identifier}")
        proposal = primary((row.model_dump(mode="json") for row in events), CONTACT)
        predicted: float | None = float(proposal["peak_time"]) if proposal else None
        error: float | None = (
            abs(predicted - reference.impact_seconds) if predicted is not None else None
        )
        rows.append(
            {
                "clip_id": reference.clip_id,
                "case_id": str(identifier),
                "source_sha256": reference.source_video_sha256,
                "incident_run": run.name,
                "event_count": len(events),
                "contact_proposals": sum(row.event_type in CONTACT for row in events),
                "near_miss_proposals": sum(
                    row.event_type == "near_miss_candidate" for row in events
                ),
                "released_impact_seconds": reference.impact_seconds,
                "primary_contact_seconds": predicted,
                "absolute_error_seconds": error,
                "within_half_second": error is not None and error <= 0.5,
                "within_one_second": error is not None and error <= 1.0,
                "participant_accuracy": None,
                "participant_reference_status": "no_verified_human_reference",
            }
        )
    if not rows:
        raise ValueError("No selected development cases to score.")
    write_json(
        output,
        {
            "format": "minivision.phase-one-selected-events/1",
            "clips": len(rows),
            "within_half_second": sum(
                row["within_half_second"] is True for row in rows
            ),
            "within_one_second": sum(row["within_one_second"] is True for row in rows),
            "cases": rows,
            "input_hashes": hashes,
            "false_alarms_per_hour": None,
            "metric_reconstruction_accuracy": None,
            "fault_accuracy": None,
            "limitations": [
                "Previously observed full-clip development outputs; not held-out accuracy.",
                "Primary contact selected by existing confidence/consequence/earliest rule without truth; near misses are not collision detections.",
                "Released first-impact timing does not establish exhaustive event precision or participant truth.",
                "No new video model calls, paid APIs, fitting or app selections changed.",
            ],
        },
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("registry", "references", "snapshot", "corpus", "cases", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    print(
        score_selected_events(
            args.registry,
            args.references,
            args.snapshot,
            args.corpus,
            args.cases,
            args.output,
        )
    )


if __name__ == "__main__":
    main()
