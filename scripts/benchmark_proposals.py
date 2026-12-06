"""Benchmark incident proposals against complete, independent development-clip labels.

Use --annotations with minivision.event-truth/1 JSON. Empty events explicitly label a
negative clip. Held-out sources are refused; this command never tunes thresholds.
"""

import argparse
from pathlib import Path

from minivision_reconstruct.incident.proposal_benchmark import benchmark_proposals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root",type=Path,required=True)
    parser.add_argument("--case-id",required=True)
    parser.add_argument("--incident-run",required=True)
    parser.add_argument("--annotations",type=Path,required=True)
    parser.add_argument("--registry",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    print(benchmark_proposals(args.cases_root,args.case_id,args.incident_run,args.annotations,args.registry,args.output))


if __name__ == "__main__":
    main()
