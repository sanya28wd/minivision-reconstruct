"""The dev-only public-research live mode sends only listed public clips; every other recording stays blocked."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from incident_report.ai import AIConnectionError
from incident_report.case_job_process import public_research_clip

SHA = "a" * 64


def write(tmp_path: Path, record: object) -> Path:
    path = tmp_path / "clips.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_listed_clip_resolves_to_its_public_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = write(tmp_path, {"format": "incidentdesk.public-research-clips/1", "clips": {SHA: "/data/clip.mp4"}})
    monkeypatch.setenv("INCIDENTDESK_PUBLIC_RESEARCH_MANIFEST", str(manifest))
    assert public_research_clip(SHA) == Path("/data/clip.mp4")


def test_unlisted_recording_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = write(tmp_path, {"format": "incidentdesk.public-research-clips/1", "clips": {SHA: "/data/clip.mp4"}})
    monkeypatch.setenv("INCIDENTDESK_PUBLIC_RESEARCH_MANIFEST", str(manifest))
    with pytest.raises(AIConnectionError, match="Vertex"):
        public_research_clip("b" * 64)


@pytest.mark.parametrize("record", [{"clips": {SHA: "/x.mp4"}}, ["not", "a", "manifest"], {"format": "other/1"}])
def test_unknown_manifest_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: object) -> None:
    monkeypatch.setenv("INCIDENTDESK_PUBLIC_RESEARCH_MANIFEST", str(write(tmp_path, record)))
    with pytest.raises(AIConnectionError):
        public_research_clip(SHA)


def test_missing_manifest_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INCIDENTDESK_PUBLIC_RESEARCH_MANIFEST", raising=False)
    with pytest.raises(AIConnectionError, match="MANIFEST"):
        public_research_clip(SHA)
