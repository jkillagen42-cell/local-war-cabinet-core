# Local War Cabinet — Master Strategy, Version 2

**Version:** 2.0
**Date:** 2026-12-16
**Status:** Working strategy. Not yet implemented beyond what is marked as built.
**Relationship to other files:** This document adds the research findings and the revised roadmap.
It does not replace `README.md`, which stays the technical record of the current build.
No earlier planning document was found in this repository, so nothing was overwritten.

---

## 1. Purpose and hard rules

Local War Cabinet is a free, local, advisory-only advisor for Call of War and Supremacy 1914
on Windows.

It must always follow these rules:

1. Read only what is visible on screen.
2. Never click, scroll, send keys, submit orders, read game memory or change game files.
3. Never inject into the game or bypass anti-cheat.
4. Never send data off this computer. No cloud AI, no paid API, no telemetry.
5. Never invent a value. Unreadable information stays empty or unknown.
6. Let the user correct any value. Show sources, confidence and what is missing.
7. Every recommendation shows Priority, Observation, Recommendation, Reasoning, Confidence and
   Risks.
8. Combat outcomes include random chance (RNG) and are not shown as certain.
9. Do not claim real gameplay testing passed unless a real Call of War window was available
   and analysed.
10. Use free, local technology only. Reuse installed models unless a test proves a real gain.

---

## 2. Original goals (unchanged)

The long-term goal stays the same:

* **See:** capture and read the game screen with OCR, targeted crops and, where needed, a local
  vision model.
* **Remember:** keep a campaign memory of provinces, armies, resources, production, diplomacy,
  espionage reports and past observations, with timestamps and history.
* **Calculate:** use documented combat and economy rules, with no invented numbers.
* **Advise:** combine memory, calculations and rules into clear recommendations that explain
  why, and allow questions in plain language.
* **Stay safe:** advisory only, offline, private, and light on the GPU.

---

## 3. Current implementation

### 3.1 What exists on disk

About 9,800 lines of Python in 26 modules.

| Area | Main files | State |
| --- | --- | --- |
| Window capture | `lwc/capture.py` | Built. `PrintWindow` capture, window list, image fingerprint, change box. |
| OCR | `lwc/ocr.py` | Built. Tesseract with scored lines and number parsing. |
| Vision reading | `lwc/vision.py`, `lwc/ollama.py` | Built. Local Ollama, strict JSON schema, clamping, GPU unload. |
| Combat maths | `lwc/combat.py`, `lwc/rules.py` | Built. Cited formulas, top-10 rule, RNG, Monte Carlo. |
| Strategic engine | `lwc/analysis.py` | Built. Rule-based engine with priority, evidence, risk, confidence. |
| Campaign memory | `lwc/db.py`, `lwc/campaign.py`, `lwc/intel.py` | Built. SQLite, observations, history, staleness, campaigns. |
| Recording and uploads | `lwc/recorder.py`, `lwc/classify.py`, `lwc/ui/intel_center.py` | Built. Change detection, duplicate removal, review, approve. |
| Report parsers | `lwc/reports.py`, `lwc/mapread.py`, `lwc/collect.py` | Built. Tested on synthetic text only. |
| Advisor and chat | `lwc/advisor.py` | Built. Campaign-wide advice, record retrieval, chat prompt. |
| Interface | `lwc/ui/app.py`, `lwc/ui/intel_center.py`, `lwc/ui/overlay.py` | Built. Dashboard, tabs, overlay, drag-and-drop. |
| Rulesets | `lwc/data/cow_rules.json`, `lwc/data/s1914_rules.json` | Call of War: 169 unit rows, 16 buildings. Supremacy 1914: partial. |
| Tests | `tests/` (6 files), `run_tests.py` | 121 checks. |

### 3.2 Verified on 2026-12-16

* `python run_tests.py` with a temporary data folder: **121/121 checks passed**
  (engine 12, parsing 5, capture 5, intel 72, app quality 14, app intel 13).
* GPU present: NVIDIA GeForce RTX 3060 Ti, 8192 MiB, about 1.3 GB in use at check time.
* Source files and test files exist and match the inventory above.

### 3.3 Reported earlier, not re-measured on 2026-12-16

These numbers come from the 2026-12-13 session. They are measurements, but they are not
current proof.

