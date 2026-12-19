# Local War Cabinet

A local, advisory-only strategic advisor for Bytro's **Call of War 2.0** (and, partially,
**Supremacy 1914**). It looks at a game window that you select, reads what is visible,
calculates with documented combat rules, and shows a briefing in a movable overlay.

It never clicks, never sends orders, never reads game memory and never sends a screenshot
off this computer.

> **Integration (2026-12-19):** this backend now exposes a loopback-only local API
> (`python -m lwc.api`) for the Windows desktop and web parts of War Cabinet. It owns the
> campaign memory, the briefing, the order lifecycle, automatic Call of War window detection
> and continuous passive LiveRecon. See `docs/INTEGRATION_STATUS.md` for endpoints, the
> schema v10 migration, tests and what is still unverified on Windows.

---

## 1. Research findings (verified 2026-12-13)

### The three suggested repositories

| Repository | State | Used? |
| --- | --- | --- |
| `Pixel-Agents/supremacy1914-mcp` | Exists. MIT. TypeScript + Playwright. Drives a browser session and can issue orders with `S1914_MCP_WRITES=1`. | **No.** It controls the game, which breaks the advisory-only rule and the game's terms. |
| `agokule/cow-calc` | Exists. MIT. Next.js/TypeScript. Terrain, home defence, doctrine and damage-distribution maths. Includes unit statistics that match the in-game unit panel. | **Yes, data only.** `scripts/extract_cow_units.py` reads the data files into this app's database. No third-party code is executed. |
| `callahan-44/civ_ai_assistant` | Exists. MIT. Tkinter overlay for Civilization VI. Reads a Lua log file, not the screen. | **No code used.** Only the overlay layout idea (compact, always-on-top, drag) informed the design. |

### Other sources found

* `dxcalc.com` – dxter's Call of War and Supremacy 1914 battle calculators (web, closed source).
  Its help pages document ranges, melee distance and targeting. Used as a **documented source**, no code copied.
* `DanielProano/Call_of_War` – Python battle simulator, GPL-3.0. Not used (different licence, no code copied).
* Official Call of War wiki – combat, doctrines, morale, buildings.
* Official Supremacy 1914 forum article on size factors; official manual mirror.

Full list with what each one proves is in the app under **Help → Sources and rules**.

### Verified formulas now in the engine

| Rule | Value | Source |
| --- | --- | --- |
| Damage potential | base damage × count × terrain strength × home defence × efficiency | wiki COMBAT |
| Stack limit | only the 10 strongest values per armour class count; efficiency = top-10 / all | wiki COMBAT |
| Hitpoint efficiency | 20% + 80% × remaining HP fraction | wiki COMBAT + forum formula |
| Random factor | −20% … +20%, rolled again each round | wiki COMBAT |
| Home defence | +15% damage potential and +15% damage reduction | wiki COMBAT |
| Damage distribution | split by the receiver's armour class composition | wiki COMBAT |
| Unit loss | a unit type can lose units only at or below 50% of its hitpoints | wiki COMBAT |
| Combat round | 30 minutes | wiki COMBAT |
| Ranges | artillery/cruiser 50, battleship 75, railroad gun 100 km | dxcalc |
| Province morale | target = 102 + influences; 15% of the gap per day change; uprising below 30% | wiki MORALE |
| Supremacy 1914 | 60-minute combat tick, size factors, morale floor at 55% | official manual + forum |

Doctrine bonuses are the one **estimated** item: the wiki publishes them as images. The app marks
them "estimated" wherever they are used.

---

## 2. System inventory (checked on this PC)

| Item | Found |
| --- | --- |
| CPU / RAM | AMD Ryzen 9 5950X (16 cores), 32,692 MB |
| GPU | NVIDIA RTX 3060 Ti, 8 GB VRAM, driver 621.14, CUDA 13.5 |
| OS | Windows 11 Pro, build 26300 |
| GPU free at start | ~1.0 GB (other apps held ~7.1 GB) |
| Ollama | 0.40.18 on 127.0.0.1:11434 |
| Vision models already installed | `qwen3-vl:4b-instruct` (3.3 GB), `qwen3-vl:8b-instruct` (6.2 GB) |
| Text models | `qwen3.5:4b`, `openclaw-dev-qwen:16k`, `nomic-embed-text` |
| OCR | Tesseract 5.5.3 (scoop shim) |
| Python | 3.12 (used), 3.13, 3.14, plus uv-managed 3.12/3.11/3.10 |
| Other tools | Node 26, Git 2.56 |

No model was downloaded, moved or changed. The app uses the models that were already there.
Because the GPU was often nearly full, the vision model must load once (~70 s) and is then kept
resident, which is why "keep model in GPU memory" is on by default.

---

## 3. Architecture

```
run_lwc.pyw                launcher (no console)
lwc/
  capture.py               window list + PrintWindow/screen capture + CaptureSource
                           (window or client-area) + image fingerprint
  ocr.py                   Tesseract passes, number/percentage/resource parsing, cross-check
  vision.py                prompt, strict JSON schema, clamping, truncation warning
  ollama.py                loopback client, JSON repair, GPU unload
  db.py                    SQLite schema, seeding, campaigns, intel, recommendations
  rules.py                 doctrine modifiers, counter-unit ranking
  combat.py                documented combat maths + Monte Carlo
  analysis.py              rule-based strategic engine (why, evidence, risk, confidence)
  campaign.py              observation memory, change detection, stale intel
  intel.py                 unified intelligence store (domestic / foreign / historical)
  recorder.py              light screen collection: dhash, duplicate removal, frames on disk
  classify.py              screen classifier from visible menu words
  reports.py               Province Administration table and espionage report parsers,
                           multi-frame report reconstruction with duplicate removal
  mapread.py               province names and morale from the strategic map (OCR)
  collect.py               post-collection reading pipeline (OCR, parsers, optional vision)
  advisor.py               campaign-wide recommendations, retrieval and chat context
  data/cow_rules.json      versioned offline Call of War ruleset (173 source unit rows -> 169 unique
                           keys, 16 buildings, 10 rule categories, 12 sources, verified 2026-12-17)
  data/real_evidence.json  dated real-gameplay evidence manifest (13 real images, empty/missing gaps)
  data/s1914_rules.json    versioned Supremacy 1914 ruleset (partial, see limitations)
  ui/app.py                dashboard, tabs, monitoring loop, corrections, questions
  ui/workspace.py          Game workspace: Chrome default launch (Edge and Steam
                           alternatives), dock, collapse/fullscreen, restore hotkey,
                           compact Game Sidebar tab
  command.py               Campaign Command Center: objectives, instructions, agreements,
                           alerts, violation checks and advisor intent guard
  geography.py             Persistent strategic map memory: province/city fields, relative
                           co-visibility layout, ownership history, map-counter sightings,
                           coverage gaps and agreement-guarded geographic planning
  ui/command_center.py     Campaign Command Center tab (objectives, agreements,
                           intelligence corrections, alerts, revision history and geography)
  ui/strategic_map.py      Strategic Map tab: lightweight Tk canvas, province details,
                           coverage guidance, planning, sightings and manual confirmation
  economy.py               Advanced economic intelligence: passive recognition of
                           resources/manpower/money/war bonds, province production, buildings,
                           queues, research and Stock Market; schema v9 economic history,
                           forecasts, plan evaluation, coverage and guided collection
  ui/economy_center.py     Economic Intelligence tab: resource overview, trends/forecasts,
                           production planner, guided coverage and manual corrections
  knowledge.py             offline ruleset coverage, source provenance, verification dates,
                           uncertainty and gaps (never invents missing values)
  strategy.py              unified situation, collective recommendations with five checks,
                           short/medium/detailed campaign briefing, consolidated requests,
                           advisor context (all advisory)
  integrity.py             read-only 10-category campaign data integrity audit; preserves evidence
  gameplay_evidence.py     real vs synthetic evidence audit and guided manual validation session
  reliability.py           lightweight process/GPU/DB/retention/services/errors/backup-recovery audit
  ui/briefing_center.py    Strategic Briefing tab: briefing, priorities, alerts, requests,
                           detailed info, integrity, guided validation and knowledge base
  academy_sim.py           offline deterministic strategic sandbox: 13 scenarios, versioned
                           ruleset pin, difficulty and explicitly incomplete mechanics
  training.py              Training Academy registry, separate campaign databases, runner,
                           pause/resume/reset, checkpoints/recovery, designations, resources
  learning.py              decision memory, outcomes, replay, revisits, lessons/revisions,
                           knowledge categories, controlled promotion and rollback
  supervisor.py            independent supervisor: progress, repeated mistakes, reasoning,
                           assumptions, ruleset checks, improvement, lesson gate, challenges
  supervisor_assess.py     independent assessment: baseline, history, unseen-seed evaluations,
                           strategy consistency, economy, objectives, knowledge quality
  autonomous.py            continuous learning cycle, adaptive curriculum, long-term campaigns,
                           budget/idle controls, automatic checkpoints, recovery and metrics
  worker_protocol.py       portable local worker protocol: JSON envelope + SHA-256, knowledge
                           snapshot, layout, local verification
  worker_runtime.py        standalone Windows/Linux worker: authorization, lock, heartbeat,
                           start/pause/resume/stop/recover, verification
  worker_cli.py            worker command-line entry point used by the Linux launcher
  resource_monitor.py      Linux/Windows CPU, RAM, idle, priority, health and optional GPU
  sync.py                  signed local-folder exchange packages, conflicts and rollback
  maintenance.py           retention settings, cycle/campaign archival, sync-log pruning
  remote_worker.py         Windows-side SSH controls and status for the Wimblton worker
  scripts/wimblton_sync.py automatic signed package sync using the existing SSH setup
  scripts/wimblton_sync_task.cmd  user-level Windows scheduled-task wrapper (every 5 min)
  evidence_library.py      automatic live evidence library: classify, dedupe, provenance,
                           search, simulator coverage hints, OCR trust and recognition review
  ui/training_center.py    Training Academy tab: status, exercises, decisions, performance,
                           lessons, supervisor, knowledge queue, evidence, resources and
                           continuous learning
  ui/intel_center.py       Intelligence Center tab (upload, record, review, browse)
  ui/dropfiles.py          drag-and-drop of screenshot files from Explorer
  ui/overlay.py            compact overlay
scripts/                   data extraction, ruleset build, smoke tests
tests/                     engine and parsing checks
```

