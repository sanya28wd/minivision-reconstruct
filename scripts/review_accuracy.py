"""Review complete development clips, append source-bound event annotations, and re-score paired candidates.

Human participant keyframes are reviewed in the existing assisted impact-label app.
This screen records full-clip contact truth, including explicit no-contact recordings;
it never turns an absent annotation or a negative model report into a negative label.
"""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import streamlit as st
from pydantic import ValidationError

from minivision_reconstruct.domain.errors import EvidenceError
from minivision_reconstruct.incident.accuracy_benchmark import (
    AccuracyCorpus,
    ClipEventReview,
    latest_event_review,
    save_event_review,
    score_accuracy_case,
    score_accuracy_corpus,
    verified_tracking_preview,
)
from minivision_reconstruct.incident.proposal_benchmark import AnnotatedEvent
from minivision_reconstruct.perception.benchmark import validate_development_source
from minivision_reconstruct.reconstruction.media import ReplayMediaConnector
from minivision_reconstruct.reconstruction.storage import load_bundle, read_record


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cases-root", "corpus", "registry", "scores"):
        parser.add_argument("--" + name, required=True, type=Path)
    return parser.parse_args(sys.argv[1:])


def main() -> None:
    args = arguments()
    st.set_page_config(page_title="Reconstruction accuracy review", layout="wide")
    st.title("Reconstruction accuracy review")
    st.caption(
        "Compare complete clips. Reference annotations require your explicit review; model suggestions stay separate."
    )
    corpus = read_record(args.corpus, AccuracyCorpus)
    selected = st.sidebar.selectbox(
        "Recording",
        range(len(corpus.cases)),
        format_func=lambda index: corpus.cases[index].title,
    )
    case = corpus.cases[selected]
    validate_development_source(args.registry, case.source_video_sha256, case.split)
    baseline = load_bundle(
        case.baseline_reconstruction,
        case.baseline_scene_revision,
        case.baseline_marker_revision,
    )
    if baseline.manifest.source_video_sha256 != case.source_video_sha256:
        raise ValueError("The review recording does not match the pinned source video.")
    score = score_accuracy_case(case, args.registry)
    st.subheader(case.title)
    if case.split == "synthetic":
        st.info(
            "Synthetic control with scripted tracks and known no-contact truth. These results do not measure real-world accuracy."
        )
    else:
        st.warning(
            "Candidate reconstruction is unreviewed and has not replaced the app’s selected reconstruction."
        )
    comparison = st.columns(2)
    for column, heading, channel in (
        (comparison[0], "Original", score.baseline),
        (comparison[1], "Report-guided candidate", score.candidate),
    ):
        with column:
            st.write(f"**{heading}**")
            st.write(
                f"{channel.contact_proposals} contact proposals · {channel.proximity_proposals} proximity proposals"
            )
            if channel.contact is None:
                st.caption("Contact precision and recall await full-clip review.")
            else:
                st.write(
                    f"Contact matches: {channel.contact.matched_events}; false alarms: {channel.contact.false_positives}; missed contacts: {channel.contact.false_negatives}"
                )
    st.caption(
        "The same contact rules score both variants. More detections or fewer IDs alone do not establish accuracy."
    )
    media = ReplayMediaConnector(
        args.cases_root,
        case.baseline_reconstruction,
        case.baseline_scene_revision,
        case.baseline_marker_revision,
        0,
    )
    st.video(str(media.video_path))
    with st.expander("Compare proposed vehicle tracks", expanded=False):
        st.caption(
            "Compare the same recording before and after report-guided tracking. Use the overlaid source-frame numbers and timestamps for citations; video playback uses a presentation clock."
        )
        previews = st.columns(2)
        for column, heading, run, scene, marker in (
            (
                previews[0],
                "Original",
                case.baseline_reconstruction,
                case.baseline_scene_revision,
                case.baseline_marker_revision,
            ),
            (
                previews[1],
                "Report-guided candidate",
                case.candidate_reconstruction,
                case.candidate_scene_revision,
                case.candidate_marker_revision,
            ),
        ):
            with column:
                st.write(f"**{heading}**")
                preview = verified_tracking_preview(
                    run, load_bundle(run, scene, marker)
                )
                if preview is None:
                    st.info("The tracking preview has not been rendered for this run.")
                else:
                    st.video(str(preview))
    with st.expander("Inspect original source frames", expanded=False):
        frame_number = int(
            st.number_input(
                "Source frame",
                min_value=0,
                max_value=len(baseline.source_frames) - 1,
                step=1,
                key=f"frame-{case.case_id}",
            )
        )
        st.image(
            media._decode_frame(frame_number),
            caption=f"Original source frame {frame_number} · {baseline.source_frames[frame_number].source_time:.6f} s",
        )
    current = latest_event_review(case.event_reviews)
    if current is not None:
        st.success(
            f"Full clip reviewed by {current[1].reviewer}. Saved reviews remain in the evidence history."
        )
    if case.split == "development":
        reviewer = st.text_input("Your name", key="human-reviewer")
        st.write("**Reference contact events**")
        st.caption(
            "Watch the whole recording, then enter every collision or single-vehicle contact interval. Use zero events only after checking the complete clip for contact."
        )
        initial = current[1].events if current is not None else ()
        count = int(
            st.number_input(
                "Number of contact events in the complete recording",
                min_value=0,
                max_value=20,
                value=len(initial),
                step=1,
                key=f"count-{case.case_id}",
            )
        )
        events: list[AnnotatedEvent] = []
        for index in range(count):
            prior = initial[index] if index < len(initial) else None
            with st.container(border=True):
                kind = st.selectbox(
                    f"Event {index + 1}: type",
                    ("collision_candidate", "single_vehicle_candidate"),
                    format_func=lambda value: (
                        "Collision between road users"
                        if value == "collision_candidate"
                        else "Single-vehicle contact or overturn"
                    ),
                    index=1
                    if prior is not None
                    and prior.event_type == "single_vehicle_candidate"
                    else 0,
                    key=f"kind-{case.case_id}-{index}",
                )
                start = int(
                    st.number_input(
                        f"Event {index + 1}: first source frame",
                        min_value=0,
                        max_value=len(baseline.source_frames) - 1,
                        value=prior.frame_window[0] if prior is not None else 0,
                        step=1,
                        key=f"start-{case.case_id}-{index}",
                    )
                )
                end = int(
                    st.number_input(
                        f"Event {index + 1}: last source frame",
                        min_value=start,
                        max_value=len(baseline.source_frames) - 1,
                        value=max(start, prior.frame_window[1])
                        if prior is not None
                        else start,
                        step=1,
                        key=f"end-{case.case_id}-{index}",
                    )
                )
                st.caption(
                    f"Source interval {baseline.source_frames[start].source_time:.6f}–{baseline.source_frames[end].source_time:.6f} s"
                )
                events.append(
                    AnnotatedEvent(
                        event_id=f"review-contact-{index + 1}",
                        event_type=kind,
                        frame_window=(start, end),
                    )
                )
        note = st.text_area("Review notes", key=f"note-{case.case_id}")
        checked = st.checkbox(
            "I watched the complete recording and checked every contact event, including whether there was no contact.",
            key=f"complete-{case.case_id}",
        )
        if st.button(
            "Save my full-clip reference review",
            disabled=not checked or not reviewer.strip(),
            type="primary",
        ):
            review = ClipEventReview(
                format="minivision.full-clip-review/1",
                source_video_sha256=case.source_video_sha256,
                source_frame_count=len(baseline.source_frames),
                reviewer=reviewer.strip(),
                origin="human",
                reviewed_at=datetime.now(UTC),
                complete_clip_reviewed=True,
                events=tuple(events),
                notes=note,
            )
            save_event_review(case.event_reviews, review)
            snapshot = args.scores / f"score-{uuid4().hex}.json"
            score_accuracy_corpus(args.corpus, args.registry, snapshot)
            st.success(
                "Your source-bound review and updated paired score were saved. Participant identities still require their own keyframe checks."
            )
        st.link_button(
            "Review A/B vehicle identities and keyframes", "http://localhost:8530"
        )
    st.caption(
        "Reference vehicle boxes are checked in the existing assisted-label screen. Draft suggestions never count as verified identity truth."
    )
    if st.button("Refresh paired scores from saved reviews"):
        snapshot = args.scores / f"score-{uuid4().hex}.json"
        score_accuracy_corpus(args.corpus, args.registry, snapshot)
        st.success(
            "A new paired score snapshot was saved with the exact annotation hashes."
        )


if __name__ == "__main__":
    try:
        main()
    except (EvidenceError, OSError, ValueError, ValidationError) as error:
        st.error(str(error))
