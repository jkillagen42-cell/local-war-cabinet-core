# Local War Cabinet - Integration Guide

Source repository: `local-war-cabinet-core` (private)
Original project: Local War Cabinet, a local, advisory-only strategic advisor for
Bytro's Call of War 2.0 and, partially, Supremacy 1914.
Prepared: 2026-12-19 from the 2026-12-17 development checkpoint.

This guide describes the original Python backend so another coding agent can
understand, build, run and extend it without access to the author's computers or
private data.

---

## 1. Project purpose and hard rules

Local War Cabinet reads pixels of a window the player already sees and gives
written advice. It never clicks, sends keys, reads game memory, injects code,
calls private game APIs, touches game files or sends screenshots to a cloud
service. All inference is local (Ollama on `127.0.0.1:11434`).

The newer Windows WebView2 application (`war-cabinet-app`) and iPhone PWA are
separate. This repository is the preserved original backend. Nothing here is
merged into the newer application by this transfer.

---

## 2. Architecture

### 2.1 Runtime layout

```
run_lwc.pyw              Desktop launcher (Tkinter, no console window)
lwc_check.py             Read-only environment check
requirements.txt         Python packages: Pillow, pytesseract
run_tests.py             Runs 23 test files and prints one total
lwc/                     Python backend package
  ui/                    Tkinter desktop interface (16 tabs, workspace, overlay)
  data/                  Offline rulesets, unit tables, evidence manifest
scripts/                 Benchmarks, evaluations, screenshot tools, packaging
tests/                   23 test files and sanitized real-game fixtures
docs/                    Design documents, reports, generated benchmarks, UI previews
evidence/m1/             11 draft real-game M1 test cases (unconfirmed)
dist/                    Portable Linux worker package and checksum
```

All user state lives outside the code folder:

- Data folder: `LWC_DATA_DIR` if set, otherwise
  `%LOCALAPPDATA%/LocalWarCabinet` on Windows or
  `$HOME/LocalWarCabinet` where `LOCALAPPDATA`/`APPDATA` are absent.
  The Linux worker launcher conventionally uses
  `~/.local/share/LocalWarCabinet`.
- Main campaign database: `<data>/cabinet.db` (schema version 9).
- Settings: `<data>/settings.json`.
- Captures/recordings/backups/logs: `<data>/captures`,
  `<data>/recordings`, `<data>/backups`, `<data>/cabinet.log`.
- Training Academy: `<data>/academy/` with `academy.db`, `evidence.db`,
  `evidence_library/`, `campaigns/training_<id>.db`, `archive/`, `sync/`.

### 2.2 Process model

- The desktop app is one Tkinter process with one main window and a background
  queue. Monitoring, LiveRecon, advisor answers and training runs use worker
  threads with explicit names (`lwc-training-worker`, `lwc-academy-cycle`).
- LiveRecon uses one background worker and a latest-only queue (no backlog).
- Training runs use at most one background training worker; continuous learning
  uses at most one cycle worker; duplicate worker start is refused by lock.
- The standalone Training Worker (`lwc/worker_runtime.py`) is a separate CLI
  process for Windows or Linux. It does not need the Tkinter UI.
- The only network call in the desktop app is HTTP to the local Ollama server.
  The sync subsystem uses user-managed shared folders and, on Windows, SSH only
  as a file transport for signed packages. No listening port or server exists.

### 2.3 Desktop tabs

0 Dashboard
1 Intelligence Center
2 Visual Check
3 Strategic Intelligence
4 Combat Calculator
5 Economy Advisor
6 Diplomatic Advisor
7 Campaign History
8 Settings
9 Game Sidebar
10 Campaign Command Center
11 Military Intelligence
12 Strategic Map
13 Economic Intelligence
14 Strategic Briefing
15 Training Academy (11 sub-sections, including Continuous Learning and Training Worker)

---

## 3. Module responsibilities

