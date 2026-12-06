"""Re-run image-space incident proposals on cached development tracks with another incident config.

No detection or tracking is repeated: each cached `tracks.jsonl` is replayed through
`propose_image_incidents`. The output mirrors a development comparison (`results.json` +
`clips/<clip>/<variant>/events.jsonl`) so `evaluate_combined.py score --comparison` can read it.
Outputs are immutable: an existing directory is refused. Development split only.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import fields
from pathlib import Path

from minivision_reconstruct.domain.models import TrackRecord
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.image_space import (
    ImageIncidentConfig,
    propose_image_incidents,
)
from minivision_reconstruct.perception.real_evaluation import track_observations
from minivision_reconstruct.reconstruction.storage import read_record

_TRACK_FIELDS = {f.name for f in fields(TrackRecord)}


def load_tracks(path: Path) -> tuple[TrackRecord, ...]:
    rows = (
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    return tuple(
        TrackRecord(**{k: v for k, v in row.items() if k in _TRACK_FIELDS})
        for row in rows
    )


def rescore(comparison: Path, incident: Path, output: Path) -> Path:
    if output.exists():
        raise FileExistsError(
            f"{output} already exists; choose a new immutable output directory."
        )
    config = read_record(incident, ImageIncidentConfig)
    source = json.loads((comparison / "results.json").read_text(encoding="utf-8"))
    runs = []
    for run in source["runs"]:
        clip, variant = run["clip_id"], run["variant"]
        folder = comparison / "clips" / clip / variant
        width, height = run["source_dimensions"]
        events = propose_image_incidents(
            track_observations(load_tracks(folder / "tracks.jsonl")),
            "dev-" + clip,
            (width, height),
            config,
        )
        target = output / "clips" / clip / variant
        target.mkdir(parents=True)
        (target / "events.jsonl").write_text(
            "".join(event.model_dump_json() + "\n" for event in events)
        )
        runs.append(
            {"clip_id": clip, "variant": variant, "source_dimensions": [width, height]}
        )
    (output / "results.json").write_text(
        json.dumps(
            {
                "format": "minivision.development-rescore/1",
                "source_comparison": str(comparison),
                "source_results_sha256": sha256_file(comparison / "results.json"),
                "incident_config": str(incident),
                "incident_config_id": config.config_id,
                "incident_config_sha256": sha256_file(incident),
                "runs": runs,
            },
            indent=1,
        )
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", required=True, type=Path)
    parser.add_argument("--incident", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(rescore(args.comparison, args.incident, args.output))


if __name__ == "__main__":
    main()