Everything is local. The only network call is HTTP to `127.0.0.1:11434`.

---

## 4. Install and run

Requirements: Python 3.12, Pillow, pytesseract, Tesseract, Ollama with a vision model.

```
python -m pip install -r requirements.txt
python lwc_check.py            # optional: environment check
```

Start the app:

* double-click **Local War Cabinet** on the desktop or in the Start Menu (installed already), or
* double-click `run_lwc.pyw`, or
* run `install_shortcut.ps1` once to recreate the shortcuts.

First run creates `%LOCALAPPDATA%\LocalWarCabinet\cabinet.db` and `settings.json`.

### Daily use

1. Start the game in a window, not full screen, so it can be captured reliably.
2. **Dashboard → Refresh list → select the game window.**
3. **Analyze screen.** You get a capture preview, the evidence list (observed / inferred / unknown),
   editable detections and a prioritised briefing.
4. Double-click a detection to correct a wrong unit, count, side or province.
5. **Overlay** gives the compact view; drag it, resize it, or pin it on top.
6. **Start monitoring** re-checks every N seconds and only calls the model when the picture changed.

### Game workspace (new)

1. On **Dashboard**, press **Open Game Workspace**.
2. Google Chrome opens the official Call of War site in a clean app window. Chrome is
   the default workspace browser. Microsoft Edge and Steam are alternatives; choose
   one in **Settings → Game workspace → Browser**. Installed browsers are detected
   automatically. The normal browser profile is used, so existing logins stay in
   place. Log in manually as usual. The app never stores or automates credentials.
3. The game window docks on the left and Local War Cabinet docks on the right as a
   collapsible sidebar. The selected campaign is used and live reconnaissance starts
   automatically on the browser window (you can pause or stop it in the sidebar).
4. The **Game Sidebar** tab contains live controls, provisional/conflict/review counts,
   advisor chat, campaign intelligence and quick links. The visible sidebar tabs are
   **Intel**, **Advisor**, **Combat**, **Economy**, **Sidebar**, **Command**, **Military**
   and **Map**; the workspace bar's tab list opens the other tabs.
5. Press **Collapse** to hide the sidebar and maximize the game, or **Fullscreen** to
   do the same with a reminder that F11 is the browser's own fullscreen key. Press
   **Ctrl+Alt+S** (or **Restore**) to bring the sidebar back and redock the game.
6. Closing Local War Cabinet stops monitoring and releases the hotkey. The browser
   stays open and under your control. On restart the app opens normally; **Open Game
   Workspace** launches a fresh app window for the selected browser.

The workspace captures the browser **client area** (title bar and borders excluded).
A Chrome or Edge app window has no browser-drawn tabs or address bar inside that area,
so the game page is captured cleanly. If you select a normal browser window manually,
the client area still includes the browser's own tabs/address bar; use the workspace
launch for the cleanest capture. The browser is never automated: no JavaScript
injection, DOM reading, private API calls, mouse clicks or game commands.

### Campaign Command Center (new)

Tell the advisors what you intend to achieve and what you have agreed with other sides.
Open the **Campaign Command Center** tab, or use the summary card and buttons in the
compact **Game Sidebar**.

1. **Objectives & Instructions**: set your desired finishing position, victory conditions,
   short- and long-term objectives, territorial, defensive, economic and military priorities.
   The permanent instructions field accepts your own words (for example, an agreement to let
   a coalition finish first while you secure second place). Revisions are kept; you can
   revise, revoke or restore instructions later.
2. **Diplomatic Agreements**: record alliances, non-aggression agreements, ceasefires,
   informal agreements, coalition partnerships, territorial agreements and agreed finishing
   positions, with terms, expiry and invalidation conditions. Your confirmed agreement is
   shown separately from the latest official in-game diplomatic status.
3. **Intelligence Corrections**: add, edit, confirm, dispute or retire intelligence by hand.
   Player-confirmed or corrected rows are protected; OCR and LiveRecon observations open a
   conflict for review instead of overwriting them. OCR never changes your agreements or
   objectives.
4. **Alerts & History**: see alerts for verified or suspected agreement violations,
   objectives at risk, strategy conflicts, diplomatic changes and missing information.
   The revision history records objectives, instructions and agreement changes.
5. **Geography & Planning**: geographic intelligence from the Strategic Map, including
   vulnerable borders, defensive gaps, potential reinforcements, strategic infrastructure,
   territorial priorities, victory-point locations and risks to the desired finish. Draft
   advice is guarded by your active agreements and instructions.
6. **Economic & Planning**: economic intelligence from persistent resource memory, forecasts
   and production plans, aligned with your recorded objective and guarded by active agreements.

All advisors (strategic, military, economic and diplomatic) and advisor chat read the
Command Center. Draft advice that attacks or offers a pact to a side protected by an
active agreement or instruction is set aside and replaced with agreement-safe advice.
A verified violation (for example, confirmed official war) releases that target; a
suspected violation does not. Everything remains advisory: no command is sent to the game.
Each campaign keeps its own objectives, agreements, alerts and history.

### Advanced Military Intelligence

Open the **Military Intelligence** tab, or press **Briefing** / **Military** / **Guided panels** /
**Army assessment** in the compact Game Sidebar. The tab has seven sections:

1. **Campaign Briefing**: objectives, active diplomatic agreements, known friendly and
   hostile forces, other/unconfirmed forces, potential threats, combat estimates for
   complete compositions, important intelligence changes, missing information and
   recommended priorities. It is also available in the sidebar and the advisor chat context.
2. **Armies & Memory**: persistent campaign memory of observed armies. It stores army
   identifier/name, owning nation, coalition affiliation, unit types, quantities, levels
   and per-unit health when visible, army health, movement speed, terrain and its
   modifiers, combat status, visible combat statistics, location, destination, arrival
   estimate, side classification and confidence. Searches and column sorting make records
   easy to find. The detail pane shows confidence, freshness, missing fields, OCR notes,
   uncertain fields and change history. **Edit selected...** corrects values and composition
   by hand and marks the record player-confirmed. List summaries never erase remembered
   composition; changes are tracked as reinforcements, losses, level changes, revealed
   composition and conservative possible-split/possible-merge hints. Only visible fields
   are stored; disappearance from view is not destruction; repeated observations do not
   double-count one army.
3. **Diplomatic Identities**: record real coalitions/nations, aliases and member nations.
   Proposed links stay inactive until the player confirms them. Confirmed links let
   Command Center agreements, official status lookup, violation checks and threat
   assessment match the coalition and its members.
4. **Threats & Information Requests**: capability is shown separately from hostile intent.
   Intent respects the Command Center objectives, agreements and protected members. When
   information is missing, the app names the exact panel to open (Army Information,
   ARMIES or Diplomacy / Coalition) and the fields still needed, including flagged OCR
   fields to re-read.
5. **Guided Collection**: no individual Army Information panel was present in the 13
   existing real screenshots, so this tab lists manual steps for friendly, allied, neutral
   and hostile armies, shows coverage, and imports your manually captured screenshots with
   local OCR. The app never clicks, navigates or sends keys.
6. **Combat Assessment**: compare selected friendly and opposing armies with the existing
   combat calculator. It shows estimated win chance and remaining health ranges (friendly
   defending by default), visible hitpoints and attack/defense potential, terrain notes,
   air and artillery support, armour counters, defensive bonuses, ruleset version/source,
   and explicit uncertainty for incomplete or provisional data. Buttons copy either side
   into the Combat Calculator. Recommendations use these estimates only for confirmed
   hostile, unprotected armies and always repeat the Command Center constraints; allied,
   neutral or protected armies are never given hostile combat plans.
7. **Geography & Planning**: the same agreement-guarded geographic planning shown in the
   Strategic Map and Command Center, integrated with remembered army locations.

All processing is local OCR and rules logic; no game automation, navigation or commands.

**Measured recognition on real captured gameplay** (`python scripts/eval_military_accuracy.py`):

* Real ARMIES panels, frames 5, 6 and 7: 5/5, 11/11 and 11/11 rows parsed, no extra rows.
  IDs, names, locations, statuses and unit fractions: 27/27 each (100%). Health: 25/27
  (92.6%; the 37th's invalid `171/30` stays blank and flagged, the 43rd now reads
  `44.4/45`). Condition 7/7, moving destination 6/6, arrival 8/8 (100% within display
  precision). Speed: 20/27 exact (74.1%) with 7 ambiguous conflicts left blank and
  flagged and **0 wrong guesses**; the old decimal errors are fixed (10.3, 10.5, 11.3,
  9.5, 3.7, 10.9 now read correctly). Overall 201/210 field comparisons (95.7%). Panel
  OCR took about 3.3 s (5 rows) and 6.0 s (11 rows) per frame. The ARMIES list has no
  owner, unit type or level columns, so composition stays missing and produces requests.
* Individual Army Information panels: **0 of the 13 real screenshots contain one**, so
  real detail-panel accuracy is not claimed. A synthetic text layout check reads all 14
  present fields and 2 unit rows (this is a parser check, not real accuracy). Guided
  collection coverage is 0/4 until you import real panel screenshots.
* Combat assessment performance: 120 simulated battles took about 0.09 s on the local
  CPU ruleset `cow-2.0-2026.12` for a synthetic pair of detailed armies.
* Real map captures `capture-120949.png` / `capture-121102.png`: 16 counters (22 rejected)
  and 7 counters (0 rejected), with 9 and 2 labels, in about 4.6 s per full map read.
  Only 1 of 16 and 0 of 7 counters had a province association above the 0.65 threshold;
  counters are stored as unknown-side sightings, with an ordinal for same-count counters
  in one view so repeats add no duplicates. Both captures together produced 15 records,
  23 unidentified-counter identity requests (one per remembered counter row) and 0
  additions on repeat.

