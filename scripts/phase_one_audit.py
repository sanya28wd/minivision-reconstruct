"""Build Phase 1 source, split, reference and acquisition manifests without training or cloud use."""

import argparse
from pathlib import Path

from minivision_reconstruct.evidence.phase_one import run_phase_one_audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        run_phase_one_audit(
            args.repository.resolve(), args.plan.resolve(), args.output.resolve()
        )
    )


if __name__ == "__main__":
    main()
