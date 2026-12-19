# Live Strategic Reconnaissance - Feasibility, Design and Roadmap

Date: 2026-12-16
Status: assessment only. No production code changed. No software installed. No model downloaded.

Input: real Call of War recording session `20261216-105929`. It holds 11 kept frames
(1908 x 951, PrintWindow), 162 captures and 151 rejected duplicates in 163 s.
The project `evidence/` folder does not exist yet, and the campaign database has
0 `intel_record` rows. Nothing from this session was saved as confirmed data.

---

## 1. What the real session shows

I ran the current reader on all 11 frames. I looked at each frame and compared the
image with the OCR text and the records.

| Frame | What the screen really is | Classifier said | Records made |
|-------|---------------------------|-----------------|--------------|
| 1 | Strategic map, no panel | unknown | 0 |
| 2 | Espionage Headquarters, Reports panel open | strategic_map | 6 false map provinces |
| 3 | Province Administration table | province_admin (correct) | 13 records, almost all false |
| 4 | Strategic map, no panel | unknown | 0 |
| 5 | Strategic map + Armies panel | strategic_map | 6 records, false |
| 6 | Strategic map + Armies panel, scrolled | strategic_map | 15 records, false |
| 7 | Strategic map + Armies panel, scrolled | strategic_map | 20 records, false |
| 8 | Strategic map, Espionage hover | unknown | 0 |
| 9 | Stock Market, All Offers | strategic_map | 1 record, false |
| 10 | Stock Market, My Trades | unknown | 0 |
| 11 | Strategic map, no panel | unknown | 0 |

Results: 5 frames unknown, 4 panels named `strategic_map`, 1 `province_admin`.
No frame was read with the vision model. No frame became usable campaign knowledge.

### 1.1 Root cause of the false Province Administration records

Frame 3 is a clean Province Administration table. The image clearly shows:

`Bloomington 10 68% +1,134 +1,134 +113`, then Champaign, Chicago, Des Moines, Gary,
Jefferson City, Jonesboro, Kansas City, Milwaukee, Peoria, Rockford (IL).

The parser failed for three chained reasons.

1. **Full-frame OCR breaks the table into loose lines.** The table is a light panel
   with dark text, but OCR runs on the whole window (dark map, icons, top bar).
   The best pass gave `Bloomington` on one line, `68:` on another line, and
   `+1134 +1134 +113` two lines below. `parse_province_admin` needs a name and a
   number on the same line (or a percent alone on the next line). It found fewer
   than 2 rows.
2. **The fallback is wrong for a table screen.** In `collect.records_from`, when
   fewer than 2 rows are found, a `province_admin` screen falls back to
   `mapread.find_provinces(text)`. That parser looks for any capitalised line
   and turns it into a province with `attribute = "seen"` and `value = "on the map"`.
   That is why most records said "on the map".
3. **Nothing excludes the game chrome or heading words.** The false names come
   from fixed UI areas:
   - `Abledorf Linkier` = the Governor name in the top-left player bar.
   - `TRATION` = the second line of the broken title `PROVINCE AD` / `TRATION`.
   - `PROVINCES` = the tab label.
   - `SPY MISSIONS`, `POLITICAL RELATIONS`, `ALL OFFERS`, `MOVING`, `REFUELING` =
     panel headings or status labels read in other frames.

The map fallback also produced noise like `Giexpive`, `Bisuancr`, `Woxxearoris`
and `Sioux Cit`. These are OCR fragments of real map labels, saved with the same
confidence as clean names.

### 1.2 Screen classification errors

- `classify.py` uses word signatures on full-frame OCR text. The menu words are
  often unreadable in noisy OCR, so 5 of 11 frames got `unknown`.
- The rule `place_names >= 6 -> strategic_map` fires on any 6 capitalised words.
  The map behind an open panel supplies those words, so Armies, Stock Market and
  Espionage Headquarters became `strategic_map`.
- There are no signatures for panel titles that are actually on screen:
  `ARMIES`, `STOCK MARKET`, `PROVINCE ADMINISTRATION`, `INTELLIGENCE REPORT`,
  `MY TRADES`, `ALL OFFERS`.
- `Espionage Headquarters` and `SPY MISSIONS` scored 5 points but lost to the
  map rule at 8 points.

### 1.3 OCR cost

| Run | Time |
|-----|------|
| Full window, current 4-pass reader (2 polarities x 2 page modes) | 6.3 - 7.5 s per frame |
| Province panel crop, inverted, 2x, psm 6 | 2.7 s |
| Province table body crop, psm 11, word boxes | 1.3 s |
| One table row, name and number cells, psm 7 | 0.5 s |

