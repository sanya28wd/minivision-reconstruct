"""Isolate fragment linking on cached 640px baseline tracks without repeating detector inference.

PYTHONPATH=src .week6-venv/bin/python scripts/compare_fragment_ablation.py
--comparison evaluation/real-footage/dev-comparison-001 --data-root data/accident/real
--registry data/registry.csv --config configs/fragment_linking.json
--output evaluation/real-footage/baseline-fragments-001

Source-region survival is a diagnostic only, never verified identity continuity.
The unchanged detector output and proposed links are retained for human review.
"""

from dataclasses import asdict
import argparse
import json
from pathlib import Path
from time import perf_counter

from minivision_reconstruct.domain.models import FrameRate
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_labels import _iou
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.perception.fragments import (
    FragmentConfig,
    apply_fragment_links,
    endpoint_appearance,
    propose_fragment_links,
    record_box,
)
from minivision_reconstruct.perception.real_evaluation import development_clips
from minivision_reconstruct.perception.review_workflow import load_track_records
from minivision_reconstruct.reconstruction.models import require_child
from minivision_reconstruct.reconstruction.storage import read_record, verify_hash


def compare_fragments(comparison: Path, data_root: Path, registry: Path, config_path: Path, output: Path) -> Path:
    """Preserve baseline inference and compare only the explicit fragment-association policy."""
    manifest_path = comparison / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    for name, digest in manifest["artifacts"].items():
        verify_hash(require_child(comparison / name, comparison), digest)
    if manifest["complete"] is not True:
        raise ValueError("Use a completed source-bound development comparison.")
    plan = json.loads((comparison / "plan.json").read_bytes())["plan"]
    clips = {clip.clip_id: clip for clip in development_clips(Path(plan["selection"]))}
    results = json.loads((comparison / "results.json").read_bytes())
    config = read_record(config_path, FragmentConfig)
    config_hash = sha256_file(config_path)
    implementation_hashes = {
        name: sha256_file(Path(name))
        for name in ("scripts/compare_fragment_ablation.py", "src/minivision_reconstruct/perception/fragments.py")
    }
    output.mkdir(parents=True, exist_ok=False)
    reports: list[dict[str, object]] = []
    for run in results["runs"]:
        if run["variant"] != "baseline-640":
            continue
        clip = clips[run["clip_id"]]
        validate_development_source(registry, run["source_video_sha256"], "development")
        video = require_child(data_root.resolve() / clip.relative_path, data_root.resolve())
        verify_hash(video, run["source_video_sha256"])
        records = load_track_records(
            comparison / "clips" / clip.clip_id / "baseline-640/tracks.jsonl", "dev-" + clip.clip_id, "baseline-640"
        )
        started = perf_counter()
        rate = FrameRate(round(run["source_fps"] * 1000000), 1000000)
        links = propose_fragment_links(records, endpoint_appearance(video, records, rate), config)
        linked = apply_fragment_links(records, links, "baseline-640-linked", config.interpolation_max_gap_frames)
        visible = tuple(record for record in linked if record.state in {"observed", "recovered"})
        tracks = {record.track_id for record in visible}
        width, height = run["source_dimensions"]
        region = (
            clip.impact_box[0] * width,
            clip.impact_box[1] * height,
            clip.impact_box[2] * width,
            clip.impact_box[3] * height,
        )
        at_impact = {
            record.track_id
            for record in visible
            if record.frame_number == clip.impact_frame and _iou(record_box(record), region) > 0
        }
        before = {record.track_id for record in visible if record.frame_number == clip.impact_frame - 1}
        after = {record.track_id for record in visible if record.frame_number == clip.impact_frame + 1}
        diagnostic = sorted(at_impact & before & after)
        if len(visible) != run["visible_observations"]:
            raise ValueError("Fragment linking changed the count of actual detector observations.")
        folder = output / clip.clip_id
        folder.mkdir()
        (folder / "tracks.jsonl").write_text(
            "".join(json.dumps(asdict(record), sort_keys=True) + "\n" for record in linked)
        )
        report = {
            "clip_id": clip.clip_id,
            "source_video_sha256": run["source_video_sha256"],
            "source_tracks_sha256": sha256_file(comparison / "clips" / clip.clip_id / "baseline-640/tracks.jsonl"),
            "original_track_count": run["unique_track_ids"],
            "linked_track_count": len(tracks),
            "diagnostic_before": run["diagnostic_ids_present_before_and_after_impact"],
            "diagnostic_after": diagnostic,
            "processing_seconds": perf_counter() - started,
            "links": [link.model_dump(mode="json") for link in links],
            "verified_identity_accuracy": None,
        }
        (folder / "links.json").write_text(json.dumps(report, indent=2) + "\n")
        reports.append(report)
    verify_hash(config_path, config_hash)
    for name, digest in implementation_hashes.items():
        verify_hash(Path(name), digest)
    (output / "results.json").write_text(
        json.dumps(
            {
                "format": "minivision.fragment-ablation/1",
                "comparison_manifest_sha256": sha256_file(manifest_path),
                "config_sha256": config_hash,
                "implementation_hashes": implementation_hashes,
                "runs": reports,
                "limitation": "Endpoint links and impact-region continuity are unverified hypotheses; independent participant labels are required for identity metrics.",
            },
            indent=2,
        )
        + "\n"
    )
    (output / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "artifacts": {
                    path.relative_to(output).as_posix(): sha256_file(path)
                    for path in sorted(output.rglob("*"))
                    if path.is_file()
                },
            },
            indent=2,
        )
        + "\n"
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("comparison", "data-root", "registry", "config", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(compare_fragments(args.comparison, args.data_root, args.registry, args.config, args.output))


if __name__ == "__main__":
    main()
