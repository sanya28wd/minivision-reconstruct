"""Read only selected case metadata through the app environment; exchange a JSON snapshot with reconstruction."""

import argparse
import json
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--case-id", action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    ids: list[UUID] = [UUID(value) for value in args.case_id]
    if args.output.exists():
        raise FileExistsError(args.output)
    with psycopg.connect(args.database_url, row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        rows = connection.execute(
            "SELECT case_id,revision,stage,operation_id,result FROM workspace_cases WHERE case_id=ANY(%s) ORDER BY case_id",
            (ids,),
        ).fetchall()
    if len(rows) != len(ids):
        raise ValueError(
            "Some requested public development cases are absent from the local store."
        )
    snapshots: list[dict[str, object]] = []
    for row in rows:
        if row["operation_id"] is not None:
            raise ValueError(f"Cannot freeze a busy case: {row['case_id']}")
        result = row["result"]
        snapshots.append(
            {
                "case_id": str(row["case_id"]),
                "revision": row["revision"],
                "stage": row["stage"],
                "selection": {
                    key: result.get(key)
                    for key in (
                        "tracking_run",
                        "review_revision",
                        "reconstruction_run",
                        "scene_revision",
                        "marker_revision",
                        "calibration_revision",
                        "movement_run",
                        "incident_run",
                        "bundle",
                        "coordinate_unit",
                        "track_count",
                        "frame_count",
                    )
                },
                "observation_kinds": sorted(
                    {
                        str(item.get("kind", item.get("type", "unknown")))
                        for item in result.get("observations", [])
                    }
                ),
            }
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            {
                "format": "incidentdesk.phase-zero-selection/1",
                "read_only": True,
                "cases": snapshots,
            },
            stream,
            indent=2,
        )
        stream.write("\n")
    print(args.output)


if __name__ == "__main__":
    main()