The 4-pass full-frame read costs about 80 s CPU for 11 frames. It is too slow for
a screen that changes every few seconds. Word-box OCR (`image_to_data`, which
pytesseract already supports) gives x/y positions to rebuild table rows without
any new library. In a test on the table body it gave 130 words in 1.27 s, but
small text was still misread (`Sleomington`, `crown`, `cries`). OCR alone will
not make this table reliable. It needs panel crops, per-cell reading, a known
name check, and an opt-in vision second opinion for unreadable rows.

### 1.4 The OCR text overflow

In `intel_center.py`, `_select_pending` does:

```
self.review_status.configure(text=detail[:300])
```

`detail` is the raw OCR text with newlines. `review_status` is a one-line `Label`
with no `wraplength`, packed under the buttons. A 300-character text with
newlines grows to many lines, pushes the layout and spills below the review
controls. `record_status` in the toolbar has the same risk with long messages.

Smallest fix: keep `review_status` to one short status sentence. Show raw OCR
text only in a fixed-height, read-only `Text` widget with a scrollbar (for
example a collapsible "What the reader saw" box under the extracted list).

---

## 2. Feasibility: how much already exists

### 2.1 Already implemented

| Capability | Where | Notes |
|------------|-------|-------|
| Read-only window capture | `capture.py` | PrintWindow, screen-crop fallback; never sends input |
| Capture loop with interval | `recorder.py` | 1.0 s default; runs off the UI thread |
| Near-duplicate rejection | `recorder.dhash`, `is_duplicate` | 151 of 162 captures rejected cleanly |
| Changed-region box | `capture.changed_box`, `fingerprint`, `difference` | Pixel box saved per frame |
| Frame storage + index | `recordings/<session>/index.json` | Path, time offset, hash, change box, size |
| OCR | `ocr.py` | Four passes, numbers, percentages, resources |
| Screen classifier | `classify.py` | Text signatures, confidence, alternatives |
| Parsers | `reports.py`, `mapread.py` | Province table, espionage merge, map labels, resources |
| Vision model (opt-in) | `vision.py`, `collect.vision_records` | JSON schema, confidence, evidence_class, crop box |
| Intel store with history | `intel.py`, `db.py` | Stale marking, manual confirm, source/screen/notes/data |
| Coverage and gaps | `intel.NEEDS`, `missing`, `completeness` | Guides the next screen to open |
| Advisor and chat | `advisor.py` | Uses stored records, shows missing info |
| Model unload controls | `ollama.py` | `keep_loaded`, `unload`, context check |
| Monitor mode | `ui/app.py` `toggle_monitor` | Timer + fingerprint change -> full analysis |
| M1 evidence and scoring | `evidence.py`, `m1score.py` | Confirmed vs draft, reports |
| Tests | `tests/`, `run_tests.py` | 220 checks |

So the pieces exist. What is missing is the **event-driven loop that connects
capture to reading and to structured campaign knowledge while the user plays**,
plus a provisional/confirmed split that protects verified facts.

### 2.2 Reusable with modification

- `Recorder`: add an `on_change(frame_path, image, change_box)` callback and a
  pause/settle rule. Keep the duplicate filter as is.
- `classify`: add panel-title signatures and a rule that a panel title beats
  background map words. Add a "panel detected" gate: when a panel is open, read
  the panel, not the map behind it.
- `reports.parse_province_admin`: rebuild on word boxes and cells, use a fixed
  panel crop, reject chrome and headings, require a valid row grid.
- `mapread.find_provinces`: restrict to the map viewport, match against known
  province names, drop the "any capitalised line" rule, keep "label only" records
  low-confidence and provisional.
- `intel.add`: add protected confirmed rows, provisional status, conflict rows,
  provenance, per-kind freshness.
- `advisor`: answer questions from the province graph; label each fact as
  confirmed, provisional, inferred, stale or unknown.
- `IntelCenter`: live controls and live counters; raw-text box.

### 2.3 Missing

- A live observation worker and job queue with latest-only dropping.
- Screen-region (panel) definitions and crops for each supported screen.
- Word-box table reading and row/column clustering.
- A province knowledge graph: identity, owner, buildings, morale, production,
  armies, last seen, confidence, provenance, links.
