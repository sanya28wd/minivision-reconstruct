"""Audit source-bound report windows with a local detector; accepted reconstruction inputs remain immutable."""

import argparse
from pathlib import Path

from minivision_reconstruct.reconstruction.guided_recheck import run_guided_recheck
from minivision_reconstruct.reconstruction.models import require_child, require_identifier


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root", type=Path, required=True)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--scene-revision", required=True)
    parser.add_argument("--marker-revision", required=True)
    parser.add_argument("--guidance", type=Path, required=True)
    parser.add_argument("--guidance-sha256", required=True)
    parser.add_argument("--detector", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--padding-seconds", type=float, required=True)
    parser.add_argument("--overlap-threshold", type=float, required=True)
    args = parser.parse_args()
    require_identifier(args.case_id, "case")
    require_identifier(args.run_id, "reconstruction run")
    run = require_child(args.cases_root / args.case_id / "analysis/reconstruction" / args.run_id, args.cases_root)
    print(run_guided_recheck(args.cases_root, run, args.scene_revision, args.marker_revision, args.guidance, args.guidance_sha256, args.detector, args.registry, args.output, args.padding_seconds, args.overlap_threshold))


if __name__ == "__main__":
    main()