| Claim | Reported value |
| --- | --- |
| Warm vision call on a province panel | 7.7–8.5 s |
| Vision latency improvement | 76.9 s -> 7.5 s (4096 context, 10.3x) |
| VRAM use after the fix | 5.51 GB -> 3.57 GB |
| Cached analysis of an unchanged screen | 25.7 s first read -> 0.31 s |
| Recording, 8 s on a static window | 10 captures, 1 frame kept, 9 skipped, 82 KB, no model calls |
| Stop and read one frame | 4.6 s |
| OCR of a real 2560x1411 map | 10.4–16 s |

Ollama was not answering on 2026-12-16, so no model call was repeated. The installed model
list could not be re-read. `README.md` section 2 lists the models found on 2026-12-13:
`qwen3-vl:4b-instruct`, `qwen3-vl:8b-instruct`, `qwen3.5:4b`, `openclaw-dev-qwen:16k`,
`nomic-embed-text`.

### 3.4 Real-game evidence so far

On 2026-12-13 one real map screen and one real province panel were captured and read.

| Test | Result |
| --- | --- |
| Map OCR | Read several province labels and selected-province morale 63%. |
| Vision on the full map | 0 provinces at 1024 px and at 1536 px. Map labels are too small. |
| Vision on the province panel crop | Correct: SPRINGFIELD, morale 63%, relation self, confidence 0.9. |
| Province Administration parser | Never run on a real capture. |
| Espionage parser and reconstruction | Never run on a real capture. |
| Battle report, diplomacy, army panel | Never run on a real capture. |

Five recognition errors were found and fixed in that pass (image width, stockpiles versus
production, map classified as Province Administration, OCR noise as province names,
thousands separators). Details are in `README.md` section 5.

### 3.5 Known open items

* A cosmetic Tcl message (`invalid command name "..._drain_queue"` or `"..._tick"`) prints
  during test teardown. It does not fail a test.
* `vision_image_width` exists in `Settings` but has no control in the Settings tab.
* Drag-and-drop from Explorer loaded but was not exercised by a real drop.
* Doctrine bonuses are estimated because the wiki publishes them as images.
* Supremacy 1914 per-unit damage values are not in machine-readable form. The app asks the
  user for values instead of inventing them.

---

## 4. New research findings, integrated

The research recommends passive observation, one local model with software tools, targeted
screen reading, layered recognition (OCR, templates, regions, change detection, vision) and
accuracy before new features. Most of it confirms the existing design.

### 4.1 Rules and compliance

* Bytro's terms restrict scripts that interfere with gameplay.
* Passive screen reading, OCR and external overlays are not clearly addressed in the reviewed
  terms.
* The app already stays passive. It uses a separate always-on-top window, draws nothing into
  the game, and sends no input.
* **Action:** keep the overlay as a separate normal window. Ask Bytro for written confirmation
  before any public release or wider sharing. Do not add any feature that reads game files,
  memory or hidden interfaces.

### 4.2 AI architecture

Research recommends one local model plus specialised tools (database, combat calculator,
economy calculator, rules lookup, screenshot interpreter, report parser, history lookup,
planning tools).

The app already has this shape:

* Rules, combat, parsing, storage and recommendations are deterministic code.
* The AI has two narrow jobs: read a screenshot (vision model) and answer chat questions
  from retrieved records (text model).
* There is no multi-agent system, and none should be added now.

### 4.3 Models on the RTX 3060 Ti (8 GB VRAM)

| Candidate | Status here | Fit for 8 GB | Decision |
| --- | --- | --- | --- |
| Qwen3-VL-4B | Already installed as `qwen3-vl:4b-instruct` | Fits. Used at 4096 context. | **Already in use. No download.** It is the vision reader. |
| Qwen3-VL-8B | Installed as `qwen3-vl:8b-instruct` (6.2 GB) | Loads alone, but leaves little room when other apps hold VRAM. | Keep as a comparison candidate only. Test side by side before any switch. |
| Qwen3-8B (text) | Not in the recorded inventory. `qwen3.5:4b` is the current text model. | A quantised 8B model is about 5 GB. It fits alone, not next to another model or a busy GPU. | Do not download now. First measure `qwen3.5:4b` on real questions. Switch only if it clearly fails. |

Model rules:

* Load a model only when needed.
* Never keep the vision model and an 8B text model loaded together on this card.
* Unload idle models.
* Check licensing before any new model is added. No model was downloaded in this work.