Military and geographic memory are campaign-specific and additive (schema v8); previous
databases migrate without losing records. Recognition accuracy was measured on the
available real frames; more maps, zoom levels, factions and real Army Information panels
need their own checks.

Interface screenshots from a preview campaign are in `docs/military_armies.png`,
`docs/military_assessment.png`, `docs/military_guided.png` and `docs/military_sidebar.png`.
These images were captured and visually checked after the final UI changes.

### Persistent Strategic Map

Open the **Strategic Map** tab (or press **Strategic map** in the compact Game Sidebar).
Each campaign keeps its own geographic memory in schema v8; older databases migrate
without losing records. The map shows only what was observed or manually confirmed:

1. **Map canvas**: friendly, protected, neutral, hostile and unknown territory; known
   military positions; last known army locations; victory-point, city, resource,
   fortification and sighting markers. Solid outlines are confirmed, dashed outlines are
   provisional and dotted outlines are outdated. Provinces without enough co-visible
   labels are shown in a separate **Position not established** band instead of being
   placed by guesswork.
2. **Selected province**: owner, coalition, side, victory points, resource production,
   infrastructure, fortifications, city/importance, confidence, freshness, last
   observation, relative position uncertainty, co-visible neighbours and sightings.
   Blank fields mean the information was not observed; no value is invented.
3. **Coverage & Guidance**: observed provinces, missing fields, freshness and
   recommendations for which areas or panels to examine manually (Province
   Administration, province panel, diplomacy, Army Information, strategic map).
4. **Strategic Planning**: vulnerable borders, defensive gaps, potential reinforcements,
   strategic infrastructure, territorial priorities, victory-point locations, risks to
   the desired finish, observed threats and separate hypothetical scenarios. Advice is
   guarded by the Campaign Command Center's active agreements and instructions.
5. **Sightings & Ownership Changes**: map-counter and army sightings with freshness and
   uncertainty, plus recorded ownership/affiliation changes.
6. **Confirm / Edit Province**: enter only values you have seen in the game. Saved
   values are player-confirmed and automatic reads cannot overwrite them.

Geographic positioning uses province names, conservative OCR-variant matching and
relative offsets between labels seen together in a map view. Offsets are normalised by
label height, so camera pans and zoom changes do not create new world coordinates. Raw
screenshot coordinates are never treated as permanent world coordinates. Map counters
keep side unknown and are never merged only because their unit counts match; two
same-count counters in one view stay separate sightings. The same geographic planning
is shown in the **Campaign Command Center → Geography & Planning** section and the
**Military Intelligence → Geography & Planning** section. Guided Army Collection is
preserved unchanged.

**Measured geographic memory** (`python scripts/eval_geography.py`):

* Real map captures `capture-120949.png` / `capture-121102.png`: 9 labels and 16 counters,
  then 2 labels and 7 counters. `observe_map` took 0.04 s and 0.02 s (map OCR itself
  about 5 s per capture); repeating the same view added 0 provinces, 0 relations and
  0 counters. Stored knowledge after both captures and the synthetic pan/zoom checks:
  11 provinces, 37 relative relations, 23 sightings, 80% geographic field coverage.
* Duplicate detection: same view and camera pan were detected as duplicates (0 new
  relations, 0 new counters); a zoom view was treated as a new observation with 0 new
  provinces and 36 updated relations.
* Geographic matching across pan and zoom: 9/9 labels matched by identity (100%) and
  0.0 label-height error in relative offsets and layout. This measures label identity
  and relative-offset stability, not world-coordinate accuracy.
* Processing performance (5 runs): layout 0.005 s, coverage 0.14 s, planning 0.16 s,
  full `map_state` 0.17 s. Peak traced memory: 37 KB for `observe_map` and 145 KB for
  `map_state`. No GPU model is loaded or called.
* Real individual Army Information panels found: 0. Guided collection remains 0/4 until
  real panel screenshots are imported; put them in `tests/fixtures/real_army_detail/`
  and run `scripts/eval_geography.py` to evaluate the detail parser against them.

Interface screenshots from a preview campaign are in `docs/strategic_map.png`,
`docs/strategic_map_planning.png` and `docs/strategic_map_coverage.png`. They were
captured and visually checked after the final UI changes.

### Advanced Economic Intelligence

Open the **Economic Intelligence** tab (or press **Economic intel** in the compact Game
Sidebar). Each campaign keeps its own economic memory in schema v9; older databases migrate
without losing campaigns, agreements, objectives, geography or history. Everything is
advisory: the app never starts construction, research, production or market transactions.

1. **Resources & Warnings**: current food, goods, metal, oil, rare materials, manpower
   (stockpile/capacity), money and war bonds with stockpile, capacity, production/h,
   consumption/h, net/h, status, freshness, confidence, last seen and missing fields.
   Shortage warnings, information gaps and economic disruptions (cause not attributed
   without evidence) are shown separately from observations.
2. **Trends & Forecasts**: stored observation history on a lightweight chart, plus
   forecasts for shortage time, availability at 1/6/24 hours, sustainable military
   production, 24-hour emergency reserves, bottlenecks, construction/research affordability
   and market prices. Projections are always labelled as projections.
3. **Production Planner**: add unit, building or research items; uses the local ruleset
   for unit costs/time and explicit costs for other items; compares resource costs,
   production time, observed capacity, opportunity cost, strategic usefulness, defensive
   requirement and economic sustainability. Save and compare plans. Nothing is started.
4. **Coverage & Guided Collection**: 12 economic information groups with manual in-game
   panels to open, missing fields and instructions. Guided Army Collection and geographic
   collection remain unchanged; the economic guide is appended to Guided Collection.
5. **Missing Info & Corrections**: every economic record with status, freshness, confidence,
   source and notes; open OCR conflicts; manual player-confirmed corrections protected from
   wrong OCR.
6. **Strategic integration**: Command Center objectives, active agreements, military memory
   and the Strategic Map shape recommendations. An objective to secure second place while
   keeping peace with another coalition selects a *stability and defence* posture:
   economic stability, defensive readiness and sustainable military strength over
   unnecessary expansion. Draft plan and dashboard advice pass the Command Center agreement
   guard. The Command Center and Military Intelligence tabs each include an
   **Economic & Planning** section.

Recognition uses verified resource identities: fixed map top-bar slots map to food, goods,
metal, oil, rare materials and manpower (stockpile/capacity); gold is premium currency.
Money and war bonds are read only from explicit labels or the Resource overview panel,
never inferred from icon-only bars. The top bar is ignored on non-map screens such as
Espionage and Stock Market where it can show costs. Login, homepage, loading and unrelated
browser content are rejected. Uncertain values, wrong units, low confidence and
conflicting readings are rejected rather than guessed.

**Measured economic intelligence** (`python scripts/eval_economy.py`):

* Real map top-bar frames (1, 4, 8, 11): 32/32 visible stockpile/capacity values correct
  (100.0%), with 6 hourly production values per frame; map OCR 4.6–6.2 s per frame.
* Real Province Administration frame: 10 province rows accepted with production, buildings,
  infrastructure and queue data; resource identities behind production numbers stay
  unidentified instead of guessed.
* Real Stock Market frames: All Offers read 3/3 top buy offers correctly (food/metal/oil
  at 0.5) plus 3 sell offers; 5 doubtful/implausible offer readings were rejected rather
  than guessed. My Trades read 7 executed/current transaction rows and 4/4 spending totals
  (178, 85, 10, 3949); the resource for executed trades was not guessed. OCR misread one
  food sell price as 171 (possible missing decimal) and it was rejected by the plausibility
  check.
* Forecasting synthetic check (stockpile 1,000, production 100/h, consumption 200/h):
  predicted shortage 10.0 h (0.0 h error), 6-hour availability 400 (0 error), 24-hour
  reserve target 4,800; projection labels separate from observations.
* Planner check: Infantry costs Food 1,100, Manpower 950, Metal 250, Money 800 and
  6,300 s from the local ruleset; unit affordable from observed stockpiles; missing
  Barracks cost is flagged instead of guessed; `action_taken: none`.
* Processing (5 runs): forecast 0.004 s, recommendations 0.048 s, planning text 0.047 s,
  dashboard state 0.061 s, live quick summary 0.005 s. Peak traced memory for
  `dashboard_state`: 348 KB. Local CPU and SQLite only; no model or network.

Interface screenshots from a preview campaign are in `docs/economic_intelligence.png`,
`docs/economic_forecast.png`, `docs/economic_planner.png`, `docs/economic_coverage.png`
and `docs/economic_corrections.png`. They were captured and visually checked after the
final UI changes.

**Economic limitations:** numeric building and research costs/times are not published on
the official wiki and stay unknown in the local ruleset (mechanics are recorded), so
construction and research plans need explicit costs/time and are flagged otherwise;
forecasts are linear projections from observed values and
cannot predict future orders, trades or random events; the real Province Administration
production columns do not show resource identities, so those stay unidentified; only one
Stock Market All Offers and one My Trades frame were available; the top bar is read only
on the map screen; full live campaign economic tracking over hours of gameplay has not yet
been measured. Recommended next steps: add building and research costs to the ruleset,
collect more market/province panels, and evaluate forecast error against a long recorded
session.

### Strategic Integration and Reliability (2026-12-17)

The **Strategic Briefing** tab (index 14; short title **Brief** in workspace mode) joins the
intelligence systems into one advisory view. The compact Game Sidebar also has direct
buttons: **Ask advisor**, **Campaign briefing**, **Strategic priorities**, **Important
alerts**, **Intelligence requests** and **Detailed info**. Existing tabs and shortcuts are
preserved.

1. **Campaign Briefing**: current objectives, progress toward the desired finish, active
   agreements, military readiness, economic sustainability, territorial vulnerabilities,
   observed threats, upcoming risks, recommended priorities and missing information.
   **Short**, **Medium** and **Detailed** modes use the same situation. Progress toward
   victory is never given a fake percentage: it says `cannot measure yet` when victory
   points or the threshold are not observed.
