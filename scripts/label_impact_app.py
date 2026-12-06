"""Seed A/B once, propagate local pseudo-labels and inspect flagged development frames.

PYTHONPATH=src .week6-venv/bin/python -m streamlit run scripts/label_impact_app.py --
--selection evaluation/real-footage/selection.csv --split real_dev --per-type 4
--work data/accident/real/impact-label-work/dev --data-root data/accident/real
--labels evaluation/real-footage/impact-labels/real_dev --annotator Sanya
--policy configs/impact_assistance.json --registry data/registry.csv

Unchecked continuations stay pseudo-labels even if no flag fires. For a small
human-reviewed evaluation subset, show all frames and check each one in the
chosen clips. Existing verified annotations are preserved.
"""

import argparse
from datetime import UTC, datetime
import hashlib
import math
from pathlib import Path
import subprocess
import sys
from typing import cast

import cv2
from numpy import uint8
from numpy.typing import NDArray
from pydantic import ValidationError
import streamlit as st

from label_impact_tracks import ROAD_USER_CLASSES, chosen_clips, draw_panel, read_frame
from minivision_reconstruct.evidence.integrity import sha256_file
from minivision_reconstruct.incident.impact_assistance import (
    AssistedCell,
    AssistedReview,
    AssistancePolicy,
    CellCorrection,
    HumanCheck,
    ParticipantSeed,
    ProposalDocument,
    Role,
    propagate_participants,
    reviewed_label,
    save_assisted_review,
)
from minivision_reconstruct.incident.impact_labels import Box, ImpactLabel, label_path
from minivision_reconstruct.incident.models import IncidentError
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.models import require_child


NOT_VISIBLE = "not visible"
MANUAL = "type a box"
FLAG_LABELS: dict[str, str] = {
    "tracking_lost": "Vehicle could not be followed",
    "weak_flow": "Visual tracking is uncertain",
    "detector_missing": "No matching detector box",
    "low_detection_confidence": "Weak detection",
    "appearance_changed": "Appearance changed",
    "ambiguous_match": "Another vehicle looks equally plausible",
    "box_size_changed": "Box size changed sharply",
    "image_edge": "Vehicle reaches the image edge",
    "identity_unconfirmed": "Identity needs confirmation after an uncertain segment",
}


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("selection", "work", "data-root", "labels", "policy", "registry"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--split", choices=("real_dev",), required=True)
    parser.add_argument("--per-type", type=int, required=True)
    parser.add_argument("--annotator", required=True)
    return parser.parse_args(sys.argv[1:])


@st.cache_data(show_spinner=False)
def _frame(video: str, frame: int, source_hash: str) -> NDArray[uint8]:
    """Cache requested review keyframes bound to their source digest."""
    return cast(NDArray[uint8], cv2.cvtColor(read_frame(Path(video), frame), cv2.COLOR_BGR2RGB))


def _preview(video: Path, start: float, destination: Path) -> Path:
    if not destination.exists():
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-n",
                "-ss",
                f"{max(start, 0):.2f}",
                "-t",
                "6",
                "-i",
                str(video),
                "-an",
                "-vf",
                "scale=-2:540,format=yuv420p",
                "-c:v",
                "libx264",
                "-crf",
                "26",
                str(destination),
            ],
            check=True,
        )
    return destination


def _box_input(text: str, dimensions: tuple[int, int]) -> Box:
    values = tuple(float(value.strip()) for value in text.split(","))
    if len(values) != 4 or not all(math.isfinite(value) for value in values):
        raise ValueError("Enter four finite source-pixel coordinates: x1, y1, x2, y2.")
    x1, y1, x2, y2 = values
    if not 0 <= x1 < x2 <= dimensions[0] or not 0 <= y1 < y2 <= dimensions[1]:
        raise ValueError("The box must have positive area and fit inside the source image.")
    return x1, y1, x2, y2


