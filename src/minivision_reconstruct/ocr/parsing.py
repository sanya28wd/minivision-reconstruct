"""Grounded UAE sign normalization adapted from the earlier MiniVision OCR code.

Unlike the image captioner, this preserves Arabic text and timestamps, does not guess
route prefixes from bare numbers, and does not manufacture a semantic confidence score.
"""

import re

from minivision_reconstruct.ocr.models import OcrField


DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
PHRASES: tuple[tuple[str, str], ...] = (
    ("أبوظبي", "Abu Dhabi"),
    ("ابوظبي", "Abu Dhabi"),
    ("أبو ظبي", "Abu Dhabi"),
    ("دبي", "Dubai"),
    ("الشارقة", "Sharjah"),
    ("جبل علي", "Jebel Ali"),
    ("رأس الخور", "Ras Al Khor"),
    ("النهدة", "Al Nahda"),
    ("مخرج", "Exit"),
    ("شمال", "North"),
    ("جنوب", "South"),
    ("شرق", "East"),
    ("غرب", "West"),
)
DESTINATIONS = (
    "Abu Dhabi",
    "Dubai",
    "Sharjah",
    "Ras Al Khor",
    "Jebel Ali",
    "Al Ain",
    "Al Nahda",
    "Al Qusais",
    "Al Mamzar",
    "Al Khan",
    "Al Khail",
    "International City",
    "Silicon Oasis",
    "Sheikh Mohammed Bin Zayed Road",
    "Sheikh Zayed Road",
    "Nadd Hessa",
    "Nad Al Shiba",
    "Warsan",
    "Manama",
    "Mirdif",
    "Deira",
    "Zaabeel",
    "Hatta",
    "Airport",
)


def normalize_text(text: str) -> str:
    """Keep raw readings separately; normalize digits, Unicode controls, and known place names."""
    normalized = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text.translate(DIGITS))
    for source, destination in PHRASES:
        normalized = normalized.replace(source, destination)
    return " ".join(normalized.split())


def parse_fields(text: str, purpose: str) -> tuple[OcrField, ...]:
    """Extract only explicitly written context; a sign's speed limit never implies vehicle speed."""
    normalized = normalize_text(text)
    fields: list[OcrField] = []
    for match in re.finditer(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d):([0-5]\d)(?!\d)", normalized):
        hour, minute, second = (int(value) for value in match.groups())
        fields.append(
            OcrField(
                kind="timestamp",
                value=f"{hour:02}:{minute:02}:{second:02}",
                clock_seconds=float(hour * 3600 + minute * 60 + second),
            )
        )
    if purpose == "timestamp":
        return tuple(fields)
    for route in re.findall(r"\b([EDM])\s*[- ]?\s*(\d{1,3})\b", normalized, flags=re.IGNORECASE):
        fields.append(OcrField(kind="route", value=route[0].upper() + route[1], clock_seconds=None))
    for destination in DESTINATIONS:
        if re.search(r"(?<!\w)" + re.escape(destination) + r"(?!\w)", normalized, flags=re.IGNORECASE):
            fields.append(OcrField(kind="destination", value=destination, clock_seconds=None))
    for direction in ("North", "South", "East", "West"):
        if re.search(r"\b" + direction + r"\b", normalized, flags=re.IGNORECASE):
            fields.append(OcrField(kind="direction", value=direction, clock_seconds=None))
    for number in re.findall(r"\bExit\s+(\d{1,3}[A-Za-z]?)\b", normalized, flags=re.IGNORECASE):
        fields.append(OcrField(kind="exit", value=number.upper(), clock_seconds=None))
    for instruction in ("Keep right", "Keep left", "Right lane", "Left lane", "Merge", "Stop", "Give way"):
        if re.search(r"\b" + re.escape(instruction) + r"\b", normalized, flags=re.IGNORECASE):
            fields.append(OcrField(kind="lane_instruction", value=instruction, clock_seconds=None))
    limits = re.findall(
        r"(?:speed\s*limit\s*[:=]?\s*)(\d{2,3})\b|\b(\d{2,3})\s*(?:km\s*/?\s*h|kph)\b", normalized, flags=re.IGNORECASE
    )
    values = [first or second for first, second in limits]
    if purpose == "speed_limit" and re.fullmatch(r"\d{2,3}", normalized):
        values.append(normalized)
    fields.extend(
        OcrField(kind="speed_limit", value=value, clock_seconds=None) for value in values if 10 <= int(value) <= 160
    )
    return tuple({(field.kind, field.value): field for field in fields}.values())