2. **Strategic Priorities**: merges advisor, military, geographic and economic advice,
   applies the existing Command Center agreement/instruction guard again, removes
   duplicates and orders by priority. Every recommendation shows its integrated origin,
   evidence, action, benefit, risk, confidence, missing information and a collective check
   of **objectives, resources, military capabilities, diplomatic restrictions and
   intelligence uncertainty**. A guarded hostile draft is shown as agreement-safe advice.
3. **Important Alerts**: Command Center alerts with verified and suspected violation states
   kept separate; a direct button opens the Command Center alerts section.
4. **Intelligence Requests**: one consolidated list capped at **8 requests** (at most 2 per
   category) from all systems, scored by strategic usefulness and related objectives/resources.
   Each request names the manual panel/target, what to examine, why it matters, usefulness,
   merged sources and **Automation: none**. Lower-value candidates are collapsed and
   counted, not shown as dozens of rows.
5. **Detailed Info**: full detailed briefing plus one-click access to Command Center,
   Strategic Map, Military, Economic and Intelligence Center.
6. **Data Integrity**: read-only audit of 10 categories — duplicates, wrong campaign
   associations, open conflicts, stale data, low-confidence OCR reads, invalid geographic
   assumptions, wrong resource identities, unsupported military assumptions, homepage or
   unrelated browser contamination, and SQLite database integrity. Findings keep original
   values as evidence; `deleted: 0`, `modified: 0`, `preserved_evidence: true`. Nothing is
   repaired or removed automatically.
7. **Guided Validation**: real evidence audit and the manual validation session (see below).
8. **Knowledge Base**: offline ruleset coverage, sources, verification dates, uncertainty
   and unresolved gaps.

The advisor chat (`_question_context`) now receives the existing advisor context plus the
unified strategic assessment, built from the same situation. The app remains advisory:
nothing is sent to the game.

#### Offline knowledge base coverage

`lwc/data/cow_rules.json` is self-contained and offline; the UI and `lwc.knowledge` read it
without network. Ruleset id `cow-2.0-2026.12`; mechanics verified **2026-12-17**.

| Topic | Status | Basis / uncertainty |
| --- | --- | --- |
| Unit statistics and levels | verified | 173 source rows, 35 generic types, levels 1–7; 173 rows collapse to 169 unique `(name, level, doctrine)` keys |
| Doctrine modifiers | estimated | official wiki shows bonuses as images; values are cow-calc readings |
| Building costs and construction times | unknown | official wiki publishes effects/resources/prerequisites but no numeric costs/times; must be read in the in-game build menu |
| Research costs and durations | unknown | official wiki does not publish numeric values; read the in-game research details |
| Research and upgrade mechanics | verified | 2 concurrent projects, 50%/50% upgrade split, upgrade time of the longest item, supply drops, 40%/60% rewards, blueprints persist |
| Production prerequisites and build rules | verified | upfront costs, <80% morale penalty, building level halves some times, speed-up 12 h, build-queue rules |
| Building effects and resource types | verified | 16 buildings with province type, required resource types and prerequisites |
| Terrain modifiers | qualitative | terrain effects described; exact per-unit values are in the in-game detail panel |
| Combat mechanics and ranges | verified | wiki COMBAT plus dxcalc for ranges; random rolls remain uncertainty |
| Fortifications and bunkers | qualitative | level 3 hides composition and reveals scout info; exact damage percentages not published in wiki text |
| Resource production and market | qualitative | exact formulas not published; observe stockpiles and production |
| Morale and uprisings | verified | wiki rules; wiki says below 30% can revolt, FAQ says 31% or less may revolt — both recorded |
| Victory conditions | verified | 35/49/70 timeout days, 3-player retirement, Dominion ~half for 3 days; typical 45% solo / 65% coalition from FAQ is marked estimated |

Known ruleset uncertainty: `Paratroopers` levels 1–4 Allies have two source rows each that
differ only in `armor_class` (`Airplane` and `Unarmored`). The database stores one row per
key and `knowledge.py` reports these 4 duplicate keys; exact numeric building/research
costs, per-unit terrain numbers, fortification percentages and production formulas remain
unknown/qualitative until read manually in game. Verified sources (12, recorded in the
ruleset with edit dates): 10 official Call of War wiki pages (COMBAT 2025-10-29, DOCTRINES
2024-03-06, MORALE & UPRISINGS 2024-03-07, BUILDINGS 2021-06-16, RESEARCH 2022-01-04, TERRAIN
2020-12-17, CONSTRUCTION & PRODUCTION 2023-04-13, RESOURCES & MARKET 2020-12-17, VICTORY
CONDITIONS 2020-12-18, FAQ), plus `github.com/agokule/cow-calc` (unit data, MIT) and
`dxcalc.com` help page (ranges). All checked 2026-12-17; unit data originally extracted
2026-12-13.

#### Real gameplay evidence vs synthetic checks

`lwc/data/real_evidence.json` and `lwc/gameplay_evidence.py` audit the actual evidence.
Current result: **13 real gameplay images** across 2 sessions; **5 systems validated on real
gameplay**, **1 partial**, **6 not validated**; **0 individual Army Information panel real
screenshots**. The 27 interface preview images in `docs/` are counted separately and never
as gameplay proof.

| Real systems | Status |
| --- | --- |
| Strategic map top-bar stockpiles/capacity | validated_real — 32/32 visible values correct |
| Province Administration rows | validated_real — 10 rows accepted; resource identity behind production not guessed |
| Stock Market All Offers | validated_real — 3/3 buy offers; 5 doubtful offers rejected |
| Stock Market My Trades | validated_real — 7 rows, 4/4 spending totals; traded resource not guessed |
| ARMIES list summaries | validated_real — 201/210 field comparisons (95.7%); ambiguous fields left blank |
| Strategic map labels/counters/relative positions | partial_real — 2 zoom views only; map geometry limited |
| Individual Army Information panel | not_validated_real — 0 real panels; synthetic parser check only |
| Construction/research/military production queues | not_validated_real — synthetic text only |
| Diplomacy and coalition relations | not_validated_real — 0 real Diplomacy/Coalition screenshots |
| Resource overview panel (production/consumption) | not_validated_real — top bar only validated |
| Espionage reports | not_validated_real |
| Battle reports and combat outcomes | not_validated_real — optional step |

The guided session has 8 ordered steps; **6/6 required steps are still outstanding** and
Stock Market is completed (optional Battle Reports remains missing). It covers individual
Army Information panels, diplomacy, construction/research/military queues, map zoom levels
(far/medium/near), Province Administration details, resource overview, Stock Market and
optional battle reports. It tells you which panel/area to open manually, fields to capture,
acceptance criteria and how to import; automation is `none`. Synthetic parser checks are
explicitly labelled as not real gameplay proof.

#### Data integrity audit

`lwc.integrity.audit(campaign_id)` is strictly read-only (`SELECT` / `PRAGMA` only). On a
fresh campaign it returns `status: clean`, `database_ok: true`, `deleted: 0`,
`modified: 0`, `preserved_evidence: true`. Tests inject duplicates, orphan campaign links,
stale rows, open conflicts, low-confidence OCR, self-referencing geography, an unknown
resource identity, an unsupported map-counter side and homepage text; all are reported with
table, row id and kept evidence, and row counts before/after are identical. Player-confirmed
values and original evidence are never silently deleted or changed.

#### Real evidence, validation and reliability scripts

* `python scripts/validation_session_audit.py` writes `docs/real_evidence_audit.json`,
  `docs/real_evidence_report.md`, `docs/validation_session.json` and
  `docs/validation_session.md`.
* `python scripts/reliability_audit.py` writes `docs/reliability_audit.json` and
  `docs/reliability_report.md`.
* `python scripts/economy_screenshots.py` and `python scripts/strategy_screenshots.py`
  capture the UI previews.
* `python scripts/training_screenshots.py` writes `docs/training_*.png` and
  `docs/workspace_sidebar_training.png` using temporary local databases.
* `python scripts/continuous_learning_benchmark.py --iterations 8 --output
  docs/continuous_learning_benchmark.json` runs the sustained offline benchmark
  in a temporary data folder and measures improvement, CPU, RAM, database growth,
  checkpoint recovery and supervisor verdicts.

#### Performance and stability (measured 2026-12-17, withdrawn headless window)

| Check | Measured |
| --- | --- |
| Startup to usable window | **1.44 s** |
| App RAM at startup | **65.1 MB** (peak 65.1 MB) |
| Open all 15 notebook tabs once (prior build; now 16 tabs) | **0.71 s** |
| Switch short/medium/detailed briefing | **0.01 s** (cached after refresh) |
| 20 full briefing refresh cycles | **6.54 s** total, **327 ms** per cycle; CPU 6.188 s during cycles |
| RAM during refresh cycles | 65.1 -> 65.2 MB (+0.1 MB), peak 66.3 MB |
| Workspace mode on/off | 0.0 MB RAM change |
| Threads | 1 at startup and after cycles; no duplicate lwc services |
| Shutdown | **0.55 s**, no leftover lwc threads |
| Temporary database | 0.742 MB, schema 9, integrity OK, 0% free pages |
| Database growth probe | 500 intel rows added 0.133 MB = **0.27 KB/row** (temporary DB only) |
| Backup recovery | copy restored in **0.031 s**, source and restored integrity OK, row counts match |
| GPU snapshot (whole GPU, one-shot nvidia-smi) | RTX 3060 Ti, 2559/8192 MB used, 58% utilisation; app itself loads no model at rest |
| Screenshot retention | cap 120 newest captures; recording cleanup is a manual preview; 27 docs previews |
| Error log | local `cabinet.log`; no errors/tracebacks in the clean run |
| Lightweight monitoring | preserved: live capture interval 1.0 s, vision during recording off, monitor interval 60 s |

Limits: this is a short headless run on one PC. It does not measure multi-hour sessions, live
OCR/vision load, browser-game GPU memory, or thermal throttling; live monitoring was not
started during the audit. Whole-PC process snapshots include user-started programs.

Defect found and fixed during regression: `LiveRecon.snapshot()` could briefly show
`analyzed >= 1` before `last_success` was filled (the `analyzed` count was incremented
before the status fields). The count now increments inside the status lock after all
fields are set; `tests/test_live.py` passes 181/181.

