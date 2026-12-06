# P06 ticket: two new reconstruction-worker operations for the report app

**App side:** done in the working tree (owner decision 2026-12-04: the owner took over the app ticket). Not committed or pushed. See "App side, completed" below.
**Status:** the worker operations exist and are tested (`integration/test_case_pipeline_p06.py`). The app calls them: `case_runner.py` allows `crash_window` and `camera_profile`.

The call convention is unchanged: the app runs `python -m integration.case_pipeline <operation>` with the usual JSON request on stdin (`case_id`, `operation_id`, `sha256`, `tracking_run`, `calibration_revision`, `parameters`). It reads one JSON object from stdout. Errors exit non-zero, and the reason is the last stderr line. Both operations are idempotent per `operation_id` and keep the existing receipt journal.

## 1. `crash_window`: track the seconds around a known crash

**Why:** on 59 fresh synthetic crashes with per-vehicle truth (run once), the ordinary tracker keeps the crash vehicles' identities through the impact for 21% of them; the crash-window setting keeps 86% (77 gained, 0 lost), with ordinary-traffic IDF1 up 2 points. The numbers are in `outputs/accuracy-improvement/phase-3-001/P03-06d/RESULTS.md`.

**Request parameters:**

| Field | Meaning |
|---|---|
| `crash_time_seconds` | Source time of the crash |
| `crash_time_source` | `"officer"` or `"alert_model"` (required, recorded) |
| `before_seconds`, `after_seconds` | Optional, default 5 each, at most 30 |

**Response:**
```json
{"crash_window_run": "crash-window-<operation hex>", "crash_time_seconds": 12.4, "crash_time_source": "officer",
 "identity_counts": {"kept": 3, "relinked": 1, "uncertain": 1, "outside": 9}, "uncertain_identities": [7]}
```

**Files:** `analysis/tracks/<crash_window_run>/` contains:
- `tracks.jsonl`: the evidence-v1 TrackRecord schema and states, unchanged;
- `identity.json`;
- `run_manifest.json` (`kind: "crash_window"`).

The ordinary tracking run is untouched.

**What the app should show:**
- Each vehicle near the crash with its identity state:
  - `kept`: same ID before and after;
  - `relinked`: two tracker IDs joined by the contact pass (an attributed correction, reviewable);
  - `estimated`: spans the crash only on an estimate placed on a merged box. Display it dashed and never call it an observation;
  - `uncertain`: show a gap. Do not draw a line through the impact.
- `contact_estimates` in `identity.json` are estimates. They must never be shown as detections.

**Server configuration (environment):**
- `INCIDENTDESK_CRASH_WINDOW_DETECTOR_CONFIG=configs/yolov8x_crash_window.json` and `INCIDENTDESK_CRASH_WINDOW_TRACKER_CONFIG=configs/botsort_crash_window.json` (absolute paths): the adopted P03-06d setting. Without them the operation refuses. The detector config uses `device: mps` (Mac GPU); on a Linux GPU server use `cuda`, on CPU expect minutes per window.
- `INCIDENTDESK_CRASH_WINDOW_CONTACT_CONFIG`: path to `configs/contact_identity.json`. Leave it **unset**: the contact pass was not adopted (P03-06d: +0 vehicles on top of the crash-window setting).
- A replay of an operation under a changed crash-window configuration is refused (stale output is never reported as made by the new setting).

## 2. `camera_profile`: reuse a known camera's geometry

**Request parameters:**
- `{"action": "lookup"}` fingerprints the upload's fixed scene and compares it with stored profiles. The response is:
  ```json
  {"profile": null | {profile_id, revision, camera_label, geometry, review_state}, "checks": [...], "applied": false}
  ```
  A match is **offered, never applied**. The reviewer confirms it as they would any calibration. `checks` lists every comparison (score, threshold, status: `match`, `resolution_changed` or `view_changed`) for the audit trail.
- `{"action": "save", "camera_label": "...", "reviewer": "..."}` with `calibration_revision` set creates a profile from the case's calibration. It is `reviewed` only if that revision has a quality review. It is refused without a calibration revision.

