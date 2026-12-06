"""Write the list of public research clips that the dev-only live analysis mode may send to Gemini.

Lists only `real_dev` clips of the public ACCIDENT selection (the sealed `real_test` split is never listed).
The analysis job sends a case's recording only when its SHA-256 fingerprint appears here, and it uploads
this listed local file, never the officer's stored copy. Any other recording stays blocked.

    python integration/public_research_manifest.py --out <manifest.json>
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--selection", type=Path, default=ROOT / "evaluation/real-footage/selection.csv")
    parser.add_argument("--videos", type=Path, default=ROOT / "data/accident/real/real_videos")
    args = parser.parse_args(argv)
    with args.selection.open(newline="", encoding="utf-8") as stream:
        ids = sorted(r["local_video_id"] for r in csv.DictReader(stream) if r["split"] == "real_dev")
    clips: dict[str, str] = {}
    missing = []
    for clip in ids:
        path = (args.videos / f"{clip}.mp4").resolve()
        if path.is_file():
            clips[sha256(path)] = str(path)
        else:
            missing.append(clip)
    record = {
        "format": "incidentdesk.public-research-clips/1",
        "source": "ACCIDENT dataset, real_dev split only",
        "selection": str(args.selection),
        "clips": clips,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    print(f"{len(clips)} public research clips listed in {args.out}")
    if missing:
        print(f"Not found: {', '.join(missing)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
