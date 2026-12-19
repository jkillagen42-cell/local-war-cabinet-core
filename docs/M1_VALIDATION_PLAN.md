# Milestone 1 — Real-Game Screenshot Validation Plan

**Version:** 1.0
**Date:** 2026-12-16
**Status:** Plan only. No code changed yet. No dependencies added.

---

## 1. Goal

Find out how well the current screenshot tools work on the real Call of War game.

We want to know:

1. Does the classifier name each screen correctly?
2. Does each parser read the real table or report correctly?
3. Does any tool invent a value that is not on screen?
4. How long does one screen take?

The result is a small set of real screenshots with known correct values, and a score report.

---

## 2. What was inspected

| File | What it does now | Use for M1 |
| --- | --- | --- |
| `lwc/capture.py` | Lists windows, captures one window with `PrintWindow`, makes a change box. | Capture source. Reuse as is. |
| `lwc/recorder.py` | Takes a picture every N seconds, keeps changed frames as JPEG, skips duplicates, writes `index.json`. | Main collection tool. Reuse as is. |
| `lwc/ui/intel_center.py` | Recording, upload, paste, single capture, pending review, edit value, approve, campaign view. | Main user workflow. Reuse as is. |
| `lwc/classify.py` | Names the screen from OCR words. A filename that contains the screen key (for example `province_admin`) adds a strong hint. | Measure accuracy. Reuse. |
| `lwc/collect.py` | `read_screen` (OCR + classify), `records_from` (parsers to records), `vision_records` (AI to records), `reconstruct_espionage_items`. | Scoring entry point. Reuse. |
| `lwc/reports.py` | `parse_province_admin`, `parse_espionage`, `reconstruct_espionage`, `merge_reports`, `report_records`, `province_records`. | Subject under test. Reuse. |
| `lwc/mapread.py` | Finds province names and morale from map OCR, then `province_records`. | Subject under test. Reuse. |
| `lwc/vision.py`, `lwc/collect.py::vision_records` | Reads province panel, army panel, battle report, diplomacy, stockpiles. | Subject under test for non-table screens. |
| `lwc/intel.py` | Store with history and staleness. | Not changed for M1. Test cases must not go into the user's campaign database. |
| `scripts/analyse_saved.py` | Analyses one saved image with OCR + vision and prints JSON. | Reference only. It always calls the model and writes to a temp path. |
| `scripts/intel_demo.py`, `scripts/recording_check.py` | Drive the real app with a real screenshot or a live window. | Reference for an automated capture run. |
| `tests/test_intel.py` | 72 checks, parser tests use made-up layout text. | Shows expected record shapes. Real screenshots are needed next. |

Existing features that already collect screenshots without any new code:

* **Intelligence Recording** (Intel Center tab): records changed frames to
  `%LOCALAPPDATA%\LocalWarCabinet\recordings\<session>\frame-NNNN.jpg` with `index.json`.