def _proposal_index(box: Box | None, rows: tuple[tuple[float, float, float, float, int, float], ...]) -> int | None:
    return next(
        (
            index
            for index, row in enumerate(rows)
            if box is not None and all(abs(a - b) < 0.001 for a, b in zip(box, row[:4], strict=True))
        ),
        None,
    )


def _select_box(
    role: Role,
    rows: tuple[tuple[float, float, float, float, int, float], ...],
    initial: Box | None,
    key: str,
    dimensions: tuple[int, int],
) -> tuple[Box | None, int | None, bool]:
    options = [
        NOT_VISIBLE,
        *[f"#{index} {ROAD_USER_CLASSES[row[4]]} {row[5]:.2f}" for index, row in enumerate(rows)],
        MANUAL,
    ]
    matched = _proposal_index(initial, rows)
    index = 0 if initial is None else matched + 1 if matched is not None else len(options) - 1
    if key not in st.session_state:
        st.session_state[key] = options[index]
    answer = st.selectbox(f"Road user {role}", options, index=None, key=key)
    if answer is None:
        st.warning("Select a box, enter one manually, or mark the road user not visible.")
        return None, None, False
    if answer == NOT_VISIBLE:
        return None, None, True
    if answer == MANUAL:
        if key + "-box" not in st.session_state:
            st.session_state[key + "-box"] = ", ".join(f"{value:.2f}" for value in initial) if initial else ""
        text = st.text_input(
            f"{role}: source box x1, y1, x2, y2",
            key=key + "-box",
        )
        try:
            return _box_input(text, dimensions), None, True
        except ValueError as error:
            st.warning(str(error))
            return None, None, False
    selected = int(answer.split()[0][1:])
    row = rows[selected]
    return (row[0], row[1], row[2], row[3]), row[4], True


def _seed_controls(
    original: ImpactLabel, proposals: ProposalDocument, anchor: int, dimensions: tuple[int, int], clip_id: str
) -> tuple[ParticipantSeed, ...] | None:
    seeds: list[ParticipantSeed] = []
    valid = True
    columns = st.columns(len(original.road_users))
    for column, user in zip(columns, original.road_users, strict=True):
        role = cast(Role, user.role)
        with column:
            box, category, correct = _select_box(
                role,
                proposals.proposals[anchor],
                user.boxes[anchor],
                f"seed-{clip_id}-{anchor}-{role}",
                dimensions,
            )
            if box is not None and category is None:
                category = st.selectbox(
                    f"Road user {role} type",
                    tuple(ROAD_USER_CLASSES),
                    format_func=ROAD_USER_CLASSES.__getitem__,
                    index=None,
                    key=f"seed-class-{clip_id}-{anchor}-{role}",
                )
            if not correct or box is None or category is None:
                valid = False
            else:
                seeds.append(ParticipantSeed(role=role, bbox=box, class_id=category))
    return tuple(seeds) if valid and len({seed.bbox for seed in seeds}) == len(seeds) else None