- Automatic provisional writes during recording.
- Change detection with meaning (what changed since last look), not pixel diff only.
- Verification queue for low confidence and conflicts only.
- Per-type staleness rules.
- Storage retention and cleanup for recordings and crops.
- Foreground/minimised pause, CPU/GPU budgets, automatic idle unload.
- Live status UI: current screen, recent updates, pending verification, coverage,
  performance line.

### 2.4 Experimental

- Aligning map screenshots across zoom levels (feature matching on the map view).
- Screenshot mosaics and province polygons.
- Placing provinces at map coordinates without a minimap anchor.
- Automatic ownership detection from province colours.
- Automatic border/front-line inference from map pixels.

### 2.5 Not worth implementing

- Full visual map reconstruction. It is fragile across zoom, fog of war, unit
  icons and animation, and adds weight for little advice value.
- Adding OpenCV, PaddleOCR, EasyOCR or any new model. Nothing here needs them.
- Running the vision model on every changed frame. Too slow and too expensive on
  an 8 GB card that the game also uses.
- Reading game memory, injecting code, calling private game APIs, sending input.
  These break the advisory-only rule and the game terms (see section 7).

---

## 3. Map knowledge: province graph vs mosaic

**Recommendation: build a province knowledge graph first. Do not build a mosaic.**

Why the graph is the better first step:

- Province names are real, stable game objects. The advisor needs "what is known
  about Rockford (IL)", not a map image. A graph answers that directly.
- OCR noise is the main error source. A roster of already-observed province names
  lets the system match `Sioux Cit` to Sioux City and reject `Woxxearoris`.
- The graph is small: a few hundred provinces per game, a few rows each. SQLite
  already stores the campaign. No new database, no images in the model.
- Fog of war is easy to respect: a province exists in the graph only after its
  label or panel was seen. No observed province means "unknown", never "empty".
- Changes are simple: compare the new observation with the current row. If it
  differs and the current row is provisional, replace it. If confirmed, raise a
  conflict for the user.

What the graph should hold per province:

- Name (display form + normalised key), first seen, last seen.
- Owner or "unknown" (only from a province panel, army panel or clear report).
- Morale, production per hour, building list (only if seen in the table or panel).
- Armies last seen there: name, owner, units, health, state (idle/moving/attack),
  last seen.
- Confidence, observation count, evidence status (confirmed / provisional / stale).
- Provenance: screenshot path, frame time, panel crop box, reader method
  (OCR / vision / manual).

What the graph should **not** claim:

- Territory never observed.
- Borders between provinces unless the game shows them as adjacent in an
  interactive view. The map shows borders, but OCR cannot read shapes. A safe
  first version stores "seen in the same viewport as X" (weak link) and leaves
  real adjacency for a later phase. Border vulnerability answers must say
  "adjacency not yet confirmed".
- Enemy positions that are hidden by fog of war.

Optional later layer (experimental): map coverage. Track which screen area was
observed with a small grid or set of observed provinces per zoom-level bucket.
This gives "map coverage" without trying to stitch images. If alignment becomes
important, use the province labels visible in each frame and a minimap anchor
first. Feature matching (ORB/SIFT in OpenCV) would add a dependency and is not
planned.

---

## 4. Low-resource live pipeline

Target machine: Ryzen 9 5950X, RTX 3060 Ti 8 GB, 32 GB RAM.
Goal: keep the game's frame rate. One background worker. Low bursts only when
the screen really changes.

```
Capture (1 s, cheap)
   -> dHash duplicate reject (already exists)
   -> settle check: same view for 2 captures or small diff -> skip
   -> change box + screen identity (panel title strip only)
   -> select reader for that screen and the changed panel
   -> crop -> OCR with word boxes / cells
   -> parse -> validate (known names, layout, ranges)
   -> confidence -> provisional write or verification queue
   -> compare with current knowledge -> change events -> advisor refresh
```

Key rules:

1. **Screen identity from a narrow title strip, not the full frame.** OCR or
   template check only the panel title area (for example top-left of the panel).
   If a known panel title is found, that wins over background map words.
   Title OCR on a small strip costs a fraction of a second.
2. **Read only the changed region.** `change_box` exists. For a stable open
   panel, use the panel rectangle. For the map, read map labels in the map area
   only, and only after the view settles (pan or zoom stops).
3. **Latest-only queue.** Keep at most one queued job. If a new change arrives
   while reading, replace the queued job. Never build a backlog.
4. **Settle delay.** Skip transitions and animations. Read after the view is
   unchanged for about 1 s (two captures).
