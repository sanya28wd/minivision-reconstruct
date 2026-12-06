"""Explicit Tesseract subprocess connector with hashed local English/Arabic models."""

import csv
import io
from pathlib import Path
import re
import subprocess
from statistics import mean

import cv2
from numpy import uint8
from numpy.typing import NDArray

from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.ocr.models import OcrConfig, OcrError, PixelBox


class TesseractConnector:
    """Use the configured binary and installed language models; no engine or language fallback."""

    def __init__(self, config: OcrConfig) -> None:
        self.config: OcrConfig = config
        version = self._run([config.executable, "--version"], b"")
        self.version: str = version.decode("utf-8").splitlines()[0]
        languages = self._run([config.executable, "--list-langs"], b"").decode("utf-8")
        match = re.search(r'"([^"\n]+)"', languages)
        if match is None:
            raise OcrError(f"Cannot locate installed Tesseract models: {languages}")
        directory = Path(match.group(1))
        self.model_hashes: dict[str, str] = {}
        for language in config.languages:
            path = directory / f"{language}.traineddata"
            if not path.is_file():
                raise OcrError(
                    f"Configured OCR language '{language}' is missing: {path}. Install that model explicitly."
                )
            self.model_hashes[language] = sha256_file(path)

    def _run(self, command: list[str], content: bytes) -> bytes:
        try:
            result = subprocess.run(
                command, input=content, capture_output=True, timeout=self.config.timeout_seconds, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OcrError(f"Cannot execute OCR command {command!r}: {error}") from error
        if result.returncode != 0:
            raise OcrError(
                f"OCR command {command!r} failed: exit={result.returncode}, stderr={result.stderr.decode('utf-8', errors='replace')}, stdout={result.stdout[:1000]!r}"
            )
        return result.stdout

    def recognize(self, image: NDArray[uint8], mode: int) -> tuple[tuple[str, float, PixelBox], ...]:
        """Read complete TSV lines, retaining every nonempty recognized line and its source-crop box."""
        success, encoded = cv2.imencode(".png", image)
        if not success:
            raise OcrError("Could not encode the selected OCR image region.")
        command = [
            self.config.executable,
            "stdin",
            "stdout",
            "-l",
            "+".join(self.config.languages),
            "--psm",
            str(mode),
            "tsv",
        ]
        rows = csv.DictReader(io.StringIO(self._run(command, encoded.tobytes()).decode("utf-8")), delimiter="\t")
        lines: dict[tuple[str, str, str], list[tuple[str, float, PixelBox]]] = {}
        for row in rows:
            text = row["text"].strip()
            if not text or int(row["level"]) != 5:
                continue
            left, top, width, height = (int(row[key]) for key in ("left", "top", "width", "height"))
            confidence = float(row["conf"]) / 100
            if not 0 <= confidence <= 1:
                raise OcrError(f"OCR returned invalid word confidence: {row!r}")
            key = (row["block_num"], row["par_num"], row["line_num"])
            lines.setdefault(key, []).append((text, confidence, (left, top, left + width, top + height)))
        return tuple(
            (
                " ".join(word[0] for word in words),
                mean(word[1] for word in words),
                (
                    min(word[2][0] for word in words),
                    min(word[2][1] for word in words),
                    max(word[2][2] for word in words),
                    max(word[2][3] for word in words),
                ),
            )
            for words in lines.values()
        )
