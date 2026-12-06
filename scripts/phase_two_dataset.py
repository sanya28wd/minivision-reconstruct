"""P02-02 dataset: YOLO-format vehicle boxes from audited, train-eligible UA-DETRAC sequences.

- Only sequences whose role in the P01-01 camera-group audit is ``train_eligible_pending_terms`` are read.
- Reserved and validation sequences are refused before any image or annotation is opened.
- Official ignored regions are filled with grey (114) so unlabelled vehicles there are not learned as background.
- Frames without an official annotation entry are skipped (unlabelled is not empty).
- Classes: car (car, van), bus, truck (UA "others"). People, bicycles and motorcycles are out of scope.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import cv2
import numpy as np

RESERVED = {"MVI_39851", "MVI_40181", "MVI_40213", "MVI_41073", "MVI_63552", "MVI_63561"}
VALIDATION = {"MVI_39781", "MVI_40732"}
CLASS_OF = {"car": 0, "van": 0, "bus": 1, "others": 2}
NAMES = ["car", "bus", "truck"]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def annotations(xml_path: Path, name: str) -> tuple[dict[int, list[tuple[int, float, float, float, float]]], list[tuple[float, float, float, float]]]:
    root = ET.parse(xml_path).getroot()
    if root.attrib["name"] != name:
        raise ValueError(f"{xml_path}: sequence name mismatch")
    ignored = [tuple(float(b.attrib[k]) for k in ("left", "top", "width", "height")) for b in root.findall("./ignored_region/box")]
    frames: dict[int, list[tuple[int, float, float, float, float]]] = {}
    for frame in root.findall("./frame"):
        rows = []
        for target in frame.findall("./target_list/target"):
            box, attribute = target.find("box"), target.find("attribute")
            if box is None or attribute is None:
                raise ValueError(f"{name}: target without box/attribute")
            kind = attribute.attrib["vehicle_type"]
            if kind not in CLASS_OF:
                raise ValueError(f"{name}: unknown vehicle_type {kind}")
            rows.append((CLASS_OF[kind], *(float(box.attrib[k]) for k in ("left", "top", "width", "height"))))
        frames[int(frame.attrib["num"])] = rows
    return frames, ignored  # type: ignore[return-value]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--groups", type=Path, required=True, help="P01-01 ua-camera-groups.json")
    parser.add_argument("--train", nargs="+", required=True)
    parser.add_argument("--select", nargs="+", required=True, help="model-selection sequences")
    parser.add_argument("--stride", type=int, default=2)
    parser.add_argument("--max-train", type=int, default=10000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    roles = {row["sequence"]: row["role"] for row in json.loads(args.groups.read_text())["sequences"]}
    chosen = [*args.train, *args.select]
    if set(args.train) & set(args.select):
        raise ValueError("train and model-selection sequences overlap")
    for name in chosen:  # refuse before reading anything
        if name in RESERVED or name in VALIDATION or roles.get(name) != "train_eligible_pending_terms":
            raise PermissionError(f"{name} is not train-eligible (role {roles.get(name)})")
    if args.output.exists():
        raise FileExistsError(args.output)

    repo = args.repository
    images_root = repo / "data/ua_detrac/official/images/DETRAC-Images"
    xml_root = repo / "data/ua_detrac/official/annotations_xml"
    manifest: dict[str, object] = {"format": "minivision.p02-dataset/1", "names": NAMES,
                                   "class_mapping": {"car": "car", "van": "car", "bus": "bus", "others": "truck"},
                                   "ignored_region_policy": "filled with grey 114", "stride": args.stride,
                                   "groups_sha256": sha256(args.groups), "splits": {}}
    for split, names in (("train", args.train), ("val", args.select)):
        (args.output / "images" / split).mkdir(parents=True)
        (args.output / "labels" / split).mkdir(parents=True)
        candidates: list[tuple[str, int, Path, list]] = []
        ignored_by: dict[str, list] = {}
        sources: dict[str, str] = {}
        for name in names:
            xml_path = xml_root / f"{name}.xml"
            sources[str(xml_path)] = sha256(xml_path)
            frames, ignored = annotations(xml_path, name)
            ignored_by[name] = ignored
            for number in sorted(frames)[:: args.stride]:
                image = images_root / name / f"img{number:05d}.jpg"
                if not image.exists():
                    raise FileNotFoundError(image)
                candidates.append((name, number, image, frames[number]))
        if split == "train" and len(candidates) > args.max_train:
            keep = np.linspace(0, len(candidates) - 1, args.max_train).round().astype(int)
            candidates = [candidates[i] for i in sorted(set(keep.tolist()))]
        boxes = 0
        for name, number, image_path, rows in candidates:
            sources[str(image_path)] = sha256(image_path)
            image = cv2.imread(str(image_path))
            height, width = image.shape[:2]
            for x, y, w, h in ignored_by[name]:
                image[max(0, int(y)): int(y + h + 1), max(0, int(x)): int(x + w + 1)] = 114
            stem = f"{name}_{number:05d}"
            cv2.imwrite(str(args.output / "images" / split / f"{stem}.jpg"), image, [cv2.IMWRITE_JPEG_QUALITY, 95])
            lines = []
            for cls, x, y, w, h in rows:
                x1, y1, x2, y2 = max(0.0, x), max(0.0, y), min(float(width), x + w), min(float(height), y + h)
                if x2 - x1 < 2 or y2 - y1 < 2:
                    continue
                lines.append(f"{cls} {(x1 + x2) / 2 / width:.6f} {(y1 + y2) / 2 / height:.6f} {(x2 - x1) / width:.6f} {(y2 - y1) / height:.6f}")
            boxes += len(lines)
            (args.output / "labels" / split / f"{stem}.txt").write_text("\n".join(lines) + ("\n" if lines else ""))
        manifest["splits"][split] = {"sequences": names, "images": len(candidates), "boxes": boxes,  # type: ignore[index]
                                     "source_sha256": sources}
    (args.output / "data.yaml").write_text(
        "path: .\ntrain: images/train\nval: images/val\nnames:\n" + "".join(f"  {i}: {n}\n" for i, n in enumerate(NAMES)))
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(json.dumps({k: {"images": v["images"], "boxes": v["boxes"]} for k, v in manifest["splits"].items()}))  # type: ignore[union-attr]


if __name__ == "__main__":
    main()
