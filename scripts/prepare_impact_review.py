"""Prepare the predefined 20 development clips for human impact-label review.

PYTHONPATH=src .week6-venv/bin/python scripts/prepare_impact_review.py
--selection evaluation/real-footage/selection.csv --data-root data/accident/real
--registry data/registry.csv --work data/accident/real/impact-label-work/dev
--labels evaluation/real-footage/impact-labels/real_dev --reviewer Sanya

Cached detector proposals remain explicitly unverified drafts. Existing human labels
are preserved. No sealed test footage is read. The review inventory records source and
proposal hashes, remaining verification work, and the exact annotation-app command.
"""

import argparse
import json
from pathlib import Path

from label_impact_tracks import chosen_clips
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import ImpactLabel, label_from_choices, label_path, suggest_choices
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.models import require_child


def prepare_review(selection: Path, data_root: Path, registry: Path, work: Path, labels: Path, reviewer: str) -> Path:
    """Bind existing detector aids to development originals without certifying their choices."""
    clips = chosen_clips(selection, "real_dev", 4)
    if len(clips) != 20 or not reviewer.strip():
        raise ValueError("Impact review requires the predefined 20 development clips and a named human reviewer.")
    labels.mkdir(parents=True, exist_ok=True)
    inventory: list[dict[str, str]] = []
    for clip in clips:
        video = require_child(data_root.resolve() / clip["rgb_path"], data_root.resolve())
        source_hash = sha256_file(video)
        validate_development_source(registry, source_hash, "development")
        bound = {**clip, "source_video_sha256": source_hash}
        proposal_path = work / clip["local_video_id"] / "proposals.json"
        proposals = json.loads(proposal_path.read_bytes())
        frames = tuple(proposals["keyframes"])
        boxes = {int(frame): candidates for frame, candidates in proposals["proposals"].items()}
        width, height = int(clip["width"]), int(clip["height"])
        impact_box = tuple(
            float(clip[key]) * dimension
            for key, dimension in zip(("x1", "y1", "x2", "y2"), (width, height, width, height), strict=True)
        )
        roles = ("A",) if clip["type"] == "single" else ("A", "B")
        destination = label_path(labels, clip["local_video_id"])
        if not destination.exists():
            choices = suggest_choices(frames, boxes, int(clip["accident_frame"]), impact_box, roles, 3.0)
            label = label_from_choices(
                bound,
                frames,
                boxes,
                choices,
                "unverified-detector-proposals",
                f"Model-generated aid awaiting independent review by {reviewer}. Choices may be wrong, especially through impact; every keyframe must be checked.",
                "draft",
            )
            with destination.open("x", encoding="utf-8") as stream:
                stream.write(label.model_dump_json(indent=2) + "\n")
        saved = ImpactLabel.model_validate_json(destination.read_bytes())
        if saved.source_video_sha256 != source_hash or saved.split != "real_dev":
            raise ValueError(f"Existing label does not match this development source: {destination}")
        inventory.append(
            {
                "clip_id": clip["local_video_id"],
                "collision_type": clip["type"],
                "source_video_sha256": source_hash,
                "proposal_sha256": sha256_file(proposal_path),
                "label_sha256": sha256_file(destination),
                "status": saved.status,
                "reviewer": reviewer,
            }
        )
    output = work / "review-inventory.json"
    command = f"PYTHONPATH=src .week6-venv/bin/python -m streamlit run scripts/label_impact_app.py --server.address 127.0.0.1 --server.port 8530 -- --selection {selection} --split real_dev --per-type 4 --work {work} --data-root {data_root} --labels {labels} --annotator {reviewer} --policy configs/impact_assistance.json --registry {registry}"
    output.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "selection_sha256": sha256_file(selection),
                "registry_sha256": sha256_file(registry),
                "review_command": command,
                "clips": inventory,
                "verification_required": sum(item["status"] != "verified" for item in inventory),
            },
            indent=2,
        )
        + "\n"
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("selection", "data-root", "registry", "work", "labels"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--reviewer", required=True)
    args = parser.parse_args()
    print(prepare_review(args.selection, args.data_root, args.registry, args.work, args.labels, args.reviewer))


if __name__ == "__main__":
    main()
