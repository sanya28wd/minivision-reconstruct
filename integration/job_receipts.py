"""Filesystem operation journal shared across worker attempts, with content-bound input and stage receipts."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def write_atomic(path: Path, value: object) -> None:
    with NamedTemporaryFile(mode="wb", prefix=".checkpoint-", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class OperationJournal:
    """Connector retaining validated stage outputs; caller holds the operation lock during all producer work."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        if any(parent.is_symlink() for parent in (path, *path.parents)):
            raise ValueError("Operation receipt directories cannot contain symbolic links.")

    @contextmanager
    def lock(self, intent: dict[str, Any]) -> Iterator[None]:
        with (self.path / ".lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            request = self.path / "intent.json"
            if request.exists():
                if request.read_bytes() != canonical(intent):
                    raise ValueError("Saved operation inputs or producer code changed. Inspect this operation before starting a new job.")
            else:
                write_atomic(request, intent)
            yield

    def read(self, stage: str) -> dict[str, Any] | None:
        path = self.path / f"{stage}.json"
        if not path.exists():
            return None
        sealed = json.loads(path.read_bytes())
        value = sealed["value"]
        if hashlib.sha256(canonical(value)).hexdigest() != sealed["fingerprint"]:
            raise ValueError(f"Operation checkpoint integrity failed: {stage}.")
        if not isinstance(value, dict):
            raise ValueError(f"Invalid saved operation stage: {stage}.")
        return value

    def save(self, stage: str, value: dict[str, Any]) -> dict[str, Any]:
        write_atomic(self.path / f"{stage}.json", {"value":value,"fingerprint":hashlib.sha256(canonical(value)).hexdigest()})
        return value


def implementation_fingerprint(repository: Path) -> str:
    """Bind resumptions to the actual local source, including uncommitted producer changes."""
    paths = [*sorted((repository / "src/minivision_reconstruct").rglob("*.py")), *sorted((repository / "integration").rglob("*.py"))]
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.relative_to(repository).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()