**Server configuration:** `INCIDENTDESK_CAMERA_PROFILES_ROOT`, an absolute directory. Profile revisions there are immutable. A damaged profile file is listed in `checks` with status `unreadable` and never used.

**Known limit (P05-01 result):** no wrong camera was ever offered (0/210 different cameras, 63/63 moved cameras flagged), but reuse was reliable only for long recordings (21/21 Brno); short clips may not be recognised (0/4 CityFlow S04 to S05). Treat "no known camera" as normal.

## 3. `build`: optional crash time (existing operation, new optional parameters)
`crash_time_seconds` + `crash_time_source` (`officer` | `alert_model`). When given, the movement analysis never labels
a road user "stopped" within ±0.5 s of the crash, and proposes no stop or start there. An impact jolt cannot be resolved
from contact-point displacement (P05-05: wrong "stopped" labels fell from 5.2% to 0.8%). The movement manifest's
limitations state it. Without the parameters, build behaves exactly as before.

Exports (P05-06) now caption every frame with the geometry state, the quality state and the source frame/time. Each
export folder holds `geometry_state.json`.

## App changes requested
1. Add `crash_window` and `camera_profile` to the allowed operations in `case_runner.py`.
2. **Crash window:** after `track`, when the case has a crash time (officer-entered, or the alert model's localisation), call `crash_window`. Store the run ID on the case result and show identity states in the replay and report. "Uncertain" appears as a gap with the reason.
3. **Camera profiles:** at upload, call `camera_profile` with `lookup`. If a profile matches, show "Known camera: <label> (match score)" with a confirm button that pre-fills the calibration. After a reviewed calibration, offer "Save as camera profile".
4. When the case has a crash time, pass it to `build` as well (`crash_time_seconds`, `crash_time_source`).
5. No automatic fact or fault approval follows from any of these operations.

## App patch (2026-12-04, first part)
Patch: `docs/migration/P06-APP-PATCH.diff` (9 files; applies cleanly to the pre-patch app with `patch -p1`). Written at
the owner's request for Joseph to review. It is not committed or pushed, and Joseph decides whether to merge it.
- `case_runner.py`: allows `crash_window` and `camera_profile` (item 1).
- `case_jobs.py`: adds both operations to the job queue. `crash_window` shows the case as building; `camera_profile`
  shows it as calibrating. A failure of either keeps the case's stage (it does not mark the case failed), because they
  are add-ons.
- Migration `0027_case_crash_window_profiles` (up/down): widens the job-operation check constraint. Down fails if any
  rows use the new operations.
- `cases.py`: `PipelineResult.crash_window` and `PipelineResult.camera_profile` (optional).
- `case_job_process.py`: `worker_parameters()`. It passes the stored crash time to `build` (item 4).
- `web/case_workspace.py` + `case_detail.html`:
  - Reconstruction tab: a "Track through the crash" panel takes the officer's crash time (validated within the video
    length; window 1-30 s). It shows identity counts and lists uncertain identities, with "Do not treat their paths as
    continuous" (item 2).
  - Calibration tab: a "Known camera" panel offers lookup and shows "Known camera: <label> · <score>" with "A match is
    offered, never applied". "Save as camera profile" appears only after a reviewed calibration; otherwise the request
    is refused with 409 (item 3).
  - All text is escaped by Jinja autoescape.
- Tests: `tests/test_case_crash_window.py` (4 new). No existing test or guard was changed.
- Checks run: ruff format and check clean; mypy strict clean (298 files); full app pytest **3335 passed**.
- **Not in the patch:**
  - The confirm button that pre-fills the calibration from a matched profile. The match is shown only.
  - An `alert_model` crash-time source in the UI. The form takes the officer's time; the worker accepts both.
  - Identity states drawn inside the replay canvas. They are shown in the tab panel.
  - Automatic lookup at upload. Lookup is a button.