5. **OCR first. Vision only on request.** Keep the current default: no model
   call unless the user presses "Read with AI" or turns on an explicit
   "Use local AI for unreadable panels" option. When enabled, run at most one
   vision call per 10 s, on a panel crop, and drop the model after 2 minutes idle
   or on Pause/Stop. `ollama.py` already supports this.
6. **Pause when the game is not visible.** Pause if the selected window is
   minimised or not foreground, or when the user presses Pause. Capture is cheap,
   but no OCR or model work should run then.
7. **One shared worker for OCR.** Tesseract is CPU work. One job at a time keeps
   average CPU use low. A 1.0 s capture loop and a 0.5-1.5 s panel OCR job keep up
   with normal play; a fast scroll only updates the final settled view.

Suggested budget (to measure in Phase 1, not assumed):

- Idle map, no change: capture + hash only, well under 1% CPU.
- On a stable panel change: one crop OCR burst of about 0.5-1.5 s on one core.
- Vision off by default: 0 GPU memory for this app.
- Vision on: model loads only for a call and is released when idle.

The existing `Recorder` stayed smooth for 163 s with 1 s capture on this PC, so
capture is not the bottleneck. OCR pass count and vision calls are.

---

## 5. Verification model

Three separate ideas must not be mixed:

- **Where it came from** (provenance): screenshot, time, panel crop, method.
- **How sure the reader is** (confidence): a number from OCR/vision.
- **Who confirmed it** (human review): only a person can confirm.

Proposed states for one observed fact:

| State | Meaning | Can the advisor use it? |
|-------|---------|-------------------------|
| `confirmed` | A human checked it against the screen | Yes, as a fact |
| `provisional` | Read automatically, no conflict, reasonable confidence | Yes, but labelled provisional |
| `conflict` | New reading disagrees with a confirmed or older fact | Shown as a question, not a fact |
| `stale` | Older than its freshness limit | Shown with age and label |
| `unreadable` | Reader could not read the panel | No value stored |

Rules:

- High-confidence, clean rows may be written as `provisional` with no prompt.
- Low-confidence, odd names, or rows that fail the layout check go to a short
  verification queue. The user does not need to inspect every screenshot.
- A provisional reading **never** overwrites a confirmed value. It creates a
  conflict entry. Example: confirmed `Bloomington morale 68%`, new reading `66%`
  -> conflict "Bloomington morale: confirmed 68%, new reading 66%". The user
  decides.
- Many agreeing AI readings raise confidence only. They do not set `confirmed`.
- A fact is never confirmed by default. Automatic writes never set `confirmed`.
- Freshness by type (initial values, easy to tune):
  - army position/state: 10-15 minutes (in-game time matters more; show real time)
  - province morale/production/buildings: 1-6 hours
  - ownership: 24 hours or until a new reading
  - diplomacy: 24 hours
  - espionage report: per report date; never "fresh" just because it was read today
- Advisor answers must separate: observed now, confirmed earlier, provisional,
  estimated, stale, and unknown.

The current schema already has `confidence`, `evidence_class`, `confirmed`,
`stale`, `observed_at`, `source`, `screen`, `notes`, `data`. Add `status`
(or reuse `confirmed` + a new `provisional` flag) and put provenance in `data`
(frames, crop box, method, reader version). Keep changes additive.

---

## 6. Smallest reliable fixes for the real screens

Order of work after approval. Each step is small and keeps existing parsers.

### 6.1 Province Administration parser (smallest set)

1. **Stop the wrong fallback.** If `screen == "province_admin"` and the table is
   not readable, return no province records. Never call `mapread.find_provinces`
   for a panel screen. Mark the item "table not readable, use AI or open the
   panel again".
2. **Crop the panel first.** Detect the panel by its dark title bar or light body,
   then crop to the table area. At 1908 x 951 the table is roughly x 112-1342,
   y 240-940; derive it from the panel border, not as a hard-coded absolute box,
   so other window sizes still work.
3. **Read columns, not the page.** Use the word boxes from Tesseract
   (`image_to_data`, already available). Group words into rows by y centre, then
   assign to columns by x: name column around x 185-330, production numbers
   around x 360-565, morale around x 520-555, building icons right of x 570.
   Read the name cell alone with `--psm 7` at 2x; do not invert the light body.
4. **Reject non-province text.** In the province table reader only accept a name
   when it is not in the header area, has no digits, has 1-3 words, is title
   case, and is not a heading or UI word (`PROVINCES`, `ADMINISTRATION`,
   `TRATION`, `BUILDINGS`, `GOVERNOR`, `ARMIES`, `PROVINCES`, `MORALE`,
   `PRODUCTION`, ...). Require a valid row: a name in the name column and at
   least one readable figure in the numbers area, or a morale percent aligned
   on that row.
