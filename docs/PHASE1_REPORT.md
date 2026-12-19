# Phase 1 report - live strategic reconnaissance

Date: 2026-12-16
Scope: Phase 1 only. No Phase 2 work started. No model was downloaded or called.
Reference: `docs/LIVE_RECON_v1.md` (sections 4, 5, 8, 9).
Prerequisite: Phase 0, 307/307 checks (see `docs/PHASE0_REPORT.md`).

## 1. Result summary

- The recording system now runs as a live observation loop:
  Start / Pause / Resume / Stop, one worker, one waiting frame.
- High-confidence OCR readings are stored automatically as **provisional**
  intelligence. They are never marked human-confirmed.
- A new reading that disagrees with confirmed or manually approved
  intelligence opens a **conflict** for review. The confirmed row is not changed.
- Each provisional record keeps its screenshot, frame time, session, reader,
  panel crop box and confidence.
- Every analysed screen is logged, including unsupported screens.
- All 485 automated checks pass (307 existing + 178 new live checks).
- No vision call was made. `lwc/live.py` does not import the model client.

## 2. Files created and modified

New:
- `lwc/live.py` - `LatestQueue`, `LiveRecon`, `replay_frames`.
- `tests/test_live.py` - 178 checks.
- `docs/PHASE1_REPORT.md` - this report.

Modified:
- `lwc/db.py` - schema version 4. Adds `status`, `method`, `provenance` to
  `intel_record`; new `intel_conflict` and `live_screen_log` tables; additive
  migration for old databases.
- `lwc/intel.py` - status constants, `display_status`, `add_live`, `log_screen`,
  `screen_log`, `screen_summary`, `conflicts`, `open_conflict_count`,
  `provisional_count`, `resolve_conflict`. `add` now stores status, method and
  provenance.
- `lwc/recorder.py` - `on_change` callback, `pause()`, `resume()`,
  automatic pause when the selected window is minimised, status fields.
- `lwc/capture.py` - `is_minimized(window)` (read-only window state check).
- `lwc/config.py` - five live settings:
  `live_capture_interval_s = 1.0`, `live_settle_seconds = 1.2`,
  `live_min_confidence = 0.65`, `live_auto_pause_minimized = True`,
  `live_max_review_items = 50`.
- `lwc/ui/intel_center.py` - live strip and controls, review/conflict dialogs,
  campaign view uses `intel.display_status`, live shutdown on close.
- `lwc/ui/app.py` - stops live reconnaissance before closing the window.
- `run_tests.py` - includes `tests/test_live.py`.
- `scripts/m1_gui_check.py` - checks the live buttons, live status text and
  vision-off text.
- `docs/LIVE_RECON_v1.md` - Phase 1 status note.

No new dependency. Tesseract, Pillow, Tk and SQLite are the same.

## 3. Architecture changes

```
Recorder capture thread (read-only PrintWindow, every interval)
  -> dHash duplicate reject (existing)
  -> changed frame saved to recordings/<session>/frame-NNNN.jpg
  -> on_change(frame) -> LatestQueue (size 1)
Live worker (one thread, CPU only)
  -> settle wait: read only after the view is quiet for settle_seconds
     (a newer frame replaces the waiting frame and restarts the wait)
  -> collect.read_screen (panel-first OCR, existing Phase 0 reader)
  -> collect.records_from (supported screens only)
  -> split by confidence
       high  -> intel.add_live (provisional, conflict check, provenance)
       low   -> review list, nothing stored
  -> intel.log_screen (every screen, including unsupported ones)
  -> on_event -> Tk queue -> live status strip (UI thread only)
```

- One worker thread for all OCR work. No second OCR job runs in parallel.
- The queue holds at most one waiting frame. A fast scroll replaces old waiting
  frames instead of building a backlog.
- While the game window is minimised, the recorder captures nothing and the
  worker skips queued frames. Status shows "Paused (game minimized)".
- While the user pauses, the queue is cleared and no capture or OCR runs.
- No vision call exists in this path. "AI vision: off (manual only)" is shown.

## 4. New features

### Live observation
- `Start live`, `Pause`, `Resume`, `Stop live` in the Intelligence Center.
- Adjustable capture interval (0.5 to 10 s) in the live strip.
- Change detection and duplicate-frame rejection reuse the existing `dHash`.
- Unstable frames during scrolling or animations are skipped by the settle wait.
- `Stop live` keeps the session, its frames, its screen log and provisional
  records. The existing manual recording and M1 functions are unchanged.

### Provisional intelligence and statuses
- Six statuses exist in `intel.STATUSES`: `confirmed`, `provisional`,
  `estimated`, `hypothesis`, `stale`, `unknown`.
- Automatic live writes are always `provisional` with `confirmed = 0` and
  `evidence_class = 'observed'`.
- Manual adds without a confirmation flag are `estimated`. Explicitly confirmed
  rows are `confirmed`. Low-confidence manual rows are `hypothesis`. Stale rows
  display as `stale`. A row without a known status displays as `unknown`.
