# incident-image-development-004: development results (2026-11-21)

40 `real_dev` windows (±3 s around the released impact). No `real_test` clip was opened. Plan, addenda and
the post-hoc experiment 2 are in `PLAN.md`; raw grids in `tuning-*.json`.

## Collision proposals (primary proposal within 1.0 s and inside the released impact box)

| Tracks | 003 | 004 cross-validated | 004 on all 40 (optimistic) | Wrong-time collisions (004, all 40) |
|---|---:|---:|---:|---:|
| YOLOv8n 1280 + fragment linking | 1 | 3 | 3 | 0 |
| YOLOv8x 1280 + fragment linking | 0 | 0 | 0 | 1 |

`configs/incident_image_004.json` = 003 plus track continuation at contact (`disruption_window_seconds` 1.0,
`continuation_distance_heights` 1.0) and `contact_distance_heights` 1.0. With these options absent, the code
reproduces every cached 003 event byte for byte (120/120 runs).

Rejected by the fixed objective: treating track loss as a consequence (`any_two_consequences`, +4–8 wrong-time
collisions) and accepting a stop on both road users (`stop_and_heading_or_both_stopped`, +3–11): queued
vehicles also stop together, and image-space rules cannot tell a crash stop from a queue stop.

## Timing only (`scripts/evaluate_combined.py score`, rescored 004 events, no location check)

| Tracks | Collision ±0.5 s | Collision or near miss ±1.0 s | Any proposal within 1.0 s |
|---|---:|---:|---:|
| YOLOv8n 1280 + linking | 4 | 14 (was 11 with 003) | 19 |
| YOLOv8x 1280 + linking | 1 | 18 | 22 |

## Detector diagnostics (003 logic)

| | YOLOv8n 1280 | YOLOv8x 1280 |
|---|---:|---:|
| Impact region detected | 34 | 37 |
| Impact-region track present before and after impact | 23 | 29 |
| Tracking seconds, 40 windows | 395 | 1499 |

YOLOv8x sees and keeps more of the impact, but its smoother tracks rarely show stop AND heading jump, so fewer
proposals become collisions. In most impact proposals a stopped vehicle has too little path to measure heading.

## What this means

Rules on 2D tracks alone now place a proposal within 1 s of the impact in about half the clips, but cannot
reliably label which ones are crashes. That decision needs scene understanding (the video analysis): the
reconstruction supplies frame-accurate timing and tracks, the video analysis decides crash vs queue. The
combined rows of `evaluate_combined.py` measure this once video analyses exist.

The YOLOv8x run (`dev-comparison-002-yolov8x`) failed its final code-integrity check because
`incident/image_space.py` was edited mid-run; all detection and tracking code matched its recorded hashes,
so its tracks are valid and only incident proposals were re-derived. All numbers are development-only and
rest on released impact labels; none is a held-out result.