def _render_frame(
    frame: int,
    cells: tuple[AssistedCell, ...],
    review: AssistedReview,
    video: Path,
    proposals: ProposalDocument,
    impact_box: Box,
    width: int,
    crop: tuple[int, int, int, int] | None,
    reviewer: str,
    view_key: str,
    dimensions: tuple[int, int],
) -> tuple[tuple[HumanCheck, ...], tuple[CellCorrection, ...], bool]:
    checks = {(item.role, item.source_frame): item for item in review.checks}
    corrections = {(item.role, item.source_frame): item for item in review.corrections}
    shown: dict[str, list[float]] = {}
    picked: dict[Role, Box | None] = {}
    confirmation = f"checked-{view_key}-{frame}"
    valid = True
    image_column, controls = st.columns((4, 1))
    with controls:
        st.markdown(f"**Source frame {frame}**")
        for cell in cells:
            key = (cell.role, frame)
            initial = checks[key].bbox if key in checks else corrections[key].bbox if key in corrections else cell.bbox
            box, _, correct = _select_box(
                cell.role,
                proposals.proposals[frame],
                initial,
                f"choice-{view_key}-{frame}-{cell.role}",
                dimensions,
            )
            picked[cell.role] = box
            valid = valid and correct
            if box is not None:
                shown[cell.role] = list(box)
            if box != cell.bbox:
                corrections[key] = CellCorrection(role=cell.role, source_frame=frame, bbox=box)
            else:
                corrections.pop(key, None)
        changed = any(
            (cell.role, frame) in checks and checks[(cell.role, frame)].bbox != picked[cell.role] for cell in cells
        )
        if changed:
            st.session_state[confirmation] = False
        if confirmation not in st.session_state:
            st.session_state[confirmation] = all((cell.role, frame) in checks for cell in cells)
        confirmed = st.checkbox(
            "I checked A/B in this frame",
            key=confirmation,
            disabled=not valid or not reviewer,
        )
        for cell in cells:
            key = (cell.role, frame)
            old = checks.get(key)
            if confirmed and valid and reviewer:
                checks[key] = (
                    old
                    if old is not None and old.bbox == picked[cell.role]
                    else HumanCheck(
                        role=cell.role,
                        source_frame=frame,
                        bbox=picked[cell.role],
                        reviewer=reviewer,
                        checked_at=datetime.now(UTC).isoformat(),
                    )
                )
            else:
                checks.pop(key, None)
    with image_column:
        flags = sorted({FLAG_LABELS[reason] for cell in cells for reason in cell.reasons})
        if flags:
            st.caption(" · ".join(flags))
        image = cv2.cvtColor(_frame(str(video), frame, review.propagation.source_video_sha256), cv2.COLOR_RGB2BGR)
        panel = draw_panel(
            image,
            [list(row) for row in proposals.proposals[frame]],
            impact_box,
            f"Source frame {frame}",
            crop,
            width,
            shown,
        )
        st.image(cv2.cvtColor(panel, cv2.COLOR_BGR2RGB))
    return tuple(checks.values()), tuple(corrections.values()), valid


def _pending_frames(review: AssistedReview) -> tuple[int, ...]:
    checked_keys = {(item.role, item.source_frame) for item in review.checks}
    return tuple(
        frame
        for frame in review.propagation.keyframes
        if any(
            cell.reasons and (cell.role, frame) not in checked_keys
            for cell in review.propagation.cells
            if cell.source_frame == frame
        )
    )


