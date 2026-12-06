"""Deterministic, offline case packages pin approved snapshots and verify original evidence bytes."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import sys
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from incident_report.cases import canonical_snapshot
from incident_report.evidence_import.models import ImportDecision
from incident_report.package_format import MAX_MANIFEST_BYTES, MAX_PACKAGE_BYTES, MAX_PACKAGE_MEMBERS
from incident_report.storage import EvidenceStore
from incident_report.web.package_safety import member_path, validate_payload


class FileDigest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    bytes: int = Field(ge=0, strict=True)


class CasePackageManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    format: Literal["incidentdesk.case-package/1"]
    case_id: UUID
    approved_at: datetime
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    files: dict[str, FileDigest]


def case_archive(
    snapshot: dict[str, Any], html: bytes, evidence: EvidenceStore, decision: ImportDecision, snapshot_sha256: str
) -> bytes:
    if hashlib.sha256(canonical_snapshot(snapshot)).hexdigest() != snapshot_sha256:
        raise ValueError("The approved snapshot hash changed. Export refused.")
    if base64.b64decode(snapshot["report_html_base64"], validate=True) != html:
        raise ValueError("Report HTML differs from the approved report bytes. Export refused.")
    if snapshot["reconstruction"]["import_id"] != decision.import_id or decision.provenance_state != "verified":
        raise ValueError("The package import does not match the approved evidence revision.")
    if decision.envelope is None:
        raise ValueError("The approved import envelope is missing. Export refused.")
    source = snapshot["source"]
    if not any(binding.original_video_sha256 == source["sha256"] for binding in decision.envelope.sources):
        raise ValueError("The original video does not match the approved reconstruction source.")
    with evidence.get(source["sha256"]) as stream:
        original = stream.read()
    if hashlib.sha256(original).hexdigest() != source["sha256"]:
        raise ValueError("Original video hash mismatch. Export refused.")
    extension = PurePosixPath(source["filename"]).suffix.lower()
    if extension not in {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}:
        raise ValueError("Original video has an unsupported export extension.")
    files = {
        "report.html": html,
        "review.json": canonical_snapshot(snapshot),
        "evidence/original" + extension: original,
    }
    for name, content in decision.raw_artifacts.items():
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
            raise ValueError("Unsafe evidence artifact name. Export refused.")
        expected = decision.envelope.artifacts.get(name)
        if expected is not None and hashlib.sha256(content).hexdigest() != expected:
            raise ValueError(f"Evidence artifact hash mismatch: {name}. Export refused.")
        files["reconstruction/" + name] = content
    manifest = {
        "format": "incidentdesk.case-package/1",
        "case_id": snapshot["case_id"],
        "approved_at": snapshot["approved_at"],
        "snapshot_sha256": snapshot_sha256,
        "files": {
            name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
            for name, content in sorted(files.items())
        },
    }
    files["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    for name, content in files.items():
        member_path(name)
        if not name.startswith("evidence/"):
            validate_payload(name, content)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in sorted(files.items()):
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content)
    return output.getvalue()


def verify(source: Path) -> CasePackageManifest:
    """Read without extraction and verify every member; hashes establish integrity, not external authenticity."""
    if source.stat().st_size > MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds the configured size limit.")
    with zipfile.ZipFile(source) as archive:
        members = archive.infolist()
        names = [item.filename for item in members]
        if archive.comment or len(names) != len(set(names)) or len(names) > MAX_PACKAGE_MEMBERS:
            raise ValueError("The package has duplicate members, a comment, or too many members.")
        if sum(item.file_size for item in members) > MAX_PACKAGE_BYTES:
            raise ValueError("Package contents exceed the configured size limit.")
        for item in members:
            member_path(item.filename)
            if item.is_dir() or item.compress_type != zipfile.ZIP_STORED or item.flag_bits & 1:
                raise ValueError("Only unencrypted, uncompressed payload files are supported.")
        manifest_info = archive.getinfo("manifest.json")
        if manifest_info.file_size > MAX_MANIFEST_BYTES:
            raise ValueError("Package manifest exceeds the metadata limit.")
        manifest = CasePackageManifest.model_validate_json(archive.read(manifest_info))
        if manifest.approved_at.tzinfo is None:
            raise ValueError("Approval timestamp must include a timezone.")
        if set(names) != {"manifest.json", *manifest.files} or not {"report.html", "review.json"} <= set(names):
            raise ValueError("The package payload differs from its manifest.")
        for name, expected in manifest.files.items():
            if archive.getinfo(name).file_size != expected.bytes:
                raise ValueError(f"Payload size mismatch: {name}")
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            if digest.hexdigest() != expected.sha256:
                raise ValueError(f"Payload hash mismatch: {name}")
        if manifest.files["review.json"].sha256 != manifest.snapshot_sha256:
            raise ValueError("The approved review snapshot does not match the manifest.")
    return manifest


def main() -> int:
    """Verify an exported case with `python -m incident_report.case_package verify <zip>`."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("command", choices=("verify",))
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        manifest = verify(args.source)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        print(f"Case package verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"Verified {len(manifest.files)} payloads for case {manifest.case_id}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