Interface screenshots (1320x900, captured and visually checked after the final UI changes):
`docs/strategy_briefing.png`, `docs/strategy_briefing_detailed.png`,
`docs/strategy_priorities.png`, `docs/strategy_alerts.png`, `docs/strategy_requests.png`,
`docs/strategy_details.png`, `docs/strategy_integrity.png`, `docs/strategy_validation.png`,
`docs/strategy_real_evidence.png`, `docs/strategy_knowledge.png` and
`docs/workspace_sidebar_unified.png`.

### Training Academy and Continuous Learning (2026-12-17)

Two cooperating local systems share the same app:

* **Campaign Advisor** helps with your real campaign (advisory only).
* **Training Academy** practices offline in separate databases, learns, reviews itself and
  recommends verified lessons through a controlled gate.

The architecture audit and phased plan are in `docs/TRAINING_ACADEMY_ROADMAP.md`.

#### Separate databases and campaign designation

* The main campaign database `cabinet.db` stays at schema version **9**. Training never
  writes to it.
* `academy/academy.db` stores the academy registry, settings, designations, lessons,
  knowledge items and supervisor runs/findings.
* Each training campaign has its own file `academy/campaigns/training_<id>.db` for state,
  decisions, events, checkpoints, exercise results and runs.
* `academy/evidence.db` and `academy/evidence_library/` store real gameplay panels.
* Any main-campaign record can be designated **Main campaign**, **Training campaign** or
  **Observation-only** from the Training Academy top bar. Authority is stored separately:
  `advisory_only`, `offline_training_only` or `observation_only`. Live Call of War
  campaigns stay passive: `automated_participation` is always `False`, and no input is sent
  to the game. `training.integration_hook()` prepares a stable boundary for a future
  explicitly authorized test environment without connecting to any game.

#### Training environment and 13 offline scenarios

The **Training Academy** tab (index 15; short workspace label **Train**) has sections:
Status, Exercises, Decisions & Outcomes, Performance, Lessons, Supervisor,
Knowledge Queue, Evidence Library, Resources and Continuous Learning. The Game Sidebar
also has a direct **Training Academy** button. Top controls allow new training
campaigns, difficulty (easy/normal/hard), speed (normal/accelerated), run, pause,
resume, reset, save checkpoint, restore latest and run supervisor.

* Each training campaign stores scenario, difficulty, seed, persistent state, objective,
  events and checkpoints.
* Crash recovery restores the last registry checkpoint if a campaign database is missing
  or corrupt.
* 13 scenario categories: economic development, resource management, research priorities,
  military production, defensive planning, offensive planning, army composition, combat
  simulation, territorial expansion, diplomacy, coalition strategy, victory-point
  management and long-term strategic planning.
* Simulator version `academy-sim-1.0` is pinned to ruleset `cow-2.0-2026.12`. Every
  scenario lists its incomplete mechanics explicitly. Unknown official costs/times use
  labelled practice-only values; the simulator does not invent missing game statistics.
* Accelerated simulation has zero turn delay. Normal simulation uses a small delay. Only
  one low-priority background worker (`lwc-training-worker`) is allowed; closing the app
  stops it.

#### Continuous independent learning (implemented 2026-12-17)

A persistent offline cycle in `lwc/autonomous.py` runs: evaluate knowledge -> identify
weaknesses -> select an exercise -> compare alternative strategies -> execute in the
offline simulator -> evaluate outcomes -> identify mistakes -> submit findings to the
independent supervisor -> record lessons -> checkpoint -> repeat. Tables live in
`academy.db`: `learning_cycle`, `cycle_iteration`, `curriculum`, `long_term_campaign`
and `learner_meta`; training campaigns stay in separate database files.

* **Adaptive curriculum.** Persistent per-scenario rows use repeated mistakes,
  insufficient knowledge, poor performance, unverified assumptions, recent real evidence,
  ruleset fingerprint changes and unsuccessful objectives. Scenarios start at `easy`.
  Difficulty rises only after the independent supervisor records genuine improvement and
  the competence checks pass. Repetition alone never raises difficulty.
* **Strategy alternatives.** Balanced, economy-first, defence-first, aggressive and
  diplomatic policies are compared in private simulator copies (`academy_sim.simulate_plan`,
  `compare_strategies`). The chosen policy and alternatives are stored with each iteration.
* **Long-term persistent campaigns.** `long_term_strategic_planning` runs 48 practice turns
  with economics, military production, research, territory, diplomacy, defensive planning
  and victory objectives. Iterations advance the same saved state, so decisions have
  long-term consequences. Both normal and accelerated speeds are supported. Condensed
  turns and simplified events are labelled as incomplete mechanics.
* **Independent supervisor assessment (`lwc/supervisor_assess.py`).** Stores its own
  baseline on a fresh seed (balanced policy), historical observations, two fresh unseen
  evaluation seeds per iteration, strategy consistency, economic sustainability,
  objective completion, repeated mistakes, overconfidence, knowledge quality and real
  evidence review. It refuses a reused evaluation seed, blocks improvement claims with
  unresolved blockers, challenges unsupported conclusions and never lets the training
  agent grade itself.
* **Simple controls.** The Continuous Learning section has Start continuous training,
  Pause, Resume, Stop, Recover, Run one iteration, New long-term campaign, idle-only
  checkbox, speed, max CPU %, max RAM MB, max daily minutes and Save controls. One worker
  thread named `lwc-academy-cycle` is allowed; manual background training is refused while
  the cycle is active, duplicate Start is refused, the thread runs low priority, the CPU
  guard adds delay after heavy iterations, and the RAM guard waits before starting new
  iterations. Automatic checkpoints run every iteration and stale cycles are marked
  interrupted for recovery after an unexpected shutdown.
* **Knowledge transfer safety.** Practice-only simulation values cannot be proposed as
  confirmed game mechanics, and low-confidence or unverified OCR cannot become observed
  gameplay evidence. Only lessons that pass the supervisor gate with source references,
  confidence and evidence are promoted to trusted Campaign Advisor context; revisions and
  rollback remain available.
* **Real gameplay evidence.** `evidence_library.recognition_review()` separates verified
  from unverified/unknown-confidence OCR, reports recognition and simulator-coverage
  weaknesses, and maps evidence categories to exercises. Unverified OCR is never recorded
  as an established fact.
* **Future Linux worker protocol.** `lwc/worker_protocol.py` defines local JSON job/result
  envelopes with SHA-256 checksums, POSIX-style relative layout, canonical version
  `0.1.0`, knowledge format version `1` and a knowledge snapshot validator. It has no
  network code. The Zorin machine **Wimblton** is a planned target only; local
  verification passes and no remote deployment has been done. Linux idle detection is
  not implemented yet, so idle-only mode waits with an explicit reason on Linux until an
  idle source is added.

Measured sustained offline benchmark (`scripts/continuous_learning_benchmark.py
--iterations 8`, temporary folder, local only, JSON in
`docs/continuous_learning_benchmark.json`, 2026-12-17):

* Phase 1: 8 iterations in 22.1 s, CPU 5.23 s (23.7% of wall time including CPU-guard
  waits), peak RAM 33.5 MB, 8 checkpoints, DB growth 1.18 MB. Duplicate Start refused.
* Recovery after simulated unexpected shutdown: 1 interrupted cycle recovered at
  checkpoint `auto-cycle-1-iter-8`, resumed and completed 2 more iterations (10 total).
* Final: total CPU 6.59 s, peak RAM 33.7 MB, database 0.055 -> 1.238 MB (+1,241,088 bytes,
  10 campaign DB files), 10 supervisor assessments with 1 genuine-improvement verdict,
  8 `not_yet` and 1 `declining` (9 unsupported or unproven claims blocked), 22 lessons
  recorded, 9 scenarios attempted, long-term campaign score 56.41 -> 66.14, objective
  50.3% -> 54.9%, overall 45.0% -> 51.3% over 4 turns; 7 incomplete mechanics labelled.
* No cycle threads or training workers remained after the run; existing campaign data
  stayed untouched because the benchmark uses a temporary data folder.

Limitations: the supervisor's baseline is the balanced policy, so scenarios where no
alternative policy beats it honestly receive `not_yet` instead of a difficulty increase.
The benchmark is a short sustained run on one Windows PC; long multi-hour runs and the
Linux worker on Wimblton are not yet tested (see the worker endurance benchmark in the
Distributed Training Worker section). Strategy comparison uses the offline simulator,
so results are practice values, not promises about the real game.

#### Learned policy from experience (2026-12-17)

Why the earlier academy showed little improvement: strategy selection only compared
five fixed, hard-coded policies, and the supervisor evaluated the same fixed heuristic
on every unseen seed. Text lessons and decision replay did not influence the next
action. The new `lwc/policy.py` adds a genuine learned policy:

* A linear Q-function over 42 state-action features learns from epsilon-greedy
  self-play episodes in the offline simulator. Transitions are stored in
  `policy_experience` (capped at 600 rows per owner/scenario) and replayed for
  Q-learning updates. `policy_model` stores versioned weights with one active model
  per scenario; `policy_training_run` stores each training session.
* Training warm-starts from the active weights and promotes a new version only when a
  fixed held-out validation seed set improves. Training (`500000+`), validation
  (`600000+`) and held-out test (`800000+`) seeds are disjoint; the supervisor
  baseline (`700000+`, fixed balanced policy) and unseen evaluation seeds (`1000000000+`)
  are untouched. The independent supervisor accepts `strategy="learned"`, records the
  model version, and keeps every blocker, challenge and knowledge-promotion guard.
* `autonomous.run_iteration()` refines the policy after assessment and includes the
  learned policy as a candidate in `_choose_strategy()` once a model is active.

Measured with `scripts/learning_benchmark.py` (`docs/learning_benchmark.json`, 13
scenarios, normal difficulty, 12 turns, 4 experience rounds x 3 generations, 5
held-out seeds each, temporary local data only):