* **Capture current screen**: saves one PNG to `...\captures\` and reads it.
* **Upload / paste / drag-and-drop**: for images copied by other means, for example the
  game's own screenshot key or Windows `Win+PrtScn`.

---

## 3. Screenshots needed

Aim for the smallest set that can test every parser. Ten to twelve screenshots cover it.

| # | Screen | Priority | What to show | What it tests |
| --- | --- | --- | --- | --- |
| 1 | Province Administration, top | Must | Table title plus first rows with name, morale %, production numbers | `classify`, `parse_province_admin`, `province_records` |
| 2 | Province Administration, after one scroll | Must | Other province rows | Row reading on new rows; no duplicate noise from header |
| 3 | Espionage reports, first view | Must | Report list with dates and country/province names | `classify`, `parse_espionage` |
| 4 | Espionage reports, after one or two scrolls | Must | Some old reports still visible, some new, one cut at the panel edge | `reconstruct_espionage`, `merge_reports`, incomplete-report handling |
| 5 | Strategic map, default zoom, province selected | Must | Map labels plus the bottom province panel | `classify`, `mapread.find_provinces`, `mapread.province_records` |
| 6 | Province panel (selected province) | Must | Full bottom panel: name, morale, owner, relation, resources | `classify`, vision path, `vision_records` |
| 7 | Own army or province army panel | Must | Unit names, counts, levels, HP if shown | Vision army reading |
| 8 | Battle or combat report | Should | Losses, survivors, outcome, round count if shown | `classify`, vision path; later combat validation |
| 9 | Diplomacy or coalition screen | Should | Nation list with relations | `classify`, vision diplomacy reading |
| 10 | Resource overview or any screen with the top resource bar | Should | Top bar stockpiles visible | Vision stockpile reading |
| 11 | Any map view without the province panel | Optional | Clean map | Check that vision returns null resources and no invented provinces |
| 12 | Research / production / construction screen | Optional | One each if quick | Classifier only |

Rules for the set:

* Use the same window for all screenshots if possible. Record its size.
* Do not crop or edit screenshots by hand, except where the test says so.
* If a value is not visible in the screenshot, it is not expected. Cut-off rows are expected
  to be incomplete, not complete.
* One good screenshot per row is enough for M1. More are welcome.

---

## 4. Which tool is tested by each screen

| Screen | Cheap path (no model) | AI path (opt-in) |
| --- | --- | --- |
| Province Administration | OCR -> classifier -> `parse_province_admin` -> records | Not needed if OCR works |
| Espionage | OCR -> classifier -> multi-frame reconstruction -> records | Not needed |
| Strategic map | OCR -> classifier -> `mapread` -> records | Vision failed on the full map before; keep out of M1 |
| Province panel | OCR -> classifier | Vision -> `collect.vision_records` |
| Army panel | OCR -> classifier | Vision -> `collect.vision_records` |
| Battle report | OCR -> classifier | Vision -> `collect.vision_records` |
| Diplomacy / coalition | OCR -> classifier | Vision -> `collect.vision_records` |
| Resource bar | OCR -> classifier | Vision -> `collect.vision_records` |
| All screens | Classifier accuracy on every image | - |

M1 scores the cheap path for all images. The AI path is optional and scored only for the
screens marked for it, with one run per image and the model name recorded.

---

## 5. Simplest collection process

No code change is needed for steps 1 and 2.

### Step 1: Record (user, about 5–10 minutes)

1. Open Call of War in a window, not full screen.
2. Open Local War Cabinet and go to the **Intelligence Center** tab.
3. Choose the game window in the list. Set the interval to **1.0 s**.
4. Press **Start Intelligence Recording**.
5. In the game, open each screen in the table above. Wait about 2 seconds on each screen.
   Scroll the Province Administration list once. Scroll the Espionage list once or twice.
6. Press **Stop & Analyze**.

The recorder keeps only frames where the screen changed. The app then reads each frame with
OCR and shows the results in **Pending review**. Nothing is saved to the campaign until you
approve.

### Step 2: Review in the app (user, quick)

* Check that each pending item has the right screen name.
* Do not approve test items into the campaign database. M1 evidence is separate.
* If you want to record the evidence now without any new tool, keep the recording folder and
  note what each frame showed. The folder path is shown in the recording status line.

### Step 3: Turn pending items into test cases (small helper, after approval)

The cleanest design is one new button in the existing Pending review panel:

**"Save as test case"**

It does this:

1. Copies the screenshot to `evidence/m1/<case-id>/screen.jpg`.
2. Writes `expected.json` using the records already in the review list as a draft.
3. The user edits wrong values in the existing record tree (double-click, already built),
   adds missing rows if needed, and presses the button.
4. A screen type can be corrected in the same step if the classifier guessed wrong.

Why this way:

* It reuses the recorder, the classifier, the parsers, the review list and the edit dialog.
* The user only fixes mistakes instead of typing every value.
* The expected data has the same record shape as the parser output, so scoring is a simple
  comparison.

This button is new code. It is proposed for M1, not built yet.

---

## 6. Evidence folder format

Stored inside the project, local only, and excluded from any shared copy if needed.

```
evidence/m1/
  manifest.json              list of cases, game, screen size, date
  cases/
    20261216-001-province-admin-top/
      screen.jpg             untouched copy of the frame or screenshot
      expected.json          screen type and correct records
      notes.md               optional: what was visible, oddities
  reports/
    20261216-score.json      measured results for this set
    20261216-score.md        short readable summary