## App side, completed (2026-12-04, owner decision)
The owner took over the app ticket. The remaining items are built in the working tree, not committed:
- **Calibration pre-fill from a known camera.** For a matched profile saved from a *reviewed* manual calibration,
  `camera_profile` lookup now also returns that calibration's points, found by its SHA-256 in the profile's source
  case. Nothing is offered if the file changed, is unreviewed or has a different size. "Use this camera's calibration"
  fills the form; the reviewer still checks the points and the camera review, then saves. Nothing is applied
  automatically.
- **Alert-model crash time.** When the case has the alert model's assessment with a contact citation, "Use the alert
  model's contact time" queues `crash_window` at the middle of that interval. The server takes the time from the stored
  assessment, never from the form, so the "alert model" label cannot be attached to a typed time.
- **Automatic camera lookup.** After tracking finishes, a lookup is queued when `INCIDENTDESK_AUTO_CAMERA_LOOKUP=1`. It
  is skipped, not an error, if the case is busy. `integration/launch_local.py` now sets the crash-window detector and
  tracker (P03-06d), the camera-profile folder and the automatic lookup; values already in the environment win.
- **Not done:** identity states drawn inside the replay canvas. They are shown in the reconstruction tab's panel and in
  the combined report.

## Combined report (owner request, 2026-12-04)
- Results are shown in two places only:
  - **Reconstruction tab:** the reconstruction model's own results (`case_reconstruction_results.html`).
  - **Combined report** (renamed from "Evidence report"): Gemini video analysis and reconstruction together.
- There is no separate video-analysis-only view. The links to recorded Gemini-only samples were removed from the case
  list; the pages still exist for import downloads.
- People's names are replaced by model names ("Gemini video analysis", "Reconstruction model") everywhere in the app.
- "Combined findings · best evidence for each question" (`case_brief._best_findings`) answers each question with the
  model that is stronger at it, under a fixed allocation, never a vote:

  | Question | Answered by |
  |---|---|
  | Contact | Gemini |
  | Contact time | the reconstruction (frame-exact) when the cross-check matches the same event, else Gemini |
  | Parties | Gemini, with tracks when mapped |
  | Paths and identity through the crash | Reconstruction |
  | Driver actions and road controls | Gemini |
  | Fault | rule engine on Gemini facts only |
  | Speed | never derived |

  The other model is always shown as the cross-check, and differences are highlighted.
- Tests: `tests/test_case_combined_findings.py` (8) and `tests/test_case_crash_window.py` (now 7). Worker:
  `integration/test_case_pipeline_p06.py` (now 9).

## Automatic calibration on long recordings (2026-12-05)

`camera_profile` gains a third action, `auto_calibrate` (parameters: `camera_label`, `reviewer`). It runs the validated
P05-02b method (`src/minivision_reconstruct/auto_calibration.py`, equal to the evaluated script) on the first 15 minutes
of the case video at 12.5 fps with the validated YOLOv8n weights (SHA-256 checked). It refuses recordings shorter than
15 minutes. A found geometry is saved as an **unreviewed** camera profile with `source="auto_relative"` and
`metric_claims_permitted=False`. It is never applied: later uploads from the same view are offered it through
`lookup`. The answer is stored under `analysis/auto-calibration/auto-<operation>/result.json`, so a repeat returns
the same result. The app shows the button only for cases of 15 minutes or more. Validated on straight highway views
(Brno 16 of 18); not on intersections (CityFlow 3 of 8).

The other Phase 5 item, automatic fallback to image coordinates, did **not** pass its declared check (P05-07, 39.5%
of unreliable calibrations caught against 85% required), so the build is unchanged.

## 4. `crash_alert`: scan the whole clip for a possible collision (P04-08, 2026-12-06)
The adopted P04-08 alert model (A6) plus its track-evidence verifier, run on the whole uploaded clip. Results:
`outputs/accuracy-improvement/phase-4-008/RESULTS.md` (1.44 false alerts per camera-hour on 21.46 h of fresh highway
traffic; dev 29 on time, 7 early, 4 missed).

**Request parameters:** none. The configuration is fixed on the server; nothing from the form reaches the worker.

