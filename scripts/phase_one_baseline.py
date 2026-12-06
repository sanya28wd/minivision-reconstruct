"""Run the original local detector/tracker against complete permitted validation image sequences."""

import argparse
from pathlib import Path

from minivision_reconstruct.perception.phase_one_baseline import run_phase_one_baseline


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--detector-config", type=Path, default=None)
    parser.add_argument("--tracker-config", type=Path, default=None)
    args = parser.parse_args()
    print(
        run_phase_one_baseline(
            args.repository.resolve(),
            args.plan.resolve(),
            args.output.resolve(),
            args.detector_config.resolve() if args.detector_config else None,
            args.tracker_config.resolve() if args.tracker_config else None,
        )
    )


if __name__ == "__main__":
    main()