5. **Match known names.** Keep a campaign roster of province names seen before.
   Fuzzy-match (`SequenceMatcher` is already in `reports.py`) and correct
   obvious OCR splits. If no match and the name is unclear, mark the row
   `unreadable` or queue it; do not create a new province from a heading.
6. **Use the vision model only as a second opinion.** For a panel where OCR finds
   fewer than 2 clean rows, the "Read with AI" button (or the new live opt-in)
   sends the **panel crop** to the existing model. Its rows are provisional and
   need review before confirmation.
7. Keep the old line-based parser as a fallback for clean OCR (for example
   uploaded PNG screenshots). The new path must never produce map records.

Acceptance check on session `20261216-105929`, frame 3: no `Abledorf Linkier`,
no `TRATION`, no `PROVINCES`; either the 11 real rows with morale and production,
or a clear "table not readable" state with 0 records. Save the 11 original
frames as draft M1 cases before changing code.

### 6.2 Classifier fixes

- Add panel-title signatures: `province administration`, `armies`,
  `stock market`, `espionage headquarters`, `intelligence report`, `spy missions`,
  `my trades`, `all offers`, `buildings` (inside province admin only),
  `armies` + `idle`/`moving`, `reports`.
- Add a new screen type `stock_market` if we want to track trades; otherwise
  mark it `unknown` but label it clearly. Do not call it `strategic_map`.
- When a panel title is present, suppress the `place_names -> strategic_map` rule.
  The map behind a panel is not the subject of the screen.
- Read the title strip separately, so map words cannot drown the title.
- A cheap way to locate the changed area / panel: Tesseract word boxes on a
  downscaled frame, or a light/dark panel edge check in Pillow. No OpenCV needed.

### 6.3 Raw OCR text overflow

- `_select_pending`: show one line, for example
  `"Province Administration: 11 rows, confidence 0.7"`, not raw OCR.
- Add a read-only `Text` box (height 5-6 lines, scrollbar) for raw OCR under the
  extracted-information list, or in a small pop-up "Raw text".
- `record_status` and `review_status`: cap to one line with short text; use
  `wraplength` only for a dedicated two-line status area.

---

## 7. Game safety and terms

Local War Cabinet reads only pixels of a window the player already sees. It does
not click, send keys, read process memory, inject code, call game APIs or touch
game files. That stays.

Game terms (Call of War / Stillfront Supremacy, formerly Bytro, ToS
`§ 6 Access to the game / Illegal Interferences`) say that participants may only
use ordinary browsers plus software provided by Bytro Labs, and must not use
measures, mechanisms or software that interfere with the function or course of
the game. They also forbid excessive load on Bytro's systems. Sources:
- https://www.callofwar.com/index.php?id=274
- https://beta-api.bytro.com/index.php?id=274

Consequences for this project:

- Keep it strictly passive and local: screen capture + local OCR + local model.
- No automation, no auto-click, no overlay that draws inside the game window, no
  network requests to the game or its private APIs, no hidden information.
- No feature may depend on bypassing fog of war.
- The user runs it at their own discretion as a personal, advisory tool. The
  tool should say this once in the settings/help text, not hide it.

---

## 8. Interface: live observation mode

Keep the Intelligence Center layout and add a compact live strip instead of a
new window. Proposed controls and counters:

- Buttons: `Start Reconnaissance`, `Pause`, `Stop` (Stop keeps the session and
  its provisional findings; Cancel still discards frames).
- Status line: `Waiting for a screen change | Reading Province Administration |
  Idle (game minimised)`.
- Current screen and what was read: `Province Administration - 11 rows`.
- Live counters: known provinces, armies last seen, recent updates, conflicts
  waiting for review, last OCR time, queue size, model loaded or not.
- Tabs can stay: Pending verification (only low-confidence or conflicts by
  default, with an "show all provisional" view), Campaign intelligence,
  Map coverage, Performance.
- "What the reader saw" raw text box, fixed height, scrollable.

Minimal V1: Start/Pause/Stop, current screen, last 5 updates, count of known
provinces and conflicts, last read time, one button to open the review list.
Everything else later.

---

## 9. Phased roadmap

Each phase ends with a check on real evidence. M1 evidence rules stay: only
confirmed cases count for accuracy scores. Drafts remain drafts.

