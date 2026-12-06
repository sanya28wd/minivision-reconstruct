"""Score one completed development comparison after human verification, without rerunning inference.

PYTHONPATH=src .week6-venv/bin/python scripts/score_impact_review.py
--comparison evaluation/real-footage/dev-comparison-001 --registry data/registry.csv
--labels evaluation/real-footage/impact-labels/real_dev
--output evaluation/real-footage/verified-impact-comparison-001.json

Only verified, source-bound labels are scored. Missing/draft labels stay explicit.
Coverage concerns the annotated colliding participants, not every vehicle in a frame;
therefore it is not detector precision, whole-scene recall, or an event benchmark.
"""

import argparse
import json
from pathlib import Path

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import ImpactLabel, label_path, track_continuity
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.fragments import record_box
from minivision_reconstruct.perception.review_workflow import load_track_records
from minivision_reconstruct.reconstruction.models import require_child
from minivision_reconstruct.reconstruction.storage import verify_hash


def score_review(comparison: Path, registry: Path, labels: Path, output: Path) -> Path:
    """Use the same verified label snapshot for all variants, retaining each exact annotation as evidence."""
    manifest = json.loads((comparison / "manifest.json").read_bytes())
    if manifest["complete"] is not True:
        raise ValueError("Complete the development comparison before scoring impact labels.")
    for relative, digest in manifest["artifacts"].items():
        verify_hash(require_child(comparison / relative, comparison), digest)
    results = json.loads((comparison / "results.json").read_bytes())
    if results["complete"] is not True:
        raise ValueError("The development comparison is incomplete.")
    source_hashes: dict[str, str] = {}
    for run in results["runs"]:
        previous = source_hashes.get(run["clip_id"])
        if previous is not None and previous != run["source_video_sha256"]:
            raise ValueError("Comparison variants reference different source videos.")
        source_hashes[run["clip_id"]] = run["source_video_sha256"]
    verified: dict[str, ImpactLabel] = {}
    missing: dict[str, str] = {}
    for clip_id, source_hash in source_hashes.items():
        path = label_path(labels, clip_id)
        if not path.exists():
            missing[clip_id] = "not in the currently annotated subset"
            continue
        label = ImpactLabel.model_validate_json(path.read_bytes())
        if label.status != "verified":
            missing[clip_id] = "awaiting human verification"
            continue
        if label.source_video_sha256 != source_hash or label.clip_id != clip_id or label.split != "real_dev":
            raise ValueError(f"Verified label does not match the development comparison: {path}")
        validate_development_source(registry, source_hash, "development")
        verified[clip_id] = label
    scores: list[dict[str, object]] = []
    for run in results["runs"]:
        clip_id, variant = run["clip_id"], run["variant"]
        if clip_id not in verified:
            continue
        label = verified[clip_id]
        path = require_child(comparison / "clips" / clip_id / variant / "tracks.jsonl", comparison)
        records = load_track_records(path, "dev-" + clip_id, variant)
        tracks: dict[int, dict[int, tuple[float, float, float, float]]] = {}
        for record in records:
            if record.state in {"observed", "recovered"}:
                tracks.setdefault(record.track_id, {})[record.frame_number] = record_box(record)
        continuity = track_continuity(label, tracks, 0.3)
        scores.append(
            {
                "clip_id": clip_id,
                "variant": variant,
                "source_video_sha256": run["source_video_sha256"],
                "tracks_sha256": sha256_file(path),
                "annotation": label.model_dump(mode="json"),
                "roles": continuity,
            }
        )
    document = {
        "format": "minivision.verified-impact-comparison/1",
        "comparison_manifest_sha256": sha256_file(comparison / "manifest.json"),
        "registry_sha256": sha256_file(registry),
        "verified_clips": len(verified),
        "unverified_or_unlabelled": missing,
        "scores": scores,
        "limitations": [
            "Only human-verified source-bound colliding road users are scored.",
            "Other road users and completely unlabelled intervals are unassessed; no whole-scene precision or false-alarm estimate is reported.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(document, sort_keys=True, indent=2, allow_nan=False) + "\n")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("comparison", "registry", "labels", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(score_review(args.comparison, args.registry, args.labels, args.output))


if __name__ == "__main__":
    main()
