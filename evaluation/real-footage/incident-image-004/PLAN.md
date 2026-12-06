# incident-image-development-004 tuning plan (written 2026-11-21, before any 004 variant was run)

Goal: turn near misses that are really impacts into collision proposals without adding wrong-time collisions.

Data: the 40 `real_dev` windows (±3 s around the released impact) already tracked in
`dev-comparison-001`, tracks variant `larger-1280-linked`. No sealed `real_test` clip is read.

Fixed grid (16 variants), every other threshold equal to `incident-image-development-003`:
- collision_rule: stop_and_heading | any_two_consequences
- disruption_window_seconds: 0.5 | 1.0
- continuation_distance_heights: none | 1.0
- contact_distance_heights: 0.75 | 1.0

Per clip, against the released impact time and box:
- hit: the primary collision proposal (highest confidence, most consequence signals, earliest) peaks within
  1.0 s of the impact and its location lies inside the released impact box.
- wrong-time collision: any collision proposal more than 1.0 s from the impact (a false-alarm proxy; other
  real incidents inside a 6 s window are rare but possible).

Objective (fixed now): hits − wrong-time collisions; ties prefer fewer wrong-time collisions, then the
simpler variant (fewer options switched on).

Honest estimate: 2-fold cross-validation. Folds alternate clips sorted by (collision type, clip id). The best
variant on fold A is scored on fold B and vice versa; the sum is the reported estimate. The variant chosen on
all 40 clips becomes `incident-image-development-004`; its all-40 score is optimistic and reported as such.

## Addendum (written after the 1280-linked grid result, before any YOLOv8x track was produced)

Result on `larger-1280-linked` tracks: 003 = 1 hit / 0 wrong-time; cross-validated 004 = 3 hits / 1 wrong-time;
chosen on all 40 = grid-07 (stitching 1.0, contact 1.0, stop_and_heading) = 3 hits / 0 wrong-time. The
any-two-consequences rule adds 4–8 wrong-time collisions and is rejected by the objective.

A second detector run (`dev-comparison-002-yolov8x`, YOLOv8x at 1280 px, `configs/yolov8x_tracking_1280.json`,
same tracker and fragment linking; its variant folders are still named `larger-1280*`) is scored with the
identical grid, objective and folds. No new grid value is added after seeing either result.

## Note on `dev-comparison-002-yolov8x` (2026-11-21)

The run processed all 40 clips, then failed its final code-integrity check because `incident/image_space.py`
was edited while it ran (the 004 options were added). Every detection, tracking and fragment-linking file
listed in its `plan.json` still matches its recorded SHA-256, so its `tracks.jsonl` are valid; its own
`events.jsonl` used the 003 logic loaded at start. Incident proposals are re-derived from the tracks only.

## Experiment 2 (post-hoc; written after diagnosing experiment 1, before running it)

Diagnosis (both detectors, 003 logic, best proposal within 1 s of the impact): most impact proposals show a
post-event stop but no heading jump (YOLOv8n 13, YOLOv8x 17 clips), because a stopped vehicle has too little
path after the event to measure heading. Requiring stop AND heading rejects most real impacts.

Added option `collision_rule = "stop_and_heading_or_both_stopped"`: contact distance plus either the 003
evidence, or a post-event stop observed on BOTH road users. Queued vehicles also both stop, so the wrong-time
count is the guard. This idea came from looking at these 40 development clips, so its cross-validated
number is still optimistic; only an untouched set can confirm it.

Grid (8): disruption 1.0 · continuation none | 1.0 · contact 0.75 | 1.0 · rule stop_and_heading |
stop_and_heading_or_both_stopped. Same objective, folds and hit definition; both detectors' linked tracks.
