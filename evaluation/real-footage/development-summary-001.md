# Development impact-window comparison

Forty registered `real_dev` ACCIDENT clips were processed, every frame from three seconds before to three seconds after the labelled impact, clipped to the source duration. Each detector variant processed 5,037 source frames. No `real_test` video was opened. These are development-window diagnostics, not full-clip or held-out accuracy results.

The 640px and 1280px variants use identical YOLOv8n weights and the frozen Week 3 ByteTrack configuration. Appearance linking is a separate derived run; its original tracks remain available. Model/config hashes, exact commands, raw source-frame tracks, proposed events, link decisions and frozen implementation snapshots are retained in the local raw artifacts.

| Diagnostic | 640px baseline | 1280px input | 1280px with fragment linking |
|---|---:|---:|---:|
| Clips with a detection intersecting the labelled impact region | 33 / 40 | 34 / 40 | 34 / 40 |
| Clips with an impact-region track also present one frame before and after impact | 24 / 40 | 22 / 40 | 23 / 40 |
| Visible tracked observations | 27,848 | 37,056 | 37,056 |
| Sum of within-clip track IDs | 1,235 | 1,495 | 1,290 |
| Clips with a collision proposal within 0.5 seconds and inside the primary impact region | 0 / 40 | 0 / 40 | 1 / 40 |
| Tracking / refinement processing seconds across all windows | 114.60 | 388.20 | 394.55 |

The released impact region does not identify the two colliding vehicles. Region intersection and short track survival are diagnostic checks, not vehicle recall, correct identity continuity, or evidence that fragment links are correct. More observations or fewer IDs do not establish better tracking. The more conservative image-space incident logic still misses most labelled collisions; it is a development candidate, not a validated collision detector.

An ablation applying only fragment linking to the cached 640px baseline proposed 187 links and reduced the summed track IDs from 1,235 to 1,048. The short impact-region survival diagnostic remained 24 / 40. The 1280px variant proposed 205 links. These links require review; neither experiment establishes an accuracy improvement. The production detector configuration remains unchanged.

Twenty predefined development clips have source-bound AI-labelled participant boxes used as provisional ground truth. Their separate [provisional evaluation report](provisional-ai-impact-comparison-001.md) scores the same cached tracks and retains AI attribution and uncertainty. Independent human validation is a future step; no participant clips are human verified. Detection precision/recall, verified identity continuity, and false alarms remain unmeasured. The primary benchmark labels do not exhaustively label every event or negative interval, so unmatched proposals are not counted as established false alarms. Single-vehicle impacts and collision subtype remain unassessed by the image-space candidate.

Raw comparison: `data/accident/real/evaluation-work/dev-comparison-001/`. Its manifest SHA-256 is `a9fadb142bd6d3fb94c09ed950a770575528acd604b2dd49a9547d55c3187f3a`. Baseline-only fragment ablation: `data/accident/real/evaluation-work/baseline-fragments-001/`. Large raw files stay outside Git; the compact aggregate is `development-summary-001.json`. The frozen source snapshots document the implementation actually measured; subsequent type annotations and track-age bookkeeping do not turn these diagnostics into verified accuracy results.

The reproducible comparison command, run from the repository root, is:

```sh
PYTHONPATH=src .week6-venv/bin/python scripts/evaluate_real_development.py \
  --selection evaluation/real-footage/selection.csv --data-root data/accident/real \
  --registry data/registry.csv --baseline-detector configs/yolov8n_tracking.json \
  --candidate-detector configs/yolov8n_tracking_1280.json \
  --tracker configs/bytetrack_week3_frozen.json --fragments configs/fragment_linking.json \
  --incident configs/incident_image.json --labels evaluation/real-footage/impact-labels/real_dev \
  --output evaluation/real-footage/dev-comparison-001 --before-seconds 3 --after-seconds 3
```

Score the cached tracks against the current AI-labelled provisional reference without repeating inference:

```sh
PYTHONPATH=src .week6-venv/bin/python scripts/score_ai_impact_review.py \
  --comparison data/accident/real/evaluation-work/dev-comparison-001 \
  --registry data/registry.csv --selection evaluation/real-footage/selection.csv \
  --labels evaluation/real-footage/impact-labels/ai-review-001 \
  --review evaluation/real-footage/ai-impact-review-001.json \
  --receipt evaluation/real-footage/ai-impact-review-001-results.json \
  --output evaluation/real-footage/provisional-ai-impact-comparison-001.json
```

The output is versioned and refuses overwriting an existing result. Its JSON records the command arguments,
reference receipts and implementation hashes. After independent human validation, score the corrected labels:

```sh
PYTHONPATH=src .week6-venv/bin/python scripts/score_impact_review.py \
  --comparison data/accident/real/evaluation-work/dev-comparison-001 \
  --registry data/registry.csv --labels evaluation/real-footage/impact-labels/real_dev \
  --output evaluation/real-footage/verified-impact-comparison-002.json
```

The score command refuses drafts and mismatched source hashes and retains each verified annotation with its scores. These development diagnostics do not satisfy the protocol's prerequisites for freezing a final configuration and running the sealed test set.