| Module | Responsibility |
| --- | --- |
| `capture.py` | Window enumeration, `PrintWindow` capture with crop fallback, capture source (window/client area), fingerprint, change box, minimised check. Windows APIs guarded on Linux. |
| `ocr.py` | Tesseract OCR passes, scored lines, number/percentage/resource parsing, availability check. |
| `ollama.py` | Loopback Ollama client, JSON repair, context check, keep-loaded and unload controls. |
| `vision.py` | Prompt, strict JSON schema, clamping, truncation warning for the local vision-language model. |
| `classify.py` | Screen classifier from visible text; panel-title signatures win over background map words. |
| `panel.py` | Panel-first reading and crops for supported game screens. |
| `reports.py` | Province Administration table and espionage report parsers, multi-frame reconstruction, duplicate removal. |
| `mapread.py` | Province names and morale from strategic-map OCR text. |
| `mapvis.py` | CPU map recognition: viewport, province labels, unit counters, top bar. |
| `collect.py` | Post-collection reading pipeline: OCR, specialised parsers, opt-in vision, record proposals. |
| `recorder.py` | Screen collection loop, dHash duplicate removal, frames and `index.json` on disk, change callbacks, pause/resume. |
| `live.py` | LiveRecon: passive capture, settle rule, latest-only queue, provisional writes, conflicts, screen log, evidence hook. |
| `db.py` | Main SQLite schema v9 and additive migrations, ruleset seeding, campaigns, intel, recommendations, backups. |
| `intel.py` | Unified intelligence store: add/confirm/conflict/status/staleness, live writes, screen log, conflicts. |
| `campaign.py` | Campaign observation memory and change detection. |
| `evidence.py`, `m1score.py` | M1 test-case evidence store and scoring against readers. |
| `evidence_library.py` | Searchable real-gameplay evidence library, dedupe, provenance, trust labels, recognition review. |
| `gameplay_evidence.py`, `validation.py` | Real vs synthetic evidence audit, guided manual validation session, OCR value validation. |
| `integrity.py` | Read-only 10-category campaign data integrity audit; preserves evidence. |
| `reliability.py` | Process, GPU, database, retention, services, errors and backup/recovery audit helpers. |
| `rules.py` | Doctrine modifiers and unit-table helpers over the database. |
| `combat.py` | Cited Call of War combat formulas, stacking/top-10 rule, RNG, Monte Carlo. |
| `analysis.py` | Rule-based strategic engine: why, evidence, risk, confidence, priorities. |
| `strategy.py` | Unified situation, collective recommendations with five checks, three briefing levels, consolidated requests, advisor context. |
| `advisor.py` | Campaign-wide advice, record retrieval, advisor chat prompt using local text model. |
| `command.py` | Campaign Command Center: objectives, instructions, agreements, corrections, alerts, violation checks, intent guard. |
| `military.py` | Military intelligence: identity resolution, army memory, threats, briefings, requests. |
| `army_detail.py` | Individual Army Information detail panel recognition, composition events, combat assessment input. |
| `engagement.py` | Combat assessment between remembered armies. |
| `geography.py` | Persistent strategic map memory: province fields, relative layout, ownership history, sightings, coverage, guarded planning. |
| `economy.py` | Persistent economic intelligence: resources, production, buildings, queues, research, Stock Market, history, forecasts, planner, coverage. |
| `knowledge.py` | Offline ruleset coverage, provenance, verification dates, uncertainty and gaps. |
| `academy_sim.py` | Deterministic offline strategic practice simulator: 13 scenarios, 5 fixed policies, long-term campaign state, incomplete-mechanics labels. |
| `training.py` | Training Academy storage, separate campaign DBs, runner, pause/resume/reset, checkpoints/recovery, designations, resource settings. |
| `learning.py` | Decision/outcome memory, replay, revisits, lessons/revisions, knowledge categories, promotion/rollback guards. |
| `policy.py` | Learned linear action-value policy trained by offline Q-learning with experience replay. |
| `supervisor.py`, `supervisor_assess.py` | Independent Training Supervisor checks, challenges, lesson gate, and independent baseline/unseen-seed assessment. |
| `autonomous.py` | Continuous learning cycle, adaptive curriculum, long-term campaigns, budget/idle controls, checkpoints, recovery, metrics. |
| `worker_protocol.py` | Portable offline worker protocol: JSON envelopes, SHA-256 checksums, knowledge snapshot, local verification. |
| `worker_runtime.py`, `worker_cli.py` | Standalone Windows/Linux worker: authorization, lock, heartbeat, monitor thread, controls, recovery, CLI. |
| `resource_monitor.py` | Windows/Linux CPU, RAM, idle detection, priority, throttling, health, optional GPU presence only. |
| `sync.py` | Signed local-folder exchange packages (HMAC-SHA256), conflicts, rollback, security rejection. |
| `maintenance.py`, `retention.py` | Retention settings, archival of cycle rows/campaigns, sync-log pruning, safe recording cleanup preview. |
| `remote_worker.py` | Windows-side SSH controls and status for the Linux worker. |
| `config.py`, `paths.py` | Local JSON settings and filesystem locations. |
| `ui/app.py` | Main Tkinter window, menu, 16 tabs, monitoring loop, advisor chat, settings, corrections. |
| `ui/workspace.py`, `ui/dropfiles.py`, `ui/overlay.py` | Browser game workspace, Explorer drag-and-drop (Windows), compact overlay. |
| `ui/intel_center.py`, `ui/command_center.py`, `ui/military_center.py`, `ui/strategic_map.py`, `ui/economy_center.py`, `ui/briefing_center.py`, `ui/training_center.py`, `ui/widgets.py` | Feature tabs and shared themed widgets. |
| `scripts/` | Ruleset extraction/build, evaluations, benchmarks, screenshots, validation audits, worker packaging, sync task wrapper. |

