"""Run a pinned report-guided full-clip tracking candidate with explicit source lineage."""

import argparse
from pathlib import Path

from minivision_reconstruct.perception.guided_tracking import run_guided_tracking


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    arguments = parser.parse_args()
    print(run_guided_tracking(arguments.cases_root, arguments.plan, arguments.registry))


if __name__ == "__main__":
    main()
