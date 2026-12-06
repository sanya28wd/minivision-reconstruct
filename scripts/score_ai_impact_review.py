"""Score cached development tracks against the frozen AI-labelled provisional ground truth.

Labels keep their original AI attribution and draft status. This command produces a
separate provisional JSON result and human-readable Markdown report; human-verified
scoring remains in score_impact_review.py.
"""

import argparse
from pathlib import Path

from minivision_reconstruct.incident.provisional_evaluation import (
    ProvisionalPlan,
    score_ai_reference,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("comparison", "registry", "selection", "labels", "review", "receipt", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(score_ai_reference(ProvisionalPlan.model_validate(vars(args))))


if __name__ == "__main__":
    main()