### 4.4 Hardware and platform

* Primary PC: Ryzen 9 5950X, RTX 3060 Ti 8 GB, 32 GB RAM, Windows 11 Pro.
* Secondary PC: Ryzen 7 2700, RTX 2070 8 GB, about 16 GB RAM, Zorin OS.
* The app is already standalone on Windows. It does not depend on the second computer.
* Cross-computer processing stays optional and postponed.

### 4.5 Combat calculations

The combat engine already uses cited rules, a versioned unit table, armour classes, terrain,
home defence, stacking, kill thresholds and RNG. Call of War and Supremacy 1914 use separate
rulesets.

What is still missing is **validation against observed battles**. Until then the output is
"calculated from cited rules", not "confirmed by the game". Supremacy 1914 needs user-entered
unit values where the damage table is not published.

### 4.6 Existing software

* No mature open-source screenshot intelligence assistant exists for these games.
* `cow-calc` unit data was already used as data only (MIT), with no third-party code run.
* `supremacy1914-mcp` is rejected because it controls the game.
* `dxcalc.com` help pages were used as a documented source only.
* Do not copy code or data from third-party calculators without checking licence and accuracy.

---

## 5. Conflicts between the old plan and the new research

| Topic | Research | Existing build | Resolution |
| --- | --- | --- | --- |
| Agent design | One model with tools | Deterministic tools plus narrow AI calls | Keep. No change. |
| Suggested models | Try Qwen3-VL-4B and Qwen3-8B | Qwen3-VL-4B already used; text model qwen3.5:4b | No download. Test before switching. |
| Priority order | Screens first, combat next, memory, then advisor | Memory, advisor and combat built; screen reading is weakest | Put screen validation first. Do not rebuild the rest. |
| Map reconstruction | Postpone | OCR map label reader exists | Keep the simple reader. Postpone map stitching and full reconstruction. |
| Overlay | May need Bytro clarification | Separate always-on-top window | Keep. Ask in writing before public release. |
| Evidence labels | Confirmed, estimate, hypothesis, outdated | Observed / inferred / unknown and stale flag | Add "estimate" and "hypothesis" as one consistent label field. |
| Template matching | Recommended | Not built; crop and changed-region paths exist | Build only after real screenshots exist to cut templates from. |
| Cross-PC | Optional | Not built | Keep postponed. Windows only for now. |

---

## 6. Consolidated feature inventory

### Built and covered by automated tests

Combat maths and rules, AI JSON repair, capture helpers, change box, cache decision,
intelligence store, history and staleness, campaign isolation, Province Administration parser,
espionage parser, multi-frame reconstruction, duplicate removal, incomplete reports, screen
classifier, map reader, recorder, advisor and retrieval, database integrity, backup, settings,
combat repeatability, overlay responsiveness, Intelligence Center pending review, approval,
campaign view, guided collection and empty-store chat guard.

### Built, but not yet proven on the real game

* Live screenshot reading quality and speed.
* Province Administration parser on a real table.
* Espionage parser and scroll reconstruction on real reports.
* Map reader accuracy on real zoom levels.
* Recording during active play.
* Drag-and-drop from Explorer.
* Chat answer quality with real records.
* Supremacy 1914 combat (no complete damage data).

### Missing or weak

| Gap | Impact |
| --- | --- |
| No labelled real-screenshot test set | Accuracy can drop after any change and go unseen. |
| No record of where each value came from (crop box, method) | A value can be traced to an image file, not yet to the screen region. |
| No conflict check on a new reading | A new, wrong reading can replace a confirmed value. |
| One flat 6-hour expiry | Morale, armies and diplomacy change at different speeds. |
| Combat not checked against real battles | Formulas are cited but unconfirmed by outcomes. |
| No economy forecast | Economy advice is limited to current values. |
| No template matching | Each screen is read from scratch. |
| No idle model unloading | A model can hold VRAM after use. |
| Settings gap | `vision_image_width` has no UI control. |

### Planned earlier but never built

Template matching, economy forecasting, diplomatic history view, proactive alerts, voice,
embedding-based retrieval, cross-PC processing.

---

## 7. Brainstorming: improvements worth considering

Ordered by value for effort. None of these is approved work yet.

1. **Real-screenshot test set first.** A small labelled set turns "it seems to work" into
   measured accuracy. This is Milestone 1.
