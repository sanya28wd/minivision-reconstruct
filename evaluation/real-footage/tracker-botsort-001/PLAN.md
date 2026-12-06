# tracker-botsort-001: pre-declared plan (2026-11-21, written before the run)

## Question
Does BoT-SORT with appearance features keep crash vehicles tracked through the impact better than the frozen
ByteTrack, with fewer duplicate identities, on the same detections and windows?

## Fixed setup (no tuning)
- Clips: the 40 `real_dev` windows (±3 s around the released impact). `real_test` is not opened.
- Detectors: unchanged — `configs/yolov8n_tracking.json` (640) and `configs/yolov8n_tracking_1280.json` (1280),
  plus the existing fragment linking (`configs/fragment_linking.json`).
- Tracker: `configs/botsort_reid_001.json`. ByteTrack's frozen thresholds are copied unchanged; BoT-SORT adds
  `gmc_method: none` (fixed cameras), Ultralytics' default `proximity_thresh` 0.5 and `appearance_thresh` 0.8, and
  appearance embeddings from `models/yolov8n-cls.pt` (ImageNet classifier, sha256 11fa19f2…980a; a purpose-trained
  ReID model needs `onnxruntime`, a dependency change left for its own ticket). No value is tuned on these clips.
- Baseline: `data/accident/real/evaluation-work/dev-comparison-001` (ByteTrack, same detectors and windows).

## Measures (per variant, all 40 clips)
1. Primary — impact continuity: clips where a track in the released impact region exists both before and after the
   impact (`diagnostic_ids_present_before_and_after_impact` non-empty).
2. Primary — identity count: total `unique_track_ids`.
3. Secondary — incident proposals: rescore with `configs/incident_image_004.json`; collision hits (primary proposal
   within 1.0 s and inside the impact box) and wrong-time collisions; timing rows of `evaluate_combined.py score`.
4. Cost — `tracking_seconds`.

## Decision rule (fixed in advance)
Adopt BoT-SORT for `larger-1280-linked` only if impact continuity is at least the baseline's, total identities fall by
at least 10 %, and collision hits do not fall. Otherwise keep ByteTrack and record the result. Either way the numbers
are development-only and rest on released impact labels; none is a held-out result.