---

## 4. Existing interfaces

### 4.1 Python library API

All modules are importable from `lwc.*`. Key entry points:

- Database: `db.init_db()`, `db.campaigns()`, `db.create_campaign()`,
  `db.units_for()`, `db.rules()`, `db.backup_database()`.
- Intelligence: `intel.add()`, `intel.add_live()`, `intel.records()`,
  `intel.conflicts()`, `intel.resolve_conflict()`, `intel.log_screen()`.
- Capture/OCR: `capture.list_windows()`, `capture.CaptureSource`,
  `ocr.read()`, `classify.classify()`, `collect.analyze_image()`.
- Live: `live.LiveRecon`, `live.LatestQueue`, `live.replay_frames()`.
- Advice: `analysis.analyze()`, `advisor.advise()`, `strategy.*`,
  `command.*`, `military.*`, `geography.*`, `economy.*`.
- Training: `training.*`, `academy_sim.*`, `learning.*`,
  `supervisor.*`, `supervisor_assess.*`, `autonomous.*`, `policy.*`.
- Worker/sync: `worker_runtime.*`, `worker_protocol.*`, `sync.*`,
  `maintenance.*`, `remote_worker.*`.

Exact signatures are in the module docstrings and function definitions. No HTTP
or WebSocket API exists in this repository; the desktop UI calls these modules
directly in-process.

### 4.2 CLI interfaces

- Desktop launcher: `python run_lwc.pyw` (or `python -m lwc.ui.app`).
- Environment check: `python lwc_check.py`.
- Tests: `python run_tests.py` (all) or `python tests/test_<name>.py` (focused).
- Portable worker: `lwc-worker` / `python -m lwc.worker_cli` with commands
  `authorize`, `status`, `verify`, `start`, `run-forever`, `pause`, `resume`,
  `stop`, `recover`, `sync ...`, `retention ...`; supports `--json`,
  `--data-dir`, `--no-idle`, CPU/RAM limits.
- Packaging: `python scripts/build_linux_worker_package.py`.
- Evaluations: `scripts/eval_economy.py`, `scripts/eval_geography.py`,
  `scripts/eval_military_accuracy.py`, `scripts/learning_benchmark.py`,
  `scripts/continuous_learning_benchmark.py`,
  `scripts/worker_endurance_benchmark.py`.

### 4.3 File and wire formats

- Campaign data: SQLite (`cabinet.db`) with `meta.schema_version = 9`.
- Training registry: `academy.db`; one SQLite file per training campaign;
  `evidence.db`; archive SQLite under `academy/archive/`.
- Settings: JSON (`settings.json`).
- Recordings: JPEG frames plus `index.json` (path, time offset, dHash, change
  box, size, capture method).
- Sync packages: versioned JSON envelopes signed with HMAC-SHA256 from a shared
  pairing code, with SHA-256 package/payload checksums and sequence numbers.
  Received code is never executed. Files use `.part` temp names during copy.
- Worker job/result protocol: JSON envelopes with SHA-256 checksums, POSIX
  relative layout, protocol version `0.1.0`, knowledge format version 1.
- Rulesets: JSON in `lwc/data/cow_rules.json`, `cow_units.json`,
  `s1914_rules.json`, `real_evidence.json`.
- UI previews: PNG under `docs/`; test fixtures: JPG/PNG under
  `tests/fixtures/` and `evidence/`.

---

## 5. Database schemas

### 5.1 Main campaign database (`cabinet.db`, schema v9)

Additive migrations run in `lwc/db.py`. Do not drop or rewrite confirmed rows.

Core/campaign:
- `meta` - schema version and metadata.
- `ruleset`, `rule`, `unit`, `building` - versioned rules and seeded game data.
- `campaign` - campaign identity, game, nation, doctrine, notes.
- `observation`, `event`, `recommendation` - raw observations, change events,
  advisory recommendations.