| Metric | Value |
| --- | --- |
| Learned policy average score | **84.45** |
| Balanced baseline average score | 76.33 |
| Best fixed policy (oracle per scenario) average | 77.83 |
| Learned beat balanced / matched or beat best fixed | 10 / 13 and 10 / 13 |
| Held-out score rose between experience rounds | 8 / 13 scenarios |
| Independent supervisor verdicts | 9 `genuinely_improving`, 4 `not_yet`, 0 `declining` |

Held-out learning curves (round 1 -> round 4): resource_management 41.9 -> 53.7,
offensive_planning 24.5 -> 57.6, combat_simulation 79.5 -> 91.4, diplomacy
61.2 -> 65.3, long_term_strategic_planning 92.4 -> 94.2. Three scenarios stay
within about one point of the balanced baseline and three still receive `not_yet`
under the supervisor's fresh-seed baseline. Learned weights are practice knowledge,
not game facts. Development details are in `docs/DEVELOPMENT_NOTES.md`.

#### Experience memory and revisiting

Every practice step records chosen action, alternatives, reasoning, expected outcome,
actual outcome, mistakes, score, confidence and outcome status in the training campaign
database. **Decisions & Outcomes** shows them and an experience replay list. **Extract /
refine lessons** builds experimental lessons with evidence count, success/failure counts,
confidence and versioned revisions. **Revisit decisions** re-reads old decisions against
current lessons and stores a reassessment note without changing original outcomes. No
neural-network retraining is used.

#### Independent Training Supervisor

The supervisor in `lwc/supervisor.py` runs independent checks and challenges conclusions:
progress, repeated mistakes, thin or over-optimistic reasoning, unsupported certainty
without visible evidence, unknown actions, ruleset accuracy/pin, unknown or estimated
ruleset topics, explicitly incomplete mechanics, real-evidence coverage gaps, measured
improvement (refused with fewer than 4 evaluations), lesson gating and recommended new
exercises. Findings, challenges with verdicts, gate decisions and reports are stored and
shown in the **Supervisor** section. Weak lessons are marked `challenged` and blocked.

#### Controlled knowledge transfer

Five categories stay separate: confirmed game mechanics, observed gameplay evidence,
experimental strategies, unverified hypotheses and validated strategic lessons. Only
`validated_strategic_lessons` can be promoted, and only when the supervisor endorses it
(and promotion is requested), with at least **3** evaluated decisions, confidence
**>= 0.65**, more successes than failures and source decision references. Knowledge items
keep revision history. **Rollback** removes a promoted item from trusted knowledge and
returns the lesson to endorsed state without deleting history. Only active promoted
validated lessons are appended to Campaign Advisor context as labelled advisory practice
lessons; otherwise advisor output is unchanged.

#### Automatic evidence collection

During passive Live Recon, useful manually opened panels are copied to the evidence
library and logged with provenance: Army Information/composition, Military production,
Diplomacy/Coalition, Espionage, Economic information, Province Administration, Research,
Construction, Stock Market, Battle reports and Geographic views. Files are classified,
deduplicated by SHA-256 and perceptual dHash, limited by count/size, rejected when they
are browser/homepage/unknown content, and searchable by text, category, screen, campaign
and session. `simulator_hints()` maps evidence coverage to practice areas and states that
coverage is not accuracy proof. The **Evidence Library** section shows search results,
provenance and coverage hints.

#### Performance and independence

Training is CPU-first with one low-priority background worker, automatic turn-limit
clamping and checkpoint retention. GPU inference is disabled and no model is loaded; the
idle-only GPU option is stored for optional future use. The offline simulator is plain local
Python with a prepared future Linux-worker boundary; no remote worker or network service
is configured now. Screenshots: `docs/training_status.png`,
`docs/training_exercises.png`, `docs/training_decisions.png`,
`docs/training_performance.png`, `docs/training_lessons.png`,
`docs/training_supervisor.png`, `docs/training_knowledge.png`,
`docs/training_evidence.png`, `docs/training_resources.png` and
`docs/workspace_sidebar_training.png`.

### Distributed Training Worker (2026-12-17)

The Training Academy now has a standalone offline worker for Windows and Linux.
All work is local. **Wimblton is not deployed, copied or changed.**

#### Components

* `lwc/worker_runtime.py`: explicit worker authorization token (stored as a
  hash; plain token shown once), single-worker process/thread lock, heartbeat,
  monitor thread, start/pause/resume/stop/recover, stale-lock cleanup, isolated
  one-iteration verification and worker status text. A worker refuses to start
  without authorization. The persistent loop uses the existing autonomous cycle,
  adaptive curriculum, long-term simulations, supervisor, checkpoints and local
  experience databases, so training continues when Windows is offline.
* `lwc/worker_cli.py` and package launcher `lwc-worker`: commands `authorize`,
  `status`, `verify`, `start`, `run-forever`, `pause`, `resume`, `stop`,
  `recover`, `sync ...`, `retention ...`; `--json` and `--data-dir` options.
  SIGINT/SIGTERM trigger clean shutdown.
* `lwc/resource_monitor.py`: CPU from `/proc/stat` (with Windows fallback), RAM
  from `/proc/self/statm` (RSS), idle detection using `xprintidle`, GNOME/Mutter
  D-Bus `GetIdletime` then gnome-screensaver D-Bus, with an explicit reason when
  no idle source is available; Linux `nice` priority get/set; CPU/RAM throttling;
  health checks; optional `nvidia-smi` availability only. **No GPU model is
  loaded; simulation stays CPU-first.**
* `lwc/sync.py`: signed versioned JSON exchange packages in a user-chosen local
  shared folder. No socket, server, port or shared writable SQLite database.
  HMAC-SHA256 signatures from a pairing code, SHA-256 package and payload
  checksums. Package types: validated strategic lessons, supervisor findings,
  training progress, versioned ruleset updates, selected gameplay evidence and
  knowledge revisions. Rejects duplicate and stale sequence packages, ignores
  interrupted `.part` files, quarantines corrupted/tampered/version-mismatched
  packages, refuses unauthorized senders, records conflicts, and supports
  package rollback, local-rollback preservation and remote-rollback propagation.
  Evidence keeps OCR trust labels. Received scripts or code are never executed.
* `lwc/maintenance.py`: retention settings and status, cycle row archival into
  `academy/archive/cycle_archive.db`, inactive campaign DB archival into
  `academy/archive/campaigns/` with registry path update, archive trimming and
  sync-log pruning. The autonomous runner applies retention every 25 iterations.
* `lwc/ui/training_center.py`: eleventh **Training Worker** section under
  Training Academy (top-level tab count stays 16). Shows authorization,
  availability, training status, current exercises, resources, last sync,
  pending lessons, supervisor findings, errors/recovery, and has Authorize,
  Start, Pause, Resume, Stop, Recover, Import/Export sync and Retention controls.
  A sidebar **Training worker** shortcut opens this section.
* `scripts/worker_endurance_benchmark.py`: longer standalone-worker endurance
  run (CPU, RAM, DB growth, checkpoints, recovery, learning, supervisor, repeated
  failures, unseen-scenario seeds, retention).
* `scripts/build_linux_worker_package.py`: builds the portable tar.gz and
  verifies it locally by extracting to a temporary folder and running worker
  verification. It checks manifest hashes, archive safety, launcher permissions,
  no service/system changes and no network modules in the package.

#### Measured worker endurance benchmark

`scripts/worker_endurance_benchmark.py --iterations 16 --max-cpu 60` in a
isolated temporary folder on the Windows PC; JSON in
`docs/worker_endurance_benchmark.json`:

* Limits: max CPU 60%, max RAM 300 MB, daily 60 min, checkpoint every iteration.
* 16 iterations in 20.379 s; CPU 10.923 s (53.6% of wall time); peak RAM 35.2 MB;
  16 checkpoints; live DB growth 1.805 MB; 4 long-term turns. Duplicate worker
  start refused.
* Simulated shutdown: 1 interrupted cycle recovered and resumed for 2 extra
  iterations (18 total; checkpoints 16 -> 18).
* Final: total CPU 12.329 s, average iteration 0.972 s, peak RAM 36.4 MB, live DB
  growth 2.031 MB across 18 campaign DB files, 18/18 iterations checkpointed,
  latest checkpoint restored successfully.
* Learning: 9 scenarios attempted, 46 lessons recorded, 1 genuine improvement,
  1 difficulty increase. Long-term score 56.41 -> 66.14, objective 50.3% ->
  54.9%, turns 0 -> 4/48.
* Supervisor: 18 assessments (1 `genuinely_improving`, 16 `not_yet`, 1
  `declining`), 17 non-genuine/blocked claims, 36 unseen evaluations over 36
  unique seeds, seen-seed reuse refused. Repeated non-genuine run: 17; repeated
  mistakes: none recorded.
* Unseen scenarios measured honestly: 1 iteration had positive score and
  objective; average unseen score went 79.9 -> 58.9 (change -21.0) across
  mixed/difficulty-raised scenarios, unseen average objective 61.61%. The
  supervisor therefore keeps most claims blocked instead of reporting
  unproven improvement. This is a limitation of the short benchmark, not a
  claimed learning gain.
* Retention: archived 10 cycle rows; live DB 2.141 -> 1.977 MB, archive 0.219 MB,
  history preserved. No worker threads, lock or training workers left.

#### Portable Linux package (built and verified locally only)

* `dist/lwc-worker-linux-0.1.0.tar.gz` (576,965 bytes, 75 files)
* SHA-256 `185bb4eeab37d9ee81e6a2b7914b6707879c39d89d6c150136cb904aea99c46a`
  (also in `dist/lwc-worker-linux-0.1.0.tar.gz.sha256`). The earlier local build
  was 557,419 bytes, 73 files, SHA-256
  `027078bb9d93fefd51efa70265957ac628ef4eb13f63f498751d13fad9a164c1`. The
  repository package was rebuilt for this transfer from the sanitized source;
  all 12 local checks pass.
* Manifest report: `dist/lwc-worker-linux-0.1.0.manifest.json`
* Local verification: **PASS** on all 12 checks (sidecar hash, safe archive paths,
  manifest checksums, pinned version/ruleset, executable launcher, no service or
  system changes, installation notes, extracted package runs worker verification,
  no network client/server code). **Remote deployed: NO; system changes: NO.**

