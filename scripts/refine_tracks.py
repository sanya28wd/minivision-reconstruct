"""Create an auditable fragment-linked run without changing automatic or reviewed originals.

PYTHONPATH=src .week6-venv/bin/python scripts/refine_tracks.py --cases-root cases
--case-id CASE --source-run RUN --run-id fragments-001 --config configs/fragment_linking.json

Endpoint appearance uses this video's local crops only. Links remain system proposals,
and missing frames longer than the configured interpolation limit remain unavailable.
"""

import argparse
from pathlib import Path

from minivision_reconstruct.perception.fragments import refine_tracking_case


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root", required=True, type=Path)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--source-run", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    print(refine_tracking_case(args.cases_root, args.case_id, args.source_run, args.run_id, args.config))


if __name__ == "__main__":
    main()