Intelligence:
- `intel` - legacy unified store with freshness and staleness.
- `intel_record` - main reviewed intelligence: category, kind, subject,
  attribute, value, numeric, confidence, evidence_class, confirmed, stale,
  observed_at, report_date, source, screen, notes, data, status, method,
  provenance. Unique per campaign/kind/subject/attribute/value.
- `intel_conflict` - new reading against confirmed/older fact; open/resolved,
  confirmed value, new value, source, payload.
- `live_screen_log` - every analysed LiveRecon screen, including unsupported.

Command Center:
- `command_profile` - desired finish, victory conditions, objectives,
  priorities, instructions, revision/revoke state.
- `command_agreement` - diplomatic agreements, counterparty, terms, agreed
  position, invalidation conditions, official status, confirmation, expiry.
- `command_history` - revision history snapshots.
- `command_alert` - agreement/objective/diplomatic alerts with verification and
  status (fingerprinted, unique per campaign).

Military and diplomacy:
- `diplomatic_identity`, `diplomatic_alias`, `diplomatic_member` - nations,
  coalitions, aliases, members, confirmation and evidence.
- `military_army` - persistent army memory (identity, owner, side, status,
  location/destination/arrival, health, speed, condition, coalition, terrain,
  combat stats, unit types, uncertain fields, confidence, provenance,
  confirmed, presence, first/last seen).
- `military_history` - army change/revision history snapshots.

Geography:
- `geo_province` - province/city fields, owner/coalition/side, victory points,
  resource/production, infrastructure, fortifications, confidence, status,
  source, data.
- `geo_observation` - map view observations, zoom bucket, viewport, label and
  counter counts, fingerprint, repeat count.
- `geo_ownership_history`, `geo_relation`, `geo_sighting` - ownership changes,
  relative co-visibility links, map/army sightings.

Economy:
- `econ_metric`, `econ_history`, `econ_conflict`, `econ_disruption` -
  resource/economy observations, history, conflicts and disruptions.

### 5.2 Training and support databases

`academy.db` (schema version 1 in its own `meta`):
- Registry/designation: `training_campaign`, `campaign_designation`,
  `academy_setting`.
- Learning: `lesson`, `lesson_revision`, `knowledge_item`,
  `knowledge_revision`.
- Supervisor: `supervisor_run`, `supervisor_finding`,
  `supervisor_observation`, `supervisor_baseline`,
  `supervisor_evaluation`, `supervisor_assessment`.
- Continuous cycle: `learning_cycle`, `cycle_iteration`, `curriculum`,
  `long_term_campaign`, `learner_meta`.
- Learned policy: `policy_model`, `policy_experience`,
  `policy_training_run`.
- Sync: `sync_peer`, `sync_package`, `sync_meta`, `sync_rollback`,
  `sync_conflict`, `sync_supervisor_finding`, `sync_progress`,
  `sync_ruleset_update`, `sync_evidence`, `sync_knowledge_revision`,
  `sync_item_map`.

Per-training-campaign DB (`academy/campaigns/training_<id>.db`):
- `meta`, `state`, `decision`, `event`, `checkpoint`, `exercise_result`, `run`.

Evidence library (`academy/evidence.db`, schema version 1):
- `meta`, `evidence_item`, `evidence_duplicate`.

Archive (`academy/archive/cycle_archive.db`):
- `meta`, `cycle_iteration_archive`.

Worker state:
- `worker_meta`, `worker_event` in the worker data store.

Main campaign `cabinet.db` is never opened for writing by the Training Academy.

---

## 6. Windows and Linux requirements

### 6.1 Common

- Python 3.12 (tested on Windows 11 Pro; Linux modules and the portable worker
  support Python 3.10+; the portable worker uses the standard library only).
