"""Compare source-bound tracking runs on annotated development footage; held-out registry entries are refused.

Example: python scripts/benchmark_tracking.py --cases-root cases --case-id CAMERA_CASE
--tracking-runs RUN_A RUN_B --annotations truth.json --registry data/registry.csv
--iou-threshold 0.5 --output evaluation/tracking-comparison.json
"""

import argparse
from pathlib import Path

from minivision_reconstruct.perception.benchmark import benchmark_tracking


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root",type=Path,required=True)
    parser.add_argument("--case-id",required=True)
    parser.add_argument("--tracking-runs",nargs="+",required=True)
    parser.add_argument("--annotations",type=Path,required=True)
    parser.add_argument("--registry",type=Path,required=True)
    parser.add_argument("--iou-threshold",type=float,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    print(benchmark_tracking(args.cases_root,args.case_id,tuple(args.tracking_runs),args.annotations,args.registry,args.iou_threshold,args.output))


if __name__ == "__main__":
    main()
