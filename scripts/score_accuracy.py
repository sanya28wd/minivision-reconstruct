"""Score both full-clip reconstruction variants against explicit human reviews and verified participant labels."""

import argparse
from pathlib import Path

from minivision_reconstruct.incident.accuracy_benchmark import score_accuracy_corpus


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("corpus", "registry", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    print(score_accuracy_corpus(args.corpus, args.registry, args.output))


if __name__ == "__main__":
    main()
