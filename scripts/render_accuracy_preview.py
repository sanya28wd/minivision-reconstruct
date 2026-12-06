"""Render source-frame-labelled before/after tracking previews without modifying selected evidence."""

import argparse
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.accuracy_benchmark import (
    AccuracyCorpus,
    TrackingPreview,
    verified_tracking_preview,
)
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector
from minivision_reconstruct.reconstruction.storage import read_record, write_record


def render_preview(
    cases_root: Path, run: Path, scene_revision: str, marker_revision: str, ffmpeg: str
) -> Path:
    media = ReplayMediaConnector(cases_root, run, scene_revision, marker_revision, 0)
    bundle = media.bundle
    destination = run / "accuracy_preview"
    if destination.exists():
        existing = verified_tracking_preview(run, bundle)
        if existing is None:
            raise ValueError("An existing tracking preview could not be verified.")
        return existing
    tracking = run.parents[1] / "tracks" / bundle.manifest.tracking_run
    tracking_manifest_sha256 = sha256_file(tracking / "run_manifest.json")
    tracking_video_sha256 = sha256_file(tracking / "tracking.avi")
    with TemporaryDirectory(prefix=".accuracy-preview-", dir=run) as temporary:
        staged = Path(temporary)
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-n",
                "-i",
                str(tracking / "tracking.avi"),
                "-an",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(staged / "tracks.mp4"),
            ],
            check=True,
            capture_output=True,
        )
        capture = cv2.VideoCapture(str(staged / "tracks.mp4"))
        count = 0
        try:
            while True:
                decoded, _image = capture.read()
                if not decoded:
                    break
                count += 1
        finally:
            capture.release()
        if count != len(bundle.source_frames):
            raise ValueError(
                f"Tracking preview contains {count} frames; expected {len(bundle.source_frames)}."
            )
        write_record(
            staged / "manifest.json",
            TrackingPreview(
                format="minivision.accuracy-tracking-preview/1",
                source_video_sha256=bundle.manifest.source_video_sha256,
                reconstruction_manifest_sha256=sha256_file(run / "manifest.json"),
                tracking_manifest_sha256=tracking_manifest_sha256,
                tracking_video_sha256=tracking_video_sha256,
                preview_sha256=sha256_file(staged / "tracks.mp4"),
                frame_count=count,
            ),
        )
        staged.rename(destination)
    return destination / "tracks.mp4"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cases-root", "corpus", "registry"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--ffmpeg", required=True)
    args = parser.parse_args()
    corpus = read_record(args.corpus, AccuracyCorpus)
    for case in (item for item in corpus.cases if item.split == "development"):
        validate_development_source(args.registry, case.source_video_sha256, case.split)
        for run, scene, marker in (
            (
                case.baseline_reconstruction,
                case.baseline_scene_revision,
                case.baseline_marker_revision,
            ),
            (
                case.candidate_reconstruction,
                case.candidate_scene_revision,
                case.candidate_marker_revision,
            ),
        ):
            print(
                render_preview(args.cases_root, run, scene, marker, args.ffmpeg),
                flush=True,
            )


if __name__ == "__main__":
    main()