**Response:**
```json
{"crash_alert_run": "crash-alert-<operation hex>", "producer": "crash-alert-p04-08", "covered_seconds": [0.0, s],
 "windows": n, "stage1_candidates": n,
 "proposals": [{proposal_id, event_type: "collision_candidate", review_status: "proposal", source_time_seconds,
                source_frame, hot_box, verifier_probability}]}
```
The run folder `analysis/crash_alert/<run>/` keeps `windows.jsonl` (every window score and crop), `candidates.json`
(every stage-1 candidate with its 22 features, probability and decision), `proposals.json` and `run_manifest.json`
(hashes of all three plus the configuration hash). A replay of the same operation returns the stored answer after
checking every hash; an altered file or a changed configuration is refused.

**Server configuration:** `INCIDENTDESK_CRASH_ALERT_CONFIG` = `configs/crash_alert_p04_08.json`.
`integration/launch_local.py` sets it. Each model file is checked by SHA-256 before use. Unset means the operation is
refused as "not configured".

**Meaning:** a proposal is a possible collision for officer review. It is never a finding, never fault and never a
confirmed crash. No proposal means only that nothing was proposed in the covered seconds.

**Processing time:** about 1–2 minutes for a short clip on Apple MPS. Tracking runs only around stage-1 candidates
(4 s before to 5 s after each one, YOLOv8x at 1280 px).

**Checks:**
- Decision parity with the evaluated research run, `phase-4-008/integration/decision-parity.json`. The product
  functions were run on the research crop scores and tracks. All 21 Brno views gave identical stage-1 candidates and
  the same 31 confirmed alerts; all 40 dev clips gave the same first alert; all 22 features were identical (largest
  difference 0.0).
- Tests: `tests/test_crash_alert.py` (configuration, windows, crops, stage 1, track features against research
  features, verifier, proposals) and `integration/test_case_pipeline_p06.py::test_crash_alert_scan_writes_proposals_only_and_replays_idempotently`
  (real models, staged clip, idempotent replay, wrong hash and altered output refused).

**App side (done):**
- The `crash_alert` job operation and migration `0028_case_crash_alert` (up/down).
- `PipelineResult.crash_alert`.
- `POST /cases/{id}/crash-alert`. It keeps the case's stage, like the other add-on operations.
- A "Scan the clip for a crash" panel on the Reconstruction tab. Each proposal shows its source time and frame, with a
  link to open that frame.
- The scan's summary in the reconstruction results.
- In the combined report, under "Did a collision happen?", the scan is part of the reconstruction model's cross-check:
  - With no video analysis, a proposal makes the answer "Possible contact proposed · needs the video analysis",
    citing the proposal's source frame.
  - When the video analysis reports no collision, the row is marked "differ".
  - When the video analysis reports contact, it stays the owner of the question.
- Tests: `apps/incidentdesk/tests/test_case_crash_alert.py`.

## 5. Crash-window identity in the replay camera view (2026-12-06)

The replay now draws the crash-window identity states (P03-06b/c) over the camera evidence, inside the crash window only.

- **Worker:** `GET /cases/{case}/replay/{run}/crash-identity.json?crash_window_run=crash-window-<32 hex>` (`integration/tools_worker/replay.py`, `crash_identity`). It checks the run manifest (kind, case, run ID) and the SHA-256 of `tracks.jsonl` and `identity.json`, then returns state, boxes and estimates for every identity that is kept, re-linked, estimated or uncertain. Identities outside the impact are left out. Without `crash_window_run` it returns `{"available": false}`.
- **App:** `crash-identity.json` is on the replay allowlist. The run comes from `case.result.crash_window.crash_window_run`, never from the browser (`selected_revisions`).
- **Display:** colour per state, with labels like `C12 · kept`. Estimates and interpolated boxes are dashed, and estimates say "estimate, not observed". A banner marks before / impact frame / after and says that C-numbers are crash-window IDs, not replay track numbers.
- **Tests:** `integration/tools_worker/test_crash_identity.py` (3) and `apps/incidentdesk/tests/test_case_replay_crash_identity.py` (2).
