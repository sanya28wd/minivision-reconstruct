"""Run reproducible development-only impact-window baselines without opening sealed test videos.

PYTHONPATH=src .week6-venv/bin/python scripts/evaluate_real_development.py
--selection evaluation/real-footage/selection.csv --data-root data/accident/real
--registry data/registry.csv --baseline-detector configs/yolov8n_tracking.json
--candidate-detector configs/yolov8n_tracking_1280.json --tracker configs/bytetrack_week3_frozen.json
--fragments configs/fragment_linking.json --incident configs/incident_image.json
--labels evaluation/real-footage/impact-labels/real_dev --output evaluation/real-footage/dev-comparison-001
--before-seconds 3 --after-seconds 3

Missing human labels produce null continuity measurements, never fabricated accuracy.
Every frame inside each window is processed. Raw source-frame tracks, candidate events,
model/config hashes, inference timing and explicit measurement limitations are saved.
"""

import argparse
from pathlib import Path

from minivision_reconstruct.perception.real_evaluation import DevelopmentPlan, run_development_comparison


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "selection",
        "data-root",
        "registry",
        "baseline-detector",
        "candidate-detector",
        "tracker",
        "fragments",
        "incident",
        "labels",
        "output",
    ):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--before-seconds", required=True, type=float)
    parser.add_argument("--after-seconds", required=True, type=float)
    args = parser.parse_args()
    print(run_development_comparison(DevelopmentPlan.model_validate(vars(args))))


if __name__ == "__main__":
    main()