- Repeated equal readings refresh the provisional row; they do not duplicate it
  and do not raise it to confirmed.
- Changed readings replace only provisional rows (old row is kept and marked
  stale). Confirmed and manually approved rows are never changed; a conflict is
  opened instead.
- Conflict review: `Review conflicts (N)` opens a list with both values. The user
  chooses `Accept new value` or `Keep confirmed`. Accepting stores the new value
  as human-confirmed (`manual`) and marks the old row stale.
- `Screens for review (N)` lists unreadable panels, low-confidence readings and
  reader errors from the current session.

### Provenance
Each live record stores:
- `source`: the screenshot path (inside the recording session).
- `observed_at`: UTC time of the reading.
- `method`: reader name, for example `panel OCR`.
- `provenance` JSON: session, frame number, frame offset, observed_at,
  screenshot, reader, screen, panel_title, panel_box, change_box,
  reader_confidence, method.

### Campaign awareness
- Province Administration tables are parsed with the existing Phase 0 reader and
  stored as provisional `province/morale` and `production/per hour` records.
- Unsupported screens (stock market, armies in this phase, map without a readable
  label, espionage frames with no parsed report) are classified, counted and
  logged in `live_screen_log` with a note. They produce no invented records.
- Map label-only readings (confidence 0.4) are below the live confidence limit, so
  they are logged as low confidence and not stored. This avoids saving OCR noise.

### Data safety
- `add_live` runs in one SQLite transaction per frame. Conflict detection,
  staleness and inserts are in that same transaction.
- `resolve_conflict` is one transaction. A resolved conflict cannot be resolved
  again.
- The database has a unique row per (campaign, kind, subject, attribute, value).
  An open conflict is unique per confirmed row and new value.
- A reader crash is caught per frame, logged, counted and shown for review. The
  worker stays alive and reads the next frame.
- `db.init_db` migrates old databases by adding columns and tables. Existing rows
  are kept unchanged; their value and confirmed flag stay as they were.
- Phase 0 retention tests still pass. A session referenced by a confirmed live
  record (for example after accepting a conflict) is protected from cleanup.

## 5. Test results

`python run_tests.py` with temporary data and evidence folders:

| File | Checks |
|---|---|
| tests/test_engine.py | 12/12 |
| tests/test_parsing.py | 5/5 |
| tests/test_capture.py | 5/5 |
| tests/test_intel.py | 72/72 |
| tests/test_app_quality.py | 14/14 |
| tests/test_app_intel.py | 13/13 |
| tests/test_m1.py | 99/99 |
| tests/test_phase0.py | 87/87 |
| tests/test_live.py | 178/178 |
| **Total** | **485/485** |

`tests/test_live.py` covers:
- Latest-only queue: size 1, drops replaced frames, settle supersede, close/stop.
- Recorder dedupe and on-change callback.
- Live lifecycle: start, double start refused, one worker thread, pause stops
  analysis, resume restarts it, stop joins the worker, session index written.
- Automatic pause when minimised, and capture resume when visible again.
- Provisional records: high-confidence stored, low confidence not stored, review
  item created, unreadable table stored as nothing, unsupported screen logged,
  no duplicates on repeat, provenance fields complete.
- Conflict detection: confirmed and manual rows protected, old provisional row
  stale, both values kept, duplicate conflict avoided, keep/accept resolution,
  accepted value confirmed manually with provenance.
- Campaign isolation across campaigns and across database files.
- Crash recovery: reader exception handled, database intact, worker continues;
  quick stop during settle; restart keeps conflicts and avoids duplicates.
- Model-free operation: vision and Ollama entry points raise if called; live
  module has no model client import; snapshot says vision is off.
- Resource management: defaults and round-trip, interval clamp, review list
  bound, screen log limit, retention protection with confirmed provenance.
- Old-database migration keeps existing rows.
- Live UI strip: buttons, counters, state changes, overflow check.
- Real screenshot replay: all 11 frames with the real OCR reader.

## 6. Real screenshot replay results

The 11 frames of `20261216-105929` ran through `live.replay_frames` (same code
path as a live frame, without capture or waiting). Temporary database; the
frames are not labelled as verified ground truth.

| Frame | Screen | Live status | Records read | Stored | Time |
|---|---|---|---|---|---|
| 1 | strategic_map | no_records | 0 | 0 | 1.49 s |
| 2 | espionage | no_records | 0 | 0 | 0.83 s |
| 3 | province_admin | stored | 20 | 20 provisional | 2.26 s |
| 4 | strategic_map | no_records | 0 | 0 | 1.31 s |
| 5 | army_info | no_records | 0 | 0 | 1.18 s |
| 6 | army_info | no_records | 0 | 0 | 1.86 s |
| 7 | army_info | no_records | 0 | 0 | 1.81 s |
| 8 | strategic_map | low_confidence | 1 map label | 0 (below 0.65) | 1.29 s |
| 9 | stock_market | no_records | 0 | 0 | 1.11 s |
| 10 | stock_market | no_records | 0 | 0 | 0.96 s |
| 11 | strategic_map | no_records | 0 | 0 | 1.43 s |