2. **Panel-first reading.** Use the classifier to pick a crop, then OCR the crop. The real
   panel crop took about 1.7 s of OCR versus 10–16 s for the full map. Feed the crop, not the
   whole screen, to the vision model.
3. **Source tracing.** Store the screenshot path, crop box, method (OCR, AI, human) and
   confidence for each value. Let the user open the source from the record.
4. **Conflict check.** If a new reading differs from a confirmed value, show both and ask.
5. **Expiry per data type.** Army sightings 1–2 h, morale about 6 h, province owner about
   24 h, diplomacy until changed or 14 days.
6. **Battle log for combat validation.** The user enters predicted and actual results. The
   app shows average error over time.
7. **Army advice by cost.** Existing `counter_units` ranks by damage per cost. Extend it to
   "against this observed enemy mix, these units give the most damage per 1,000 resources".
8. **Economy forecast with visible assumptions.** Use observed daily production (seen as
   `+4,308` on the real top bar) and label the result as an estimate.
9. **Model schedule.** Unload the vision model before chat uses a large model. Unload idle
   models after 5–10 minutes. Never load two large models at once.
10. **Keyword search first.** `nomic-embed-text` is installed, but simple keyword search with
    a campaign filter may be enough. Test before adding embeddings.
11. **In-app flags, not pop-ups.** "Intel is old" and "morale below 30%, uprising risk" are
    cheap. Proactive notifications stay postponed.
12. **Voice last.** No speech model is installed. Adding one means a new download with little
    gain for the core task.

Assumption to challenge: more AI is not the fix for accuracy. The evidence shows crop size,
prompt rules and deterministic parsers matter more than a bigger model. Test cheap fixes
first.

---

## 8. Revised roadmap

### Milestone 1 — Real-game screenshot validation

Collect a small labelled set of real screens, measure the existing parsers and classifier
against it, and list concrete errors.

Needs: the user opens Call of War for a short session.

Details are in `docs/M1_VALIDATION_PLAN.md`.

Done when: at least the six core screen types have a screenshot with expected values, and a
score report shows field precision, field recall, invented-value count, screen accuracy and
time per image.

### Milestone 2 — Screenshot recognition improvements

Fix what M1 shows. Likely work: panel-first crop reading, classifier tuning, source tracing,
conflict check in review. No new model.

Done when: the same M1 score improves, with no invented values, and a new value can be traced
to its screenshot and region.

### Milestone 3 — Combat validation

Check the calculator against documented examples and a few observed battles. Mark every
output as calculated or estimated. Keep Supremacy 1914 values user-entered.

Done when: at least one documented example and one observed battle are compared and the
error is shown to the user.

### Milestone 4 — Campaign intelligence and advisor

Expiry per data type, notes for pacts and plans, estimates and hypotheses shown as such, and
advisor replies that cite confirmed records and rule sources.

Done when: the advisor cites its records and the app shows what is confirmed, estimated,
hypothesised or outdated.

### Milestone 5 — Polish and performance

`vision_image_width` in Settings, Tcl teardown message, idle model unload, re-measured latency
and VRAM numbers.

### Milestone 6 — Optional and postponed

Template matching, Supremacy 1914 data depth, economy forecast, embeddings, alerts, voice,
cross-PC processing, automated map reconstruction, live overlays inside the game, continuous
notifications, multi-agent systems, advanced predictive simulations.

These features are not cancelled. They wait until the core loop is reliable: capture,
recognise, preview, correct, confirm, store.

---

## 9. Risks and rules for future work

1. **Do not rebuild what works.** Memory, advisor and combat are covered by 121 checks. Change
   them only for a measured reason.
2. **Do not claim live play success without a live test.** Unit tests and synthetic images do
   not count as real-game proof.
3. **Keep one copy of each function.** Extend `collect.py`, `reports.py`, `classify.py` and
   `mapread.py`; do not create a second parser or database.
4. **Keep the user's data safe.** Test runs use a temporary `LWC_DATA_DIR`. Do not write test
   rows into the user's campaign database.
5. **Keep the GPU free for the game.** Models load only on request.
6. **Report numbers with a date.** Yesterday's measurement is history, not current proof.

---

## 10. Next step

Start Milestone 1 as described in `docs/M1_VALIDATION_PLAN.md`. The user opens the game and
uses the existing recording workflow. No code change is needed to collect the screenshots.
