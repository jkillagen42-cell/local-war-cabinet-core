# Phase 0 report - real-screenshot defects fixed

Date: 2026-12-16
Scope: Phase 0 only. No Phase 1 live observation code. No model downloaded or called.
Reference: `docs/LIVE_RECON_v1.md`.

## Result summary

- 11 of 11 frames from recording `20261216-105929` are now classified correctly
  (before: 1 of 11 correct, 5 unknown, 4 panels called `strategic_map`).
- Frame 3 (Province Administration) now gives 10 real province rows and 20
  records (10 morale, 10 production). Before: 13 records, almost all false
  ("Abledorf Linkier", "TRATION", "PROVINCES", "on the map").
- No frame now turns interface text into intelligence.
- Total read time for the 11 frames: 65.55 s before, 16.62 s after (median per
  frame 5.79 s before, 1.44 s after).
- All 307 automated checks pass (220 before + 87 new Phase 0 checks).
- No vision model call was made. No new dependency was added.

## Before and after on the 11 real frames

| Frame | Real screen | Before: class / records | After: class / records | After time |
|---|---|---|---|---|
| 1 | Map | unknown / 0 | strategic_map / 0 | 1.49 s |
| 2 | Espionage HQ + Reports | strategic_map / 6 false map provinces | espionage / 0 | 0.85 s |
| 3 | Province Administration | province_admin / 13 false records | province_admin / 20 records (10 rows) | 2.26 s |
| 4 | Map | unknown / 0 | strategic_map / 0 | 1.37 s |
| 5 | Map + Armies | strategic_map / 6 false | army_info / 0 | 1.24 s |
| 6 | Map + Armies (scrolled) | strategic_map / 15 false | army_info / 0 | 2.05 s |
| 7 | Map + Armies (scrolled) | strategic_map / 20 false | army_info / 0 | 2.21 s |
| 8 | Map (Espionage hover) | unknown / 0 | strategic_map / 1 map label | 1.44 s |
| 9 | Stock Market, All Offers | strategic_map / 1 false | stock_market / 0 | 1.16 s |
| 10 | Stock Market, My Trades | unknown / 0 | stock_market / 0 | 1.07 s |
| 11 | Map | unknown / 0 | strategic_map / 0 | 1.48 s |

Frame 8's single record is `province / MINNEAPOLIS / seen / on the map`, which is
a real map label read by the map reader, at confidence 0.4. Map frames 1, 4 and
11 produced no labels this pass.

### Province Administration rows read on frame 3

| Province | Morale | Production per hour (read) | Note |
|---|---|---|---|
| Bloomington | 68% | 1,134, 1,134 | third number `+113` read as `n3`, omitted |
| Champaign | 74% | 5,412, 5,412, 481 | |
| Chicago | 80% | 5,721, 5,721, 508 | |
| Des Moines | 63% | 1,615, 1,615, 107 | |
| Gary | 72% | 1,180, 1,180, 18 | third value likely 118 (OCR read 18) |
| Jefferson City | 41% | 825, 825, 82 | |
| Jonesboro | 50% | 1,044, 1,044, 92 | |
| Milwaukee | 64% | 1,088, 1,088, 108 | |
| Peoria | 76% | 6,251, 6,251, 490 | |
| Rockford (IL) | 74% | 5,412, 5,412, 481 | split `+5.` + `412` joined correctly |

Kansas City (row 8 on screen) was not read in this pass and was skipped, not
invented.

## Files changed

New:
- `lwc/panel.py` - bright-panel finder, title strip OCR, word boxes, morale column
  strip, row/column Province Administration parser with unreadable result.
- `lwc/retention.py` - cleanup preview, protection rules, safe apply.
- `scripts/import_session_evidence.py` - imports a recording as unverified M1 drafts.
- `scripts/cleanup_recordings.py` - preview by default; deletes only with `--apply --yes`.
- `tests/test_phase0.py` - 87 checks.
- `tests/fixtures/real_20261216/` - byte copies of the 11 original frames + index.
- `evidence/m1/cases/...` - 11 unverified draft M1 cases (baseline reader output).
- `evidence/m1/README.md` - notes on those drafts.
- `docs/PHASE0_REPORT.md` - this report.

Modified:
- `lwc/classify.py` - panel titles win; new `stock_market` type; map HUD rule;
  panel title recorded in the decision.