Installation on Wimblton (only after you approve deployment):

1. Copy `lwc-worker-linux-0.1.0.tar.gz` and its `.sha256` file to a folder you
   own on Wimblton, then check `sha256sum -c lwc-worker-linux-0.1.0.tar.gz.sha256`.
2. `tar -xzf lwc-worker-linux-0.1.0.tar.gz && cd lwc-worker-linux-0.1.0`.
   Requirements: Zorin OS with Python 3.10+ (standard library only). No service
   or system setting is installed.
3. Run `./lwc-worker verify` (isolated temporary data, no live data touched).
4. Run `./lwc-worker authorize --token YOUR-LOCAL-TOKEN`.
5. Run `./lwc-worker status`, then start training with
   `./lwc-worker --data-dir "$HOME/.local/share/LocalWarCabinet" run-forever --max-cpu 25`
   (add `--no-idle` if idle tools are not installed). Stop with Ctrl+C.
6. For sync, read `INSTALL_LINUX.txt` in the package; configure identity and
   authorize the Windows advisor with the same pairing code on both machines,
   then import/export packages through a shared folder you control.

Compatibility: Windows 11 Pro + Python 3.12 tested locally; Linux code paths
use standard library `/proc`, `nice`, D-Bus CLI tools if present, and were
exercised by Linux-compatible unit checks on Windows but not yet on Zorin OS.
The actual Linux hardware run on Wimblton is unverified until deployed there.

Security summary: local only, explicit authorization, signed/checksummed data,
no public service, no automatic execution of received code, campaign DB
isolation and promotion safeguards unchanged.

#### Deployment on Wimblton (user-approved, completed and verified 2026-12-17)

Transfer path reused: a user-configured SSH host entry with the Windows OpenSSH
client at `C:/Windows/System32/OpenSSH/ssh.exe` and `scp.exe`. Host address,
user name and key path are intentionally omitted from this repository. Git Bash
SSH could not sign the passphrase-protected key non-interactively; the Windows
OpenSSH path worked and is used by the scripts.

* Installed package: `~/.local/opt/lwc-worker-linux-0.1.0` on Wimblton.
  Launchers: `~/.local/bin/lwc-worker` and `~/lwc-worker`. Data folder:
  `~/.local/share/LocalWarCabinet`.
* Deployed package SHA-256: `2bd0ceae8216c49104b87c79d0706e62a7585781a7f589af8880d7a80bba0a9c`
  (568,188 bytes, 74 files). SHA-256 check passed on Wimblton. Local package
  checks (12) and native Zorin OS `lwc-worker verify` passed. The copy tracked
  in this repository is the sanitized rebuild described above (576,965 bytes,
  75 files, SHA-256
  `185bb4eeab37d9ee81e6a2b7914b6707879c39d89d6c150136cb904aea99c46a`).
* Linux fixes from native testing: `lwc/capture.py` no longer calls
  `ctypes.WinDLL` on Linux; launcher resolves symlinks with `readlink -f`;
  external status detects the live service process and its lock/heartbeat;
  health uses the running cycle config; added `supervisor.baseline_for`.
* User service: `~/.config/systemd/user/lwc-worker.service`, enabled and active
  with linger already enabled. `ExecStart` runs `run-forever --no-idle
  --max-cpu 25 --max-ram 1024 --iteration-sleep 0.5 --sync-inbox ... --sync-outbox
  ... --sync-interval 120`. `CPUQuota=400%` (4 of 16 logical CPUs = 25% of
  total system capacity), `MemoryMax=1G`, `MemoryHigh=900M`, `Nice=10`,
  `LWC_DISABLE_GPU=1`. Existing Linux services and projects were not changed:
  `local-art-studio*`, `smutt-*` and other user services stayed active.
* Live measurements: service active and healthy; 60 iterations and 60
  checkpoints in cycle 3; measured 10-second CPU sample 2.67% of total system
  capacity; cycle average 2.78% to 3.01% of total; systemd memory 47.4 MB,
  peak 55.2 MB; GPU detection present but `models_loaded=False`; no GPU
  inference. Live crash test: `kill -9` of the service process, systemd
  restarted it, the same cycle 3 resumed with `recovered_stale=1`,
  `resumed_from_saved=True`, iterations and checkpoints kept, health healthy.
* Live retention created `academy/archive/cycle_archive.db` and archived 43
  inactive campaign database files under `academy/archive/campaigns/`.
* Linux endurance benchmark (`docs/wimblton_endurance_benchmark.json`, 20
  iterations in an isolated temporary folder, max CPU 25%, max RAM 1024 MB):
  PASSED all 12 measures. 20 iterations in 29.736 s; CPU 7.463 s (25.1% of
  wall, single-core figure; equals 1.57% of 16-CPU total); peak RAM 32.4 MB;
  20 checkpoints; DB growth 2.25 MB; simulated shutdown recovered 1 interrupted
  cycle, resumed +2 iterations (22 total, 22 checkpoints), latest checkpoint
  restored; retention archived 12 cycle rows, live DB 2.594 -> 2.391 MB,
  archive 0.262 MB, history preserved; no leftover workers.
* Matched evaluation: the supervisor now compares only observations with the
  same scenario and the same difficulty. The benchmark groups unseen
  evaluations by (scenario, difficulty) and compares first half vs second half
  inside each group. In the 20-iteration Linux run: 9 matched groups, 44
  evaluations, score change 0.00, objective change 0.00, 0/9 groups improved;
  mixed-scenario average was -17.18 (not used for improvement claims). The
  supervisor correctly kept improvement claims blocked (20 `not_yet`, 1
  `declining`, 1 `genuinely_improving`; no matched gain proven).
* Automatic authenticated sync: pairing configured on both computers
  (`windows-advisor` / campaign_advisor and `linux-wimblton` / training_worker)
  with the same local pairing code. The Linux worker runs a signed sync cycle
  every 120 seconds into `academy/sync/inbox` and `academy/sync/outbox`. On
  Windows, `scripts/wimblton_sync.py --once` uses SSH only as transport, copies
  packages through `.part` temp names, imports only validated signed packages,
  and exports only changed packages. Windows scheduled task
  `LocalWarCabinet-WimbltonSync` runs `scripts/wimblton_sync_task.cmd` every
  5 minutes; test run completed with `Last Result: 0`. First live cycles
  exchanged 6 packages each way with 0 quarantined, 0 rejected, 0 unauthorized.
  The task logon mode is `Interactive only` (runs while the signed-in Windows user is logged
  on). No writable SQLite database is shared; no remote script/code is executed.
* Windows-side controls: Training Academy -> Training Worker now has
  `Remote status`, `Remote start`, `Remote pause`, `Remote resume`, `Remote stop`,
  `Remote recover` and `Sync with Wimblton now`. Each remote action sends one
  fixed command over SSH; unknown actions are rejected before any call.

### Intelligence Center (new)

One page collects and reviews everything the app knows.

1. Open the **Intelligence Center** tab.
2. Choose your game window. Press **Start Intelligence Recording**.
3. Play normally: open Province Administration, army panels, espionage reports, diplomacy.
   The app only takes screenshots. It never clicks, scrolls or sends keys.
4. Press **Stop & Analyze**. Each kept screen is read once, on this PC, with OCR first and the
   vision model only when you press **Read with AI**.
5. Review the extracted rows. Double-click a value to correct it. Press **Approve and save**.
6. The advisor, the dashboard and the chat now use the approved records.

You can also add screenshots without recording:

* **Upload screenshots** (PNG, JPG, JPEG, BMP, WebP, many at once), or
* drag files from Explorer onto the window, or
* **Paste image** from the clipboard (Ctrl+C on a screenshot, then the button), or
* **Capture current screen** for a single shot of the selected window.

During recording the toolbar shows elapsed time, frames kept, meaningful changes, skipped
duplicates, storage used and the selected window. **Cancel** stops and deletes that session.

### Updating game data

Replace or edit `lwc/data/cow_rules.json` (or `s1914_rules.json`), then use
**Settings → Reseed game database**. No code change is needed.

---

## 5. What was actually tested (updated 2026-12-17)

Automated checks — `python run_tests.py` on 2026-12-17:

```
TOTAL 1658/1658 checks passed across 23 test files
  test_training        232  separate training DBs and 13 scenarios; controls, checkpoints and
                            recovery; decisions/outcomes/replay/revisits; supervisor checks,
                            challenges, gating and improvement; knowledge categories,
                            promotion, revision history, rollback and advisor context; live
                            evidence collection, dedupe, search, provenance and hook;
                            designations and passive authority; resource limits; Training
                            Academy UI, sidebar and workspace mode
  test_autonomous      106  learned policy from experience (features, isolated seeds,
                            Q-learning with replay, version gate, supervisor unseen eval);
                            strategy alternatives and long-term simulation; full autonomous
                            cycle, adaptive curriculum and difficulty gating; weakness
                            priorities with real evidence and unverified OCR; independent
                            supervisor baseline, unseen seeds, blockers and challenges;
                            practice-only/OCR knowledge guards; pause/resume/stop, RAM, idle
                            and daily limits, checkpoints and recovery; portable worker
                            protocol and checksums; Continuous Learning UI
  test_worker           110 Linux/Windows resource monitor and Linux idle paths; standalone
                            worker authorization, lock/heartbeat, controls, recovery and CLI;
                            signed sync packages, conflicts, rollback, changed-only export and
                            security; retention and archival; live deployment protocol and
                            remote SSH controls; matched evaluation; Training Worker UI;
                            Linux package build and local verification
  test_strategy        103  offline knowledge coverage/sources/gaps, unified recommendations
                            with five strategic checks, agreement guard, three briefing levels,
                            consolidated requests, read-only integrity audit with injected
                            problems preserved, real vs synthetic evidence, guided validation,
                            reliability/recovery/retention, briefing UI and sidebar/workspace
  test_military_intel   95  identities, real ARMIES OCR, memory, threats, requests, UI
  test_army_detail      50  detail panel parser, OCR validation, composition events,
                            combat assessment, strategic guards, search/sort/edit UI,
                            guided import and Combat Calculator loading
  test_geography        67  schema v9 check (geography), map memory, pan/zoom matching,
                            duplicate detection, ownership changes, same-count sightings,
                            coverage, planning guards, Strategic Map UI, integration
  test_economy          81  schema v9, recognition/rejection, verified top-bar identities,
                            Stock Market offers/trades/spending, province rows/queues,
                            history, confirmed protection/conflicts, disruptions,
                            forecasts, planner/compare, strategic posture, guided
                            collection, Economic Intelligence UI and sidebar/workspace
  other 15 files       821  all earlier engine, capture, intel, live, workspace,
                            command center and hidden-process regression checks
```

