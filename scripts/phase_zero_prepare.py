"""Prepare source-audited local timing inputs; this command creates no cloud resources."""

import argparse
from pathlib import Path

from minivision_reconstruct.evidence.phase_zero import prepare_timing_inputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        prepare_timing_inputs(
            args.repository.resolve(), args.plan.resolve(), args.output.resolve()
        )
    )


if __name__ == "__main__":
    main()
