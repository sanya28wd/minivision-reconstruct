# tracker-botsort-001: development results (2026-11-21)

Plan: `PLAN.md` (written before the run). 40 `real_dev` windows; `real_test` not opened. Run:
`data/accident/real/evaluation-work/dev-comparison-003-botsort` (completed, code-integrity check passed). Baseline:
`dev-comparison-001` (frozen ByteTrack). Incident proposals rescored with `configs/incident_image_004.json`
(`rescore-004-dev-comparison-003-botsort`, `rescore-004-dev-comparison-001`).

| Variant | Tracker | Impact continuity (of 40) | Total identities | Collision hits | Wrong-time collisions | Any proposal ≤1 s | Tracking s |
|---|---|---:|---:|---:|---:|---:|---:|
| 640 | ByteTrack | 24 | 1235 | 0 | 1 | 20 | 115 |
| 640 | BoT-SORT + appearance | **31** | **841** (−32 %) | 2 | 1 | **25** | 365 |
| 1280 + linking | ByteTrack | 23 | 1290 | **3** | 0 | 19 | 395 |
| 1280 + linking | BoT-SORT + appearance | **28** | **1031** (−20 %) | 2 | 0 | 21 | 709 |

Impact continuity = a track in the released impact region exists both before and after the impact. Collision hit =
primary collision proposal within 1.0 s of the impact and inside the released impact box.

## Decision (pre-declared rule, `larger-1280-linked`)
- Impact continuity at least the baseline's: 28 ≥ 23 — met.
- Identities down at least 10 %: −20 % — met.
- Collision hits do not fall: 3 → 2 — **not met**.

**BoT-SORT is not adopted for `larger-1280-linked`; ByteTrack stays the frozen tracker.** The hit difference is one clip.

## Observations (post hoc, not decisions)
- BoT-SORT improved tracking on both detector sizes; the 640 px variant with BoT-SORT had the best continuity (31),
  fewest identities (841) and most proposals within 1 s (25) of all four rows, at about 3x ByteTrack's tracking time.
- Appearance embeddings came from an ImageNet classifier (`models/yolov8n-cls.pt`), not a purpose-trained ReID model.
- Adopting 640 + BoT-SORT, or 1280 + BoT-SORT without linking, needs a new pre-declared plan (`tracker-botsort-002`);
  choosing it from this table would be selection on the same 40 clips.

All numbers are development-only and rest on released impact labels; none is a held-out result.