- Provisional records: 20 (10 provinces x morale and production). Confirmed: 0.
- Conflicts: 0. Review items: 0. Vision calls: 0.
- All 11 screens logged in `live_screen_log`.
- Second replay of the same frames: 0 added, 20 matched, still 20 rows.
- Screens without a live parser (armies, stock market, espionage reports,
  resources, diplomacy) are logged for later work and produce no records.

## 7. Performance measurements

- Replay of 11 real frames through the live path: 15.61 s total
  (0.83 to 2.26 s per frame, average 1.42 s), one worker. The OCR child process
  time is included in wall time; the Python process used 1.44 s CPU.
- Real capture test on the app's own window (the game was not running):
  7.88 s wall, 7 changed frames saved, 5 frames analysed, 1 waiting frame
  replaced, queue depth never above 1, 0 errors, 2.30 s Python CPU
  (about 29% of one core including Tk redraws during the test).
  Session folder had frame-0001..0007.jpg and index.json.
- Idle between changes: capture thread does one capture, one 64-bit hash and one
  skip per interval; the worker sleeps on the queue.
- Vision model: not loaded, not called. GPU memory in the GUI check was
  1748 MB before and 1824 MB after (desktop background; the live strip makes no
  GPU call).

## 8. GUI verification

`scripts/m1_gui_check.py` on the real app window (1396 x 959), temporary data:
- All 23 buttons present, including `Start live`, `Pause`, `Resume`, `Stop live`,
  `Review conflicts (0)` and `Screens for review (0)`.
- Live strip shows:
  `Off | Screen: - | Provisional: 0 | Conflicts: 0 | Review: 0 | Last read: - | AI vision: off (manual only)`
  and a second line with last observation, session, frames seen, analysed,
  dropped.
- Right panel height 619 px; review status bottom at 619 px (no overflow).
  Raw text box stays 56 px. Cleanup preview and M1 report still open.
- Screenshot reviewed: `C:/Users/<user>/AppData/Local/Temp/lwc_phase1_gui.png`.
  The live strip sits between the manual recording controls and the tabs; the
  buttons and both status lines are readable and not clipped.
- The conflict and review dialogs were not opened in the GUI check. Their data
  paths are covered by tests, but the dialogs themselves need a visual check.

## 9. Known limitations

- Live capture was verified on the app's own window, not during a real Call of
  War session. Start it in gameplay and check the counters on the first run.
- Only Province Administration gives stored records in Phase 1. Armies, resources,
  buildings, diplomacy, espionage reports and map labels have no reliable live
  parser yet; they are classified and logged, not stored. So the assistant does
  not yet learn armies, owners or diplomacy from live frames.
- Province OCR limits from Phase 0 remain: Kansas City row missed, Gary value
  `118` read as `18`, Bloomington third production value missed. These values
  would be stored as provisional and stay unverified until a person checks them.
- Map label-only readings are below the confidence limit, so a map frame stores
  no province. Frame 8's label is logged but not stored.
- Live espionage reads single frames; cross-frame report merging and the current
  parser gap stay for later.
- Per-type freshness (army minutes, province hours) is not implemented yet.
  `stale` appears when a row is replaced or marked old with the existing tool.
- The review list is in memory for the current session and bounded to 50 items.
  The screen log and conflicts are in the database and survive restarts.
- A live session saves every changed frame (existing recorder limit: 300 frames
  or 350 MB per session). Use `Clean up recordings`; confirmed sessions are
  protected.
- The Tk teardown message in tests is still present and harmless.

## 10. How to use live reconnaissance during gameplay

1. Start Local War Cabinet and open the **Intelligence Center** tab.
2. In **Window**, select your Call of War window (press **Refresh list** if it is
   missing). Make sure the campaign shown is the one you play.
3. Set the live interval (default 1.0 s). A longer interval uses less CPU.
4. Press **Start live**. The status line changes to **Observing**.
5. Play normally. Open Province Administration now and then. When a settled
   table is read, **Provisional** goes up and **Last observation** shows the time
   and count. Keep the game window visible; if you minimise it, live reading
   pauses and the status says **Paused (game minimized)**.
6. If **Conflicts** is above 0, press **Review conflicts (N)**. Select a row,
   compare the confirmed value with the new reading, then press **Accept new
   value** or **Keep confirmed**. Only this choice can confirm a new value.
7. If **Review** is above 0, press **Screens for review (N)** to see unreadable
   panels, low-confidence readings or reader errors with their screenshot paths.
8. Use **Pause** and **Resume** at any time. **Stop live** ends the session and
   keeps its frames, screen log, provisional records and conflicts.
9. The existing manual flow still works: **Start Intelligence Recording**,
   **Stop & Analyze**, **Pending review**, **Approve and save**, **Read with AI**
   (manual only), **M1 accuracy report** and **Clean up recordings**.