```

`expected.json` shape (same fields as `intel` records, trimmed):

```json
{
  "screen": "province_admin",
  "source": "recording 20261216-153000 frame 3",
  "owner": "",
  "records": [
    {"kind": "province", "subject": "Springfield", "attribute": "morale", "value": "63%"},
    {"kind": "production", "subject": "Springfield", "attribute": "per hour", "value": "4,308, 430"},
    {"kind": "building", "subject": "Springfield", "attribute": "seen", "value": "barracks"}
  ]
}
```

For espionage, one case holds the ordered list of frames and the expected merged report
records. For the map, expected records are the province names and any visible morale.

---

## 7. Accuracy measurement method

### 7.1 Unit of scoring

Score at the level of a **field claim**:
`(kind, subject, attribute) -> value`.

Examples:

* `province / Springfield / morale -> 63%`
* `province / Chicago / morale -> 79%`
* `espionage / Dartmouth / South Quebec -> building levels 1; morale changed by 10`
* `province / Cleveland / morale -> (seen on map, no morale)`

A claim is compared after simple normalisation:

* Subject: case-insensitive, trim spaces, single spaces only. Names are compared exactly after
  that. Near matches such as `PITTSB` vs `Pittsburgh` are reported as **name errors**, not as
  correct.
* Numbers: compare as numbers. `4,308` equals `4308`. `63%` equals `63`.
* Lists: compare as sets after normalisation.
* Missing `morale` in a map row is not an error if no morale is visible.

### 7.2 Metrics

| Metric | Formula | What it means |
| --- | --- | --- |
| Field recall | correct claims / expected claims | How much of the visible truth was read. |
| Field precision | correct claims / all claims output | How many output values were right. |
| Invented values | output claims not in expected and not visible on screen | Must be 0. This is the safety rule. |
| Name errors | right value, wrong or cut name | Shows OCR label damage separately. |
| Screen accuracy | correct screen names / images | Classifier result, with a confusion list. |
| Usable by luck | value correct after ignoring name | Shows whether value parsing is better than name reading. |
| Time per image | median seconds for OCR + read | Stability and speed. |

Report raw counts. With fewer than 10 items per screen, write "2 of 2", not "100%".

AI path is scored the same way, with the model name and image width recorded.

### 7.3 Pass levels for M1

M1 is a measurement, so these are targets, not gates that hide failures:

* Invented values: 0 for all parsed table screens.
* Classifier: correct on all must-have screens; list every confusion.
* Province Administration: morale recall 90% or better on visible rows; report every miss.
* Espionage: each unique report found at least once across the scroll frames; duplicates
  merged; edge-cut reports marked incomplete.
* Map: list which labels were read, cut or missed.
* Time: report median per screen type.

If a target is missed, the score report names the exact rows and shows the OCR text, so the
fix is clear.

---

## 8. What can be automated without controlling the game

| Work | Can automate? | How |
| --- | --- | --- |
| Capturing frames | Yes, already | `Recorder` takes pictures of the chosen window only. No input sent. |
| Skipping unchanged frames | Yes, already | dHash duplicate check. |
| Sorting frames by screen | Mostly | `classify.classify` names each frame; user confirms. |
| Draft expected values | Yes | Reuse parser output as the draft in "Save as test case". |
| Scoring each case | Yes | New `scripts/m1_score.py` calls the real functions and compares with `expected.json`. No GUI, no model for the cheap path. |
| Regression run | Yes | `run_tests.py` stays separate. `m1_score.py` runs on demand and writes a dated report. |
| Marking regions for vision | Partly | Use the changed box already stored in `index.json`. Full panel crop selection needs the panel box, which is not stored yet. |
| Reading values | Yes | Existing OCR, parsers, map reader, and opt-in vision. |
| Saying which screen to open next | Manual | The app has a guided list in Missing intelligence; it does not check the screen. |
| Knowing the ground truth | No | The user must confirm values. This is the main manual step and cannot be removed safely. |
| Saving screenshots with screen names | Yes | The classifier accepts a filename hint such as `province_admin`. The helper writes the correct case folder name. |

Automation limit: the app must never click, scroll or press keys in the game. Every screen
change stays a user action.

---

## 9. Reuse map and small new parts

Reuse without change:

* `capture.capture_window`, `recorder.Recorder` for collection.
* `collect.read_screen`, `classify.classify`, `reports.*`, `mapread.*`, `collect.records_from`
  for reading.
* `IntelCenter` pending list, preview, record tree and edit dialog for review.
* `collect.vision_records`, `vision.analyse` for the opt-in AI path.
* `reports.similarity` is not used for scoring because fuzzy matching can hide errors.

Small new parts proposed for M1 (not built yet):

1. `docs/M1_VALIDATION_PLAN.md` (this file) and `docs/STRATEGY_v2.md`.
2. A "Save as test case" action in the pending review panel. It copies the image and writes
   `expected.json` from the current records. It also needs a simple way to add a missing row
   and to set the screen type by hand.
3. `scripts/m1_score.py`. Reads every `evidence/m1/cases/*/expected.json`, runs the real
   functions with model calls off unless `--ai` is given, compares claims, and writes
   `evidence/m1/reports/<date>-score.json` and a short `.md`.
4. Optional later: a test in `run_tests.py` that runs `m1_score.py` when the evidence folder
   exists. If the folder is missing, the test is skipped with a clear message.

Not needed: a second database, a second classifier, a second parser, new libraries, new
models, or a separate labeling app.

Test data isolation: M1 cases never touch the user's campaign database. The scoring script
does not call `intel.add`. If the helper uses the app, it must not approve items.

---

## 10. User steps at a glance

1. Open Call of War and Local War Cabinet.
2. Intelligence Center -> select game window -> Start Intelligence Recording.
3. Open: Province Administration (scroll once), Espionage (scroll once or twice),
   Strategic map with a province selected, an army panel, a battle report, Diplomacy, and
   the resource bar.
4. Stop & Analyze.
5. After the helper is added: open each pending item, fix wrong values, press "Save as test
   case".
6. The score report shows accuracy, invented values and timing. We then fix the top errors
   in Milestone 2.

Until the helper exists, step 1–4 already works with the current app and gives the raw
screenshots in the recording folder.

---

## 11. Implementation status (2026-12-16)

Built:

* `lwc/evidence.py`: saves a case under `evidence/m1/cases/<case-id>/` with the untouched
  screenshot as `screen.<ext>` and `expected.json`.
* `lwc/m1score.py`: compares confirmed cases with the current readers, builds the report
  and writes `evidence/m1/reports/<date>-score.json` and `.md`.
* `scripts/m1_score.py`: command-line entry point. `--ai` is off by default; without it no
  Ollama call is made. Exit code 2 means there are no confirmed cases yet.
* Intelligence Center: **Save as test case** in the review panel and **M1 accuracy report**
  in the toolbar. No terminal is needed.
* `tests/test_m1.py`: 99 checks. Full suite: 220 checks.
* `scripts/m1_gui_check.py`: opens the real app window with temporary data, checks the
  Intelligence Center buttons, saves a window screenshot and exits.

Differences from the draft plan above:

* A case can hold one image or a related screenshot set. Espionage frames are combined
  automatically. Consecutive frames of the same screen type from one reading batch are
  grouped into one review item. The user can also select two or more same-type screens
  and press **Group selected**. No manual JSON edit is needed.
* Grouped items are saved through **Save as test case** like single screens. Every source
  image is copied unchanged, keeps its original file time, and its source name, frame
  number and capture time are stored in `expected.json` under `frames`.
* Cases are stored by screen type: `evidence/m1/cases/<screen>/<case-id>/`. Older flat
  case folders are still read.
* Identical screenshot bytes are skipped during one reading batch, so the same capture is
  not added twice. Recorder visual duplicates are still removed before reading.
* Draft and confirmed cases share the same folder. `status` is `draft` or `confirmed`.
  Every draft record has `verified: false`; every confirmed record has `verified: true`.
* `LWC_EVIDENCE_DIR` moves the evidence folder. Tests use it so no case is written into
  the project's real `evidence/m1` folder.