def main() -> None:
    args = _arguments()
    st.set_page_config(page_title="Assisted impact labels", layout="wide")
    st.title("Identify A/B once, review flagged frames")
    st.caption(
        "Choose the colliding vehicles in a clear frame. Their boxes are propagated automatically. Review flagged frames and save a development draft; fully checked clips can become evaluation labels."
    )
    clips = chosen_clips(args.selection, args.split, args.per_type)
    args.labels.mkdir(parents=True, exist_ok=True)
    done = {
        clip["local_video_id"]
        for clip in clips
        if label_path(args.labels, clip["local_video_id"]).exists()
        and ImpactLabel.model_validate_json(label_path(args.labels, clip["local_video_id"]).read_bytes()).status
        == "verified"
    }
    with st.sidebar:
        reviewer = st.text_input("Your name (annotator)", value=args.annotator).strip()
        st.write(f"{len(done)} of {len(clips)} clips fully verified")
        clip_id = st.selectbox(
            "Clip",
            [clip["local_video_id"] for clip in clips],
            format_func=lambda name: ("✓ " if name in done else "· ") + name,
        )
        zoom = st.toggle("Zoom around the impact", value=False)
        width = st.slider("Image width", 600, 1400, 1000, 100)
    clip = next(item for item in clips if item["local_video_id"] == clip_id)
    video = require_child(args.data_root.resolve() / clip["rgb_path"], args.data_root.resolve())
    source_hash = sha256_file(video)
    validate_development_source(args.registry, source_hash, "development")
    destination = require_child(label_path(args.labels, clip_id), args.labels)
    if not destination.exists():
        st.error("Prepare source-bound drafts first with scripts/prepare_impact_review.py.")
        return
    original = ImpactLabel.model_validate_json(destination.read_bytes())
    if original.source_video_sha256 != source_hash:
        raise IncidentError("The saved labels do not match this original source video.")
    proposal_path = args.work / clip_id / "proposals.json"
    proposals = ProposalDocument.model_validate_json(proposal_path.read_bytes())
    policy = AssistancePolicy.model_validate_json(args.policy.read_bytes())
    if proposals.keyframes != original.keyframes:
        raise IncidentError("Proposal keyframes differ from the predefined label keyframes.")
    first = _frame(str(video), proposals.keyframes[0], source_hash)
    height_px, width_px = first.shape[:2]
    dimensions = (width_px, height_px)
    fps = original.frame_rate
    impact = original.impact_frame
    impact_box = (
        float(clip["x1"]) * width_px,
        float(clip["y1"]) * height_px,
        float(clip["x2"]) * width_px,
        float(clip["y2"]) * height_px,
    )
    center_x, center_y = (impact_box[0] + impact_box[2]) / 2, (impact_box[1] + impact_box[3]) / 2
    crop = (
        (
            max(0, round(center_x - width_px / 4)),
            max(0, round(center_y - height_px / 4)),
            min(width_px, round(center_x + width_px / 4)),
            min(height_px, round(center_y + height_px / 4)),
        )
        if zoom
        else None
    )
    st.subheader(f"{clip_id} · {clip['type']} · impact frame {impact}")
    with st.expander("Watch the incident preview", expanded=True):
        st.video(str(_preview(video, impact / fps - 3, args.work / clip_id / "preview.mp4")))
        st.caption(f"Preview starts at source time {max(impact / fps - 3, 0):.2f} s.")
    if original.status == "verified":
        st.success("This clip is fully human verified. Its saved ground truth is preserved.")
        return
    st.subheader("1. Identify the vehicles once")
    anchor = st.selectbox(
        "Clear frame for A/B selection",
        proposals.keyframes,
        format_func=lambda frame: f"Frame {frame} · {(frame - impact) / fps:+.1f} s from impact",
        index=min(range(len(proposals.keyframes)), key=lambda index: abs(proposals.keyframes[index] - impact)),
        key=f"anchor-{clip_id}",
    )
    seeds = _seed_controls(original, proposals, anchor, dimensions, clip_id)
    seed_identity = (
        anchor,
        tuple((seed.role, seed.bbox, seed.class_id) for seed in seeds) if seeds is not None else None,
    )
    seed_state_key = f"seed-identity-{clip_id}"
    previous_seed_identity = st.session_state.get(seed_state_key)
    if previous_seed_identity is not None and previous_seed_identity != seed_identity:
        st.session_state[f"identified-{clip_id}"] = False
    st.session_state[seed_state_key] = seed_identity
    anchor_image = cv2.cvtColor(_frame(str(video), anchor, source_hash), cv2.COLOR_RGB2BGR)
    panel = draw_panel(
        anchor_image,
        [list(row) for row in proposals.proposals[anchor]],
        impact_box,
        f"Identify participants at source frame {anchor}",
        crop,
        width,
        {seed.role: list(seed.bbox) for seed in seeds} if seeds else {},
    )
    st.image(cv2.cvtColor(panel, cv2.COLOR_BGR2RGB))
    identified = st.checkbox("I identified A/B in this frame", key=f"identified-{clip_id}")
    state_key = f"assisted-review-{clip_id}"
    if state_key not in st.session_state:
        saved = args.work / "assisted" / clip_id / "current.json"
        if saved.exists():
            loaded = AssistedReview.model_validate_json(saved.read_bytes())
            if (
                loaded.propagation.source_video_sha256 != source_hash
                or loaded.propagation.proposals_sha256 != sha256_file(proposal_path)
            ):
                raise IncidentError(
                    "Saved assistance belongs to different video/proposals. Inspect that receipt before starting a new review."
                )
            st.session_state[state_key] = loaded
    if st.button(
        "Propagate A/B across the clip", type="primary", disabled=seeds is None or not identified or not reviewer
    ):
        previous_review = cast(AssistedReview | None, st.session_state.get(state_key))
        try:
            with st.spinner("Following the selected participants locally…"):
                propagation = propagate_participants(
                    video,
                    clip_id,
                    source_hash,
                    args.registry,
                    proposal_path,
                    anchor,
                    cast(tuple[ParticipantSeed, ...], seeds),
                    policy,
                )
            checks = tuple(
                HumanCheck(
                    role=seed.role,
                    source_frame=anchor,
                    bbox=seed.bbox,
                    reviewer=reviewer,
                    checked_at=datetime.now(UTC).isoformat(),
                )
                for seed in propagation.seeds
            )
            st.session_state[state_key] = AssistedReview(
                schema_version="1.0",
                propagation=propagation,
                checks=checks,
                corrections=(),
                notes=previous_review.notes if previous_review is not None else original.notes,
            )
        except (IncidentError, ValueError, cv2.error) as error:
            st.error(str(error))
    review = cast(AssistedReview | None, st.session_state.get(state_key))
    if review is None:
        st.info("Identify A/B above, then propagate their boxes. No label is automatically marked human verified.")
        return
    st.subheader("2. Review flagged frames")
    st.caption(
        f"Active propagation started from source frame {review.propagation.anchor_frame}. Use Propagate again to change the participant seeds."
    )
    pending = _pending_frames(review)
    columns = st.columns(3)
    counters = tuple(column.empty() for column in columns)
    show_all = st.toggle(
        "Show all frames for a fully verified evaluation clip", value=False, key=f"all-frames-{clip_id}"
    )
    view_key = hashlib.sha256(review.propagation.model_dump_json().encode()).hexdigest()[:16]
    visible_frames = review.propagation.keyframes if show_all else pending
    valid = True
    for frame in visible_frames:
        cells = tuple(cell for cell in review.propagation.cells if cell.source_frame == frame)
        checks, corrections, frame_valid = _render_frame(
            frame, cells, review, video, proposals, impact_box, width, crop, reviewer, view_key, dimensions
        )
        review = review.model_copy(update={"checks": checks, "corrections": corrections})
        valid = valid and frame_valid
    notes = st.text_area("Review notes", value=review.notes, key=f"notes-{view_key}")
    review = review.model_copy(update={"notes": notes})
    st.session_state[state_key] = review
    pending = _pending_frames(review)
    counters[0].metric("Flagged frames needing review", len(pending))
    counters[1].metric("Human-checked boxes", f"{len(review.checks)} / {len(review.propagation.cells)}")
    counters[2].metric(
        "Automatically continued boxes", sum(cell.origin == "automatic" for cell in review.propagation.cells)
    )
    try:
        label = reviewed_label(review, original, reviewer)
    except (IncidentError, ValidationError) as error:
        st.error(str(error))
        return
    if label.status == "verified":
        st.success("Every A/B box was explicitly checked. This clip can be saved as a verified evaluation label.")
    elif not pending:
        st.info(
            "No flagged frames remain. Unchecked continuations stay pseudo-labels. Save this draft for development, or show all frames to verify a small evaluation subset."
        )
    else:
        st.caption("Saving progress retains unresolved flags and never marks unchecked continuations verified.")
    if st.button(
        "Save verified label" if label.status == "verified" else "Save assisted draft",
        type="primary",
        disabled=not valid or not reviewer,
        key=f"save-{view_key}",
    ):
        try:
            saved_label = save_assisted_review(review, original, reviewer, destination, args.work.resolve())
        except (IncidentError, ValueError, ValidationError) as error:
            st.error(str(error))
        else:
            st.success(
                f"Saved {saved_label.status} label with {len(review.checks)} human-checked boxes. Choose the next clip when ready."
            )


if __name__ == "__main__":
    main()