- `lwc/collect.py` - panel-first `read_screen`, single-pass map OCR, no map
  fallback for panel screens, explicit unreadable result, shorter status line.
- `lwc/ocr.py` - added `word_boxes` and `read_text` (single Tesseract pass).
- `lwc/intel.py` - a record's own `source` path is stored when the caller does
  not pass a separate source (provenance for future approvals).
- `lwc/config.py` - `recording_keep_days = 7`, `recording_keep_mb = 500`.
- `lwc/ui/intel_center.py` - fixed-height raw OCR text box, one-line review
  status, "Clean up recordings" preview button.
- `run_tests.py` - includes `tests/test_phase0.py`.
- `scripts/m1_gui_check.py` - checks overflow, raw box, cleanup preview.

## How the reader now works

1. Find the largest light panel with a coarse brightness scan (about 0.01 s).
2. Read the dark title strip above the panel (Province Administration, Armies).
3. Read the panel body with Tesseract word boxes (normal polarity, 2x).
   For Province Administration, also read the narrow morale column at 3x.
4. Classify with panel titles first. A panel frame can never become
   `strategic_map`; if the panel type is unclear it becomes `unknown`.
5. Rebuild Province Administration rows by column position. Reject header/tab
   words, the player name, heading fragments and words with digits. Merge
   OCR-split numbers. Require at least two rows with a name and a value, or
   return `unreadable` and save nothing.
6. Frames with no panel use one full-frame OCR pass (polarity by brightness)
   and classify from the resource HUD / map words.
7. Vision stays manual: only the existing "Read with AI" button calls the
   local vision model. Nothing calls it automatically.

## UI verification

`scripts/m1_gui_check.py` on the real app window (1396 x 959):
- All 17 buttons present, including "Clean up recordings".
- Long raw OCR text: review status stays one line
  (`Province Administration: 1 record(s) - 10 row(s) read`), bottom at y=701
  inside the right panel height 701; raw text box height 56 px with scrollbar.
- Cleanup preview window opens from the button; read-only, shows thresholds and
  protected sessions (temp folder empty in the check).
- M1 report window still opens and says no confirmed test cases.
- Screenshot reviewed: `C:/Users/<user>/AppData/Local/Temp/lwc_phase0_gui.png`.
- GPU memory ~1123 MB before / ~1139 MB after (desktop baseline); no model loaded.
  The ~16 MB change is normal desktop noise, not this app; Ollama was not called.

## Cleanup preview on the real recordings folder (read only)

- Limits: 7 days, 500 MB. Total 3.00 MB. Candidates now: 0.
- `20261216-105929` is protected by the 11 M1 evidence cases that reference it.
- `20261213-155031` is kept because it is recent (2.8 days).
- Nothing was deleted.

## Evidence and existing data impact

- `evidence/m1/`: 11 new cases, all `draft`, `confirmed: false`, every record
  `verified: false`. They hold the baseline reader output at import time and are
  skipped by M1 scoring. They are not ground truth.
- All 11 stored images are byte-identical to the original frames.
- Original session `20261216-105929` still has its 11 frames in the user folder.
- User campaign database: 0 `intel_record` rows before and after. No campaign
  intelligence was added, changed or deleted.
- The `intel.add` source fallback changes only new inserts. Existing rows were
  not migrated.

## Remaining weaknesses

- Province table OCR is improved but not perfect: Kansas City row missed this
  pass; Bloomington `+113` missed; Gary `118` read as `18`. Values remain
  unverified and need human review before confirmation.
- Column bands are tuned on a 1908 x 951 game window. Other window sizes and UI
  scales need checking.
- Armies and Stock Market panels are classified correctly but have no row
  parser yet, so they return 0 records. Stock Market support is kept and
  recognised.
- Espionage frame 2 now reads clean text but the existing parser finds 0
  reports (wording "Decreased morale by 20" is not matched). No false records.
- Map labels are still mostly unread (1 label in 4 map frames). No false names.
- Title strip OCR is reliable for Province Administration and Armies, not for
  Reports / Stock Market (those are classified from body text).
- Province read takes about 1.6-2.3 s (title + body + morale strip). Acceptable
  now; live pipeline timing belongs to Phase 1.
- Tk teardown message in tests is still present and harmless.
