"""Freeze the current pipeline code and source-bound development artifacts without changing case selections."""

import argparse
import json
import shutil
from pathlib import Path

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.evidence.phase_zero import freeze_code, write_json


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output: Path = args.output.resolve()
    if output.exists():
        raise FileExistsError(output)
    freeze_code(args.repository.resolve(), output / "code")
    sources: list[Path] = []
    for folder in (
        "report-guided-001",
        "report-guided-002",
        "labelled-tracking-001",
        "yoloe26-pretrained-001",
        "temporal-accident-002",
    ):
        sources.extend(
            path
            for path in (args.artifacts / folder).glob("*")
            if path.is_file() and path.suffix in {".json", ".jsonl", ".py"}
        )
    for folder in ("report-guided-001", "report-guided-002"):
        corpus = json.loads((args.artifacts / folder / "corpus.json").read_text())
        for case in corpus["cases"]:
            for key in ("baseline_reconstruction", "candidate_reconstruction"):
                run: Path = Path(case[key])
                sources.extend(
                    path
                    for path in run.rglob("*")
                    if path.is_file()
                    and path.suffix in {".json", ".jsonl"}
                    and "/accuracy_preview/" not in str(path)
                )
    records: list[dict[str, str]] = []
    for index, source in enumerate(sorted(set(sources))):
        copied: Path = output / "artifacts" / f"{index:04d}-{source.name}"
        copied.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copied)
        digest: str = sha256_file(source)
        if sha256_file(copied) != digest:
            raise ValueError(f"Snapshot copy mismatch: {source}")
        records.append(
            {
                "source": str(source),
                "snapshot": str(copied.relative_to(output)),
                "sha256": digest,
            }
        )
    write_json(
        output / "artifact-manifest.json",
        {"format": "minivision.phase-zero-artifacts/1", "files": records},
    )
    write_json(
        output / "weights.json",
        {
            str(path.relative_to(args.repository)): sha256_file(path)
            for path in sorted((args.repository / "models").glob("*"))
            if path.suffix in {".pt", ".pth"}
        },
    )
    print(output)


if __name__ == "__main__":
    main()