Linux verification (2026-12-17, Zorin): the changed modules pass on Linux
(`test_training` 232/232, `test_autonomous` 106/106, `test_worker` 110/110,
`test_strategy` 103/103). The complete Linux run gave 1628/1661 because 33
Windows-only checks fail on Linux (window capture API, work-area calls, browser
window selection) or differ in Tesseract OCR output; they are unchanged from the
Windows-verified baseline and were not caused by the learning changes.

### Real game test (one live screen, 2026-12-13 15:20)

The game was open for a short time. The app found two real windows:

```
ww2.exe             Call of War                       2560x1440
msedgewebview2.exe  Call of War - Game 10,984,029      2560x1411
```

The WebView2 window was captured with `PrintWindow` in 0.05 s. What was read:

| Test | Result |
| --- | --- |
| OCR of the full map (2560x1411) | 10.4–16 s. Read most province labels (CLEVELAND, PITTSBURGH, HARRISBURG, PHILADELPHIA, CHARLESTON) and the selected province morale `63%`. |
| Vision on the full map at 1024 px wide | 20 s, **0 provinces**. Map labels are too small. |
| Vision on the full map at 1536 px wide | 47 s (queued), **0 provinces**. Same failure. |
| Vision on the bottom province panel (crop) | 7.7–8.5 s warm, correctly returned `SPRINGFIELD, morale 63%, relation self, confidence 0.9`. |
| Day and stockpiles on the map | Not read by the model. The top bar shows `21k`, `15k`, `11k`, `963`, `302`; the model returned null after the prompt fix. The text reader still reads these as raw numbers. |
| Armies | The map stacks were not read as armies. Two unit counters with `1` were visible but too small for the model. |

Recognition errors found and fixed in this pass:

1. **Map read as an empty screen.** The 1024 px image was too coarse. Default image width is now 1536 px, and a selected province panel can be analysed as a crop (Visual Check → tile, or the changed-region path).
2. **Daily production used as stockpiles.** The model returned `4308` for four resources. The prompt now says: if the top bar is not visible, all resources are null.
3. **Province table parsed from the map.** The map contains the words "daily production" and "morale", so the classifier called it Province Administration. The classifier now needs the table title or at least three morale rows, counts place names, and chooses Strategic Map for the map view.
4. **OCR noise became province names.** Lowercase and mixed-case fragments (`sam ssoem`, `TouNdsTow`, `be Au`) are rejected. Capitalised labels are kept as low-confidence "seen on the map" rows and still need your approval.
5. **Thousands separators.** `+4,308` was read as `4.308`. Numbers with one separator and three digits are now read as thousands.

### Recording and collection performance (measured)

| Step | Measured |
| --- | --- |
| Recorder, 8 s on a static window | 10 window captures, 1 frame kept, 9 duplicates skipped, 82 KB, **no model calls** |
| Stop and read 1 frame | 4.6 s (OCR + classify + parse) |
| Upload a real 2560x1411 game screenshot | OCR 10.6 s, classified Strategic Map 0.76, 9 province rows, approved into the database |
| Second Analyse on an unchanged screen | 25.7 s first read → **0.31 s** from cache, no model work |
| Vision, warm, province panel | 7.7–8.5 s total (load 0.0–3.4 s, generation 2.9–6.6 s) |
| Vision, 4096 context vs model default | 76.9 s → 7.5 s (10.3×), VRAM 5.51 GB → 3.57 GB |

Recording does not run the vision model. Reading happens after you stop, one screen at a time, with a
progress line and a cancel button. In this static test one frame was kept; a real play session changes
the screen often and keeps more.

End to end on a synthetic screenshot (`scripts/make_fixture.py` → `scripts/smoke_pipeline.py`):

* Window capture works: `PrintWindow` captured the app's own window (screenshots above).
* OCR read the panel text and percentages. Numbers on the resource bar were partly wrong
  (`money 22300` read as `223`), which is why the vision model is the primary reader and
  OCR is a cross-check.
* Vision model `qwen3-vl:4b-instruct` read both armies, unit types, counts, levels, hitpoints,
  province morale 47%, terrain plains and three diplomatic relations from the image.
  One full call took 173 s while the model had to load; a warm call is 5–20 s.
* The rules engine turned that into 3–4 prioritised recommendations with evidence, action,
  benefit, risk and confidence, and a 120-run battle simulation (win 100%, median 5 rounds).
* The combat calculator computed the same battle in the UI and printed every rule it used.
* Campaign memory stored 6 intel rows, and change tracking is exercised by the second observation.

Screenshots of the dashboard, intelligence tab, economy tab, combat tab, settings and overlay
were taken from the running app (`lwc.ui.app --selftest ...`).

**Not tested, and therefore not claimed:** a full live play session. The game window was open only
briefly. One real map screen and one real province panel were analysed, but no battle panel, no
Province Administration table and no espionage panel from the real game were available. Those two
parsers are tested against text that follows the game layout (see `tests/test_intel.py`), not against
real captures. Recognition accuracy in a real match is therefore unverified.

---

## 6. Known limitations

* **Supremacy 1914 is partial.** Timing, size factors and morale rules are in the database, but
  per-unit damage values are not published in machine-readable form. The app does not invent
  them; the calculator asks you to enter values from the in-game unit panel.
* **Vision is best effort.** The strategic map at normal zoom is not readable by the 4B vision
  model, even at 1536 px. The map is read by OCR labels and the province panel; use the province
  panel or zoom in for reliable numbers. Every item carries a confidence value and a class
  (observed / inferred / unknown); correct anything wrong by double-clicking.
* **OCRed map labels can be cut.** `PITTSB` and `WASHING` were kept as low-confidence rows.
  They are never merged into a known province automatically; discard them in review.
* **Drag and drop** uses a Windows message hook. It compiled and loaded, but a real drop from
  Explorer was not exercised in an automated test.
* **Hidden information stays hidden.** The app never guesses an enemy army it cannot see. Old
  sightings are marked OLD after 6 hours of no new sighting, and are never assumed to stay put.
* **Military OCR has limits.** On the three real ARMIES frames, health is correct for
  25/27 rows; the 37th's `171/30` is invalid and left blank. Speed is exact for 20/27 rows;
  7 plausible-but-conflicting readings are left blank and flagged (0 wrong guesses).
  Unread or ambiguous fields are never guessed; correct them with **Edit selected...**.
  No real individual Army Information panel screenshot exists yet, so detail-panel OCR
  accuracy is unverified; the detail parser is tested on synthetic text and the guided
  collection tab tells you exactly which panels to open and import manually. The ARMIES
  list has no unit type, level or owner columns, so composition requires that panel and
  becomes a named information request. Map counters rarely associate with a province
  (1/23 across the two real captures); two same-count counters in one view are kept
  separate, and counters across different views are still unidentified sightings until
  confirmed. Combat estimates use only visible units and the local versioned ruleset;
  hidden forts, reinforcements and random combat rolls remain uncertainty. Possible
  split/merge hints are never confirmed without player review. Coalition identities and
  aliases require player confirmation before use.
* **Strategic Map positions are relative, not world coordinates.** They come from
  province labels seen together in a map view, normalised by label height. A province
  with no co-visible anchor stays in the **Position not established** band. Only two
  real map captures were available for evaluation; more views, zoom levels and regions
  need their own checks. Ownership, victory points, production, infrastructure and
  fortifications are only stored when read from a panel or confirmed manually; map labels
  alone never invent them. Protected territory follows the Command Center's active
  agreements and instructions. Geographic planning is advisory and separates observed
  threats from hypothetical scenarios.
* **Training results are practice signals, not game facts.** The offline simulator simplifies
  hidden units, fog of war, full combat rounds, building slots, queues, research blueprints,
  Stock Market depth, weather and human diplomacy. Practice values are labelled and are not
  official costs or times. Auto practice uses a simple deterministic heuristic; some
  scenarios finish below their objective target and the supervisor recommends repeats.
* **Lesson confidence is a simple evidence ratio**, not a calibrated probability. Promotion is
  deliberately conservative; weak lessons stay challenged and never reach the advisor.
* **Evidence coverage is not accuracy proof.** The evidence library shows which simulator
  areas have real screenshots, but panel recognition still needs manual ground-truth review.
* **No automatic game participation exists.** Call of War remains passive and advisory; the
  future authorized test-environment hook is only a prepared boundary.
* **Training resource use is local and CPU-only.** No idle-GPU model is loaded. The portable
  standalone worker, signed sync, retention and Linux package are implemented and verified
  locally, but no remote Linux worker is deployed (Wimblton is a planned target; deployment
  needs your approval) and no authorized game test adapter exists.
* **Model speed depends on VRAM.** With other programs holding 7 GB of the 8 GB card, generation
  is ~10 tokens/s. Release GPU memory from Settings if the game feels slow.
* Doctrine numbers are estimated (wiki images).

## 7. Compliance

No game-client modification, no memory or process manipulation, no automated clicking or order
submission, no anti-cheat bypass, no external network traffic, no telemetry, no cloud inference.
Screenshots are written to `%LOCALAPPDATA%\LocalWarCabinet\captures` and pruned to the newest 120.
The Training Academy uses offline simulations only. Automatic evidence collection copies panels
that you manually open during passive Live Recon. Live campaigns stay passive and advisory;
no automated participation in Call of War is implemented.

Read the current Bytro terms before you use any third-party tool with your account. This app only
reads your own screen and gives text advice, but the decision and the responsibility stay yours.