- `pip install -r requirements.txt` -> Pillow >= 10.0, pytesseract >= 0.3.10.
- Tesseract OCR on `PATH` (tested with 5.5.3); configurable in settings.
- Tkinter for the desktop UI (included in standard Windows Python; on Linux
  install the distribution's `python3-tk`).
- Ollama on `127.0.0.1:11434` with a vision model
  (`qwen3-vl:4b-instruct` default) and text model (`qwen3.5:4b` default).
  Models are not downloaded by this repository.
- No paid API, cloud service or telemetry.

### 6.2 Windows 11

- `run_lwc.pyw` and `install_shortcut.ps1` create/start the desktop shortcut.
- Window capture uses `ctypes` `PrintWindow`, work-area and window-placement
  APIs; drag-and-drop uses a Windows message hook; the game workspace launches
  Chrome/Edge/Steam and docks windows.
- Remote worker controls and `scripts/wimblton_sync.py` use Windows OpenSSH
  (`C:/Windows/System32/OpenSSH/ssh.exe`, `scp.exe`) with a user-configured SSH
  host entry. No host, user name, key path or IP is stored in this repository.
- The scheduled sync wrapper is `scripts/wimblton_sync_task.cmd`.

### 6.3 Linux

- The full Tkinter desktop app is not the primary target. Capture/workspace
  modules guard Windows-only imports, so Linux tests run the non-Windows
  modules. Documented Linux run: 1628/1661 checks; 33 failures are Windows
  capture/work-area/browser-window checks or Tesseract output differences.
- The standalone Training Worker is Linux-ready: `/proc/stat` CPU,
  `/proc/self/statm` RSS, `nice`, idle detection via `xprintidle`,
  GNOME/Mutter D-Bus `GetIdletime`, then gnome-screensaver D-Bus with an
  explicit reason if unavailable, optional `nvidia-smi` presence only, no GPU
  model loaded.
- Package: `dist/lwc-worker-linux-0.1.0.tar.gz` with `lwc-worker` launcher,
  `INSTALL_LINUX.txt` and `manifest.json`. Build script verifies archive
  safety, manifest hashes, executable bit, no service/system changes and no
  network imports.
- A user-level systemd service, shared-folder sync, and SSH transport are
  documented as deployed on a separate Linux host, but the service unit and
  credentials are not in this repository. Recreate them per environment.

---

## 7. Local AI integration

- Endpoint: loopback Ollama at `http://127.0.0.1:11434` (`Settings.ollama_url`).
- Default models: vision `qwen3-vl:4b-instruct`, text `qwen3.5:4b`.
- Vision settings: `vision_num_ctx = 4096` (keeps the model inside ~8 GB VRAM
  and avoids CPU spill), `vision_image_width = 1536`, strict JSON schema,
  value clamping and truncation warning.
- `keep_model_loaded = True` by default because loading can take ~70 s on the
  target PC; `ollama.py` supports releasing GPU memory on demand.
- Vision is opt-in for collection ("Read with AI") and off by default during
  recording/LiveRecon. LiveRecon does not import the model client.
- The advisor chat sends only retrieved campaign records to the local text
  model; the system prompt forbids inventing units, provinces or numbers.
- No cloud inference, embedding service or external API is used.

---

## 8. LiveRecon pipeline

```
capture (1.0 s default)
  -> dHash duplicate reject
  -> settle wait (1.2 s default; same view skipped)
  -> changed region + screen identity (panel title wins over map words)
  -> select reader for screen/panel
  -> crop -> OCR (word boxes/cells) or specialised parser
  -> validate (known names, layout, ranges, confidence)
  -> provisional intel_record with provenance OR verification queue
  -> compare with confirmed knowledge -> conflict (confirmed row untouched)
  -> screen log + evidence library hook -> advisor refresh
```

Key guarantees:

- One background worker and a latest-only queue; no backlog.
- Vision off by default; model call only on explicit user action or opt-in.
- Automatic writes are provisional and never mark a fact confirmed.
- A new reading that disagrees with confirmed/player-approved data opens
  `intel_conflict`; the confirmed row is not overwritten.
- Provenance keeps screenshot/frame, session, crop box, method and confidence.
- Every analysed screen is logged, including unsupported screens.
- Screens supported or partially supported: strategic map top bar and labels,
  Province Administration, ARMIES list, Stock Market offers/trades, espionage
  (classification/merge), Army Information detail (parser only, no real panel
  evidence), construction/research/production queues (parser only). Others are
  classified as unknown/unsupported and logged without invented records.
- Pause on minimised window (Windows), stop keeps session provisional findings;
  cancel discards the session.

Real-evidence status: see `README.md` section 5 and
`docs/real_evidence_report.md`. Validated on real screenshots: map top bar,
Province Administration rows, Stock Market All Offers/My Trades, ARMIES list
summaries. Partial: map geometry. Not validated on real captures: individual
Army Information panel, queues, diplomacy/coalition, resource overview,
espionage, battle reports.

---

## 9. Ministry architecture (conceptual mapping)

The code does not literally label classes "ministry", "Chief of Staff" or
"Inspector General". These roles map to existing modules:

| Cabinet role | Implementation |
| --- | --- |
| Chief of Staff / cabinet coordination | `strategy.py` unified situation and recommendation merger with five collective checks (objectives, resources, military capabilities, diplomatic restrictions, intelligence uncertainty); `advisor.py` campaign advisor and chat; `ui/briefing_center.py` Strategic Briefing (short/medium/detailed), priorities, consolidated requests capped at 8, alerts, detailed info. |
| Strategic Intelligence ministry | `analysis.py`, `advisor.py`, `strategy.py`, `knowledge.py`; rule-based, explainable recommendations with evidence, risk and confidence. |
| Military Intelligence ministry | `military.py` army memory/identities/threats, `army_detail.py` detail panel/composition, `engagement.py` combat assessment, `combat.py` + `rules.py` rulesets, `ui/military_center.py`. |
| Economic Intelligence ministry | `economy.py` resource/production/market memory, forecasts, planner, disruptions, coverage; `ui/economy_center.py`. |
| Diplomatic / Command Center ministry | `command.py` objectives/instructions/agreements/corrections/alerts/intent guard; `ui/command_center.py`; diplomatic identities in `military.py`. |
| Geographic Intelligence ministry | `geography.py` relative map memory and planning, `mapvis.py`, `mapread.py`, `ui/strategic_map.py`. |
| Independent Inspector General | `integrity.py` read-only 10-category data integrity audit; `reliability.py` process/DB/backup/retention audit; `gameplay_evidence.py` real vs synthetic evidence audit and guided validation; `evidence.py`/`m1score.py` labelled evidence scoring; `validation.py` value validation. |
| Independent Training Supervisor | `supervisor.py` checks/challenges/lesson gate; `supervisor_assess.py` independent baseline, unseen-seed evaluation and verdicts. The training agent cannot grade itself. |
| Training Academy | `academy_sim.py`, `training.py`, `learning.py`, `policy.py`, `autonomous.py`, `evidence_library.py`, `ui/training_center.py`. |

All ministries read the Command Center. The agreement/instruction guard blocks
or replaces hostile draft advice against protected parties. Verified
violations can release a target; suspected violations cannot. Everything
remains advisory.

---

## 10. Training worker architecture

- Offline simulator: deterministic, seeded, CPU-first, 13 scenario categories,
  version `academy-sim-1.0`, pinned to ruleset `cow-2.0-2026.12`. Practice-only
  values are labelled; incomplete mechanics are listed per scenario.
- Learning: persistent decision/outcome memory, replay, revisits, lessons with
  revisions and a supervisor gate; knowledge categories separate confirmed game
  mechanics, observed gameplay, experimental strategies, unverified hypotheses
  and validated strategic lessons. Promotion/rollback keep history.
- Learned policy: `policy.py` stores a linear Q-function over 42 state-action
  features, experience in `policy_experience`, versioned weights in
  `policy_model`, and training runs in `policy_training_run`. Training uses
  epsilon-greedy offline self-play with replay; a new version is promoted only
  when a fixed held-out validation set improves by more than 0.05 points.
- Continuous cycle: `autonomous.py` evaluates knowledge, finds weaknesses,
  chooses an adaptive-curriculum exercise, compares strategies, runs offline
  episodes, records lessons, asks the supervisor, runs baseline plus unseen-seed
  evaluations, updates curriculum, checkpoints and repeats. It runs only while
  idle (where supported), under CPU/RAM/daily limits, with one cycle worker and
  crash recovery.
- Standalone worker: `worker_runtime.py` + `worker_cli.py` wrap the same cycle
  in a portable process with explicit authorization token hash, single-process
  lock, heartbeat, monitor thread, pause/resume/stop/recover, stale-lock
  cleanup and SIGINT/SIGTERM shutdown.
- Sync: `sync.py` exchanges signed JSON packages in a user-controlled folder;
  package types are validated lessons, supervisor findings, training progress,
  ruleset updates, selected evidence and knowledge revisions. It rejects
  duplicates, stale sequences, `.part` files, tampered/corrupt packages,
  version/ruleset mismatches and unauthorized senders; it supports conflict logs
  and rollback. No shared writable SQLite database and no executed received
  code.
- Retention: `maintenance.py` archives old cycle rows and inactive campaign
  databases and trims archives/sync logs.
- Windows-side remote control: `remote_worker.py` sends fixed commands over SSH
  to the Linux worker; `scripts/wimblton_sync.py` copies only signed packages.

Documented benchmarks (2026-12-17, see `docs/`): learned policy beat the
balanced baseline on 10/13 scenarios in one matched benchmark (84.45 vs 76.33),
but the independent supervisor stays conservative and returns `not_yet` on many
claims. Linux worker deployment and short endurance runs are documented as
verified; multi-hour endurance and proven learning gains remain open.

---

## 11. Implemented capabilities (summary)

See `FEATURE_INVENTORY.md` for the per-capability status table.

Implemented: Windows window capture, recording/change detection, OCR and local
vision client, screen classification and panel-first reading, Province
Administration/espionage/map/ARMIES/Stock Market/queue parsers, LiveRecon with
provisional/conflict workflow, campaign DB schema v9 with additive migrations,
intelligence store and history, Command Center objectives/agreements/corrections/
alerts, military intelligence and army memory, geographic memory and planning,
economic memory/forecasts/planner, combat calculator with cited formulas and
Monte Carlo, strategic briefing/priorities/requests, advisor chat over local
model, read-only integrity and reliability audits, M1 evidence scoring,
Training Academy with 13 offline scenarios, decision memory/lessons/supervisor
gates, continuous learning cycle, learned policy, evidence library, standalone
Windows/Linux worker, signed local-folder sync, retention/archival, Linux
package build, 16-tab Tkinter interface, 23 test files and documentation.

Partial/experimental: map geometry/coverage, learned policy strength,
evidence-linked curriculum, visual map alignment (not implemented), idle-GPU
inference (disabled), Supremacy 1914 rules (partial), drag-and-drop real use,
full live-session accuracy.

---

## 12. Known defects and limitations

- No Git history existed in the source folder. This repository starts from a
  fresh initial commit of the 2026-12-17 checkpoint.
- `DEVELOPMENT_CHECKPOINT.json` and `MASTER_DEVELOPMENT_PLAN.md` were not
  present in the source folder; both were created for this transfer from the
  existing README and docs. They are not original historical files.
- No HTTP/WebSocket API or service exists. The UI is a single-process Tkinter
  app; any WebView2/PWA integration needs a new local API/sidecar layer.
- Windows-only capture/workspace/drop-file code; Linux desktop runs have 33
  documented platform-specific test failures. The Linux worker is the supported
  Linux runtime.
- Supremacy 1914 is partial; per-unit damage values are not machine-readable.
- Doctrine bonuses are estimated from wiki images.
- Building/research numeric costs/times, exact per-unit terrain values,
  fortification percentages and production formulas are unknown/qualitative;
  the app does not invent them.
- Vision cannot reliably read the full strategic map at normal zoom; it works
  best on panel crops. OCR can cut or misread labels; ambiguous values are left
  blank/flagged rather than guessed.
- Real-capture evidence gaps: no individual Army Information panels, no
  diplomacy/coalition, construction/research/production queue, resource
  overview, espionage or battle-report screenshots in the 13 real images.
  Parsers for those are tested on synthetic text only.
- Real Province Administration production columns do not show resource
  identities; those stay unidentified. Stock Market evidence is one state only.
- Strategic map positions are relative co-visibility offsets, not world
  coordinates; only two real map views were evaluated.
- Drag-and-drop from Explorer compiled/loaded but a real drop was not verified.
- Full live play-session accuracy and multi-hour endurance are unverified.
- Training results are practice signals, not game facts; the supervisor blocks
  most improvement claims (`not_yet`); promotion is deliberately conservative.
- A cosmetic Tcl teardown message can print during tests; it does not fail them.
- `run_lwc.pyw` docstring mentions `install_lwc.ps1`, but the repository
  contains `install_shortcut.ps1`; use `install_shortcut.ps1`.
- `vision_image_width` has no Settings-tab control (config file only).
- The Linux systemd unit and deployment credentials are not in this repository;
  neither are any campaign databases, browser profiles or real recording
  sessions.

---

## 13. Recommended integration approach

### 13.1 Keep a single Python backend owner

Do not let the Windows WebView2 app and the Tkinter app write the same SQLite
files at the same time. Choose one writer:

- Preferred: the new Windows app launches the preserved Python backend as a
  local sidecar service and talks to it over a loopback API. The old Tkinter UI
  can later run in a compatibility mode against the same API.
- Alternative: migrate the pure-Python modules into the new app's backend
  process (they only need Python, Pillow, pytesseract, Tesseract and optional
  Ollama; SQLite is standard library).

### 13.2 Windows WebView2 application

1. Add a thin local API layer (for example `lwc/api.py`) that exposes the
   existing functions as JSON endpoints or WebSocket messages. Bind only to
   `127.0.0.1` on an ephemeral port, require a random per-launch token, and
   reject non-loopback requests.
2. Suggested endpoints: health/version, campaigns, intelligence records and
   conflicts, LiveRecon start/pause/stop/status, screenshot upload, screen
   analysis, Command Center profile/agreements/alerts, military armies/threats,
   geography map/state/planning, economy dashboard/forecast/planner, strategy
   briefing/priorities/requests, advisor chat, training status/worker/sync, and
   read-only integrity/reliability audits. Keep long operations asynchronous
   with job ids and cancellation.
3. Have the WebView2 host start the sidecar with `LWC_DATA_DIR` and the token,
   wait for readiness, and terminate it cleanly on exit. Do not store the token
   in logs, URLs or browser storage.
4. Windows capture and LiveRecon stay in the Python sidecar (PrintWindow,
   client-area capture, window list). A WebView2 page cannot call these APIs
   directly. The WebView2 host should pass the selected target window id/title
   to the backend.
5. Keep the advisory-only and privacy rules: no input injection, no game memory
   access, loopback-only model calls, no cloud telemetry. Keep confirmed data
   protected and conflicts explicit.
6. Reuse the existing schema rather than creating parallel tables. Wrap schema
   migrations in one startup path and keep a backup before migration.
7. Suggested migration order: read-only briefing/intel/economy/military/
   geography/command views first; then LiveRecon control and screenshot upload;
   then Training Academy and worker/sync; then retire Tkinter-specific code.
8. Package the backend reproducibly (for example PyInstaller or an embedded
   Python runtime). Do not commit virtual environments, downloaded models,
   databases, local paths or credentials.

### 13.3 iPhone PWA

An iPhone PWA cannot run Python, Tesseract, Ollama or Windows PrintWindow. It
must be a thin client to a host backend (the Windows backend or a future new
service):

1. Expose the sidecar through an authenticated HTTPS endpoint. Prefer a
   user-managed private tunnel or reverse proxy with TLS, a strong per-device
   token and rate limiting. Do not expose raw SQLite or an unauthenticated LAN
   port. Pairing codes from `sync.py` are for signed file exchange, not for a
   public HTTP API; do not reuse them as web login passwords.
2. Give the PWA read-oriented views first: Strategic Briefing, alerts,
   intelligence requests, map state, economy dashboard, military summary,
   Command Center agreements/objectives, Training status and worker health.
   Use the same JSON contracts as the WebView2 app.
3. Allow explicit manual screenshot upload from the phone to the host for
   local OCR/vision if the user wants to analyse a panel captured on another
   device. Keep provenance and provisional/confirmation rules.
4. Cache only non-secret briefing data for offline viewing. Do not cache
   tokens, pairing codes, full campaign databases or private screenshots in
   service-worker caches. Provide a clear logout/clear-cache action.
5. If a future cloud backend is considered, keep all capture host-local and
   extract pure modules (`combat`, `rules`, `analysis`, `strategy`, `economy`,
   `geography`, `command`, `knowledge`, and simulator/learning code) behind a
   service boundary. That is a new design and was not part of the original
   project; the original rules require local-only inference and no game
   automation.
6. Keep the PWA advisory-only: it must show advice and data, never send game
   orders or automate the browser.

### 13.4 Testing after integration

- Reuse the focused tests for the affected modules, for example
  `python tests/test_live.py`, `tests/test_economy.py`,
  `tests/test_training.py`.
- Windows capture/workspace tests require Windows; run them there.
- Do not treat synthetic parser checks as real-gameplay proof.
- Add contract tests for the new local API and authentication boundary before
  connecting either client.

---

## 14. Repository hygiene and private data

Excluded by `.gitignore` and not present in this repository: credentials, SSH
keys, tokens, pairing secrets, browser profiles/cookies/passwords/sessions,
private campaign databases (`*.db`, `cabinet.db`, `academy.db`, `evidence.db`),
personal screenshots/recordings (`recordings/`, `captures/`, video files),
runtime logs, virtual environments, downloaded AI models and temporary/cache
files. Sanitized test fixtures under `tests/fixtures/` and `evidence/m1/` are
kept for development and verification. Personal Windows user paths, the local
LAN address, SSH user name and key path were replaced with placeholders in the
preserved docs and generated JSON.

The repository does mention the Linux host label `Wimblton` in historical
deployment notes; no address, user name, key, password or secret is included.