### Phase 0 - Fix the real defects (no new features)
Small, low risk. Do first, because every later step depends on clean screen ID
and the province table.
- Stop the province_admin -> map fallback.
- Province table reader: panel crop, word-box rows, numeric columns, chrome and
  heading filter, roster match, clear "unreadable" result.
- Panel-title classifier signatures; panel wins over background map.
- Raw OCR overflow fix.
- Save the 11 real frames as M1 draft cases (originals unchanged), add tests.
- Check: re-run session frames; zero false names; classifier errors listed and
  explained. No "Ablederson/TRATION/on the map" records on panel screens.

### Phase 1 - Live observation core
- Extend Recorder with on-change events, settle rule, pause on minimised/
  non-foreground.
- One background worker with latest-only queue.
- Screen readers for Province Administration, Armies, Resources top bar, map
  labels, Espionage reports. Others: screen name + "not read".
- Provisional records with provenance; confirmed records protected; conflicts.
- Live strip V1 in Intelligence Center.
- Check: a real recording session builds provisional records while playing,
  with no backlog, low CPU, no vision call by default, and no change to confirmed
  values without user approval.

### Phase 2 - Province knowledge graph and change detection
- Province table, links (same-viewport "near" first), last-seen, per-kind TTL.
- Change events: new province, ownership change, morale change, army moved,
  new enemy sighting, report added.
- Advisor answers: observed territories, where armies are, what changed, what is
  outdated, which provinces need another look; each answer states confirmed vs
  provisional vs unknown.
- Check: ask the advisor the user's listed questions after a fresh session; each
  answer cites records or says the screen to open.

### Phase 3 - Verification queue and polish
- Queue only uncertain/conflicting items; bulk "accept all high confidence" view.
- Conflict display with both values and screenshots.
- Coverage and "what to inspect next" from actual gaps.
- Storage policy: keep keyframes tied to current facts, prune old recordings,
  size caps.

### Phase 4 - Optional vision assist and map coverage (experimental)
- Explicit opt-in: vision on panel crops for unreadable panels, rate limited,
  auto-unload.
- Province-grid coverage from observed map labels.
- Evaluate whether border/adjacency inference or map alignment is worth it.

### Phase 5 - Optional mosaic/localisation (only if needed)
- Visual matching across zoom levels, if the graph and coverage show a real
  need. New dependency (for example OpenCV) would require a separate decision;
  nothing in Phases 0-4 needs it.

---

## 10. Open questions for the user

1. For Phase 0, should province table accuracy be tested with the vision model
   on the panel crop as well, or OCR only first? (Vision is opt-in and manual.)
2. Should Stock Market and Diplomacy be tracked in V1, or only map, province
   table, armies, resources and espionage? Recommendation: skip Stock Market
   for now, track Diplomacy in Phase 2.
3. How long should old screenshots be kept? Proposal: keep frames linked to
   current/confirmed facts for 30 days; prune other recordings older than 7 days
   or above 500 MB.

---

## 11. Implementation status

### Phase 0 (2026-12-16)

Phase 0 is implemented and checked against the real 11-frame session. See
`docs/PHASE0_REPORT.md` for changed files, before/after results, performance
measurements, GUI verification and remaining weaknesses.

### Phase 1 (2026-12-16)

Phase 1 live reconnaissance is implemented: live worker with latest-frame queue,
settle wait, automatic pause when minimised, provisional records with provenance,
conflict detection and review, screen log for unsupported screens, and a compact
live strip in the Intelligence Center. See `docs/PHASE1_REPORT.md`. No Phase 2
work has started.

## 12. Evidence used for this assessment

- Recording: `%LOCALAPPDATA%/LocalWarCabinet/recordings/20261216-105929/`
  (11 frames + `index.json`), plus earlier session `20261213-155031`.
- Database: `%LOCALAPPDATA%/LocalWarCabinet/cabinet.db` (campaign #8, 0 intel
  records, schema v3).
- Code read: `capture.py`, `recorder.py`, `ocr.py`, `classify.py`, `collect.py`,
  `reports.py`, `mapread.py`, `vision.py`, `intel.py`, `db.py`, `advisor.py`,
  `ollama.py`, `config.py`, `ui/intel_center.py`, monitor part of `ui/app.py`.
- Read-only experiments on frame 3: full-frame OCR timing, table crop OCR with
  word boxes, row-cell OCR timing.
- External references: Call of War ToS § 6; Tesseract table guidance and
  word-box row clustering; img2table (requires OpenCV, not adopted).
