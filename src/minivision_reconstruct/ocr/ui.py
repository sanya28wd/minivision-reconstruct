"""Source-linked road context in the reconstruction workspace."""

from pathlib import Path
from uuid import uuid4

import streamlit as st

from minivision_reconstruct.movement.ui import SEEK_KEY
from minivision_reconstruct.ocr.pipeline import extract_case_ocr, load_ocr_run


def render_ocr_panel(cases_root: Path, case_id: str, source_sha256: str) -> None:
    """Expose explicit extraction, raw text, temporal alternatives, and source-frame seeks."""
    st.subheader("Timestamp and road-sign evidence")
    with st.expander("Extract local OCR"):
        config = st.text_input("OCR configuration", value="configs/ocr.json", key=f"ocr-config-{case_id}")
        run_id = st.text_input("New OCR run ID", value="ocr-001", key=f"ocr-new-run-{case_id}")
        if st.button("Extract English / Arabic context", key=f"ocr-extract-{case_id}"):
            with st.spinner("Reading configured regions locally…"):
                extract_case_ocr(cases_root, case_id, run_id, Path(config), "fixed-camera-1")
            st.success("OCR observations saved. Review their source frames before relying on them.")
    root = cases_root / case_id / "analysis/ocr"
    runs = tuple(path for path in sorted(root.iterdir()) if (path / "manifest.json").is_file()) if root.is_dir() else ()
    if not runs:
        st.info("OCR has not been run. No timestamp or sign context is inferred.")
        return
    selected = st.selectbox("OCR run", runs, format_func=lambda path: path.name, key=f"ocr-select-{case_id}")
    manifest, readings, context = load_ocr_run(selected, source_sha256)
    st.caption(
        f"{manifest.engine_version} · {len(manifest.sampled_frames)} sampled source frames. OCR remains unverified; sign limits do not measure vehicle speed."
    )
    st.dataframe(
        [
            {
                "region": item.region_id,
                "field": item.field,
                "state": item.state,
                "window": str(item.window),
                "alternatives": "; ".join(
                    f"{choice.value} ({len(choice.source_frames)} frames)" for choice in item.alternatives
                ),
            }
            for item in context
        ],
        hide_index=True,
    )
    with st.expander("Raw OCR readings and source citations"):
        st.dataframe(
            [
                {
                    "raw text": reading.raw_text,
                    "normalized text": reading.normalized_text,
                    "confidence": reading.confidence,
                    "view": reading.view_id,
                    "source frame": reading.source_frame,
                    "source seconds": reading.source_time,
                    "region": reading.region_id,
                }
                for reading in readings
            ],
            hide_index=True,
        )
        if readings:
            target = st.selectbox(
                "Inspect OCR evidence",
                readings,
                format_func=lambda reading: (
                    f"Frame {reading.source_frame} · {reading.source_time:.3f} s · {reading.raw_text}"
                ),
                key=f"ocr-reading-{case_id}",
            )
            if st.button("Go to OCR source frame", key=f"ocr-seek-{case_id}"):
                st.session_state[SEEK_KEY] = {
                    "source_frame": target.source_frame,
                    "track_id": None,
                    "action_id": uuid4().hex,
                }
                st.rerun()
