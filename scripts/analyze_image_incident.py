"""Analyze non-metric scenes with explicit image-size thresholds, never metre thresholds on relative coordinates.

PYTHONPATH=src .week6-venv/bin/python scripts/analyze_image_incident.py --cases-root cases
--case-id CASE --movement-run RUN --config configs/incident_image.json --run-id image-incident-003

The saved output uses the existing review/export contracts. Reviewed locations use
the relative road-plane projection, while raw normalized image proposals are retained
separately. Contributor assignment, PET, collision subtype,
and single-vehicle impacts remain unassessed in this conservative mode.
"""

import argparse
from pathlib import Path

from minivision_reconstruct.incident.image_pipeline import analyze_image_incident


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root", required=True, type=Path)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--movement-run", required=True)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    print(analyze_image_incident(args.cases_root, args.case_id, args.movement_run, args.config, args.run_id))


if __name__ == "__main__":
    main()
