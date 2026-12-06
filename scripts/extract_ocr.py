"""Extract source-linked English/Arabic road context locally.

PYTHONPATH=src .week6-venv/bin/python scripts/extract_ocr.py --cases-root cases
--case-id CASE --run-id ocr-001 --config configs/ocr.json --view-id fixed-camera-1

Requires the explicitly configured Tesseract binary and installed eng/ara traineddata.
Use case-specific normalized regions for timestamps and small signs; the full-frame
configuration is an initial context scan. Output readings retain exact source boxes,
frame numbers, source times, engine/model hashes, temporal alternatives and limitations.
"""

import argparse
from pathlib import Path

from minivision_reconstruct.ocr.pipeline import extract_case_ocr


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-root", required=True, type=Path)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--view-id", required=True)
    args = parser.parse_args()
    print(extract_case_ocr(args.cases_root, args.case_id, args.run_id, args.config, args.view_id))


if __name__ == "__main__":
    main()
