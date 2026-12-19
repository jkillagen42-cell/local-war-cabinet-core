# Local War Cabinet - Feature Inventory

Status values:

- **Implemented** - code exists and is covered by automated checks and/or documented real verification.
- **Partially implemented** - code exists but a meaningful part is synthetic-only, platform-limited or incomplete.
- **Experimentally supported** - mechanism exists with limited measured evidence.
- **Unverified** - code exists but has not been proven on real gameplay/real hardware in the available evidence.
- **Planned** - described as future work; not implemented in this repository.

Prepared 2026-12-19 from the 2026-12-17 checkpoint. Primary evidence:
`README.md`, `docs/DEVELOPMENT_NOTES.md`, `docs/STRATEGY_v2.md`,
`docs/LIVE_RECON_v1.md`, `docs/PHASE0_REPORT.md`, `docs/PHASE1_REPORT.md`,
`docs/TRAINING_ACADEMY_ROADMAP.md`, and `lwc/data/real_evidence.json`.

## Core capture, reading and intelligence

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Read-only window capture (`capture.py`) | Implemented | Windows `PrintWindow` plus screen-crop fallback, client-area capture, fingerprint/change box, minimised check. No input injection. Windows-focused; Linux guards imports. |
| Screen recording and duplicate removal (`recorder.py`) | Implemented | dHash near-duplicate rejection, changed-region box, JPEG frames + `index.json`. Measured 151/162 duplicates rejected in a real session. |
| OCR processing (`ocr.py`) | Implemented | Tesseract multi-pass OCR, numbers/percentages/resources, cross-check. Real captures read; some misreads remain and are flagged/rejected. |
| Local vision processing (`vision.py`, `ollama.py`) | Implemented | Loopback Ollama, strict JSON schema, clamping, GPU unload, small context. Vision is opt-in; default off during recording/LiveRecon. |
| LiveRecon (`live.py`) | Implemented | Phase 1: one worker, latest-only queue, settle wait, provisional records with provenance, conflicts, screen log, evidence hook. Full live play session unverified. |
| Screen classification (`classify.py`) | Implemented | Panel-title signatures beat background map words; 11/11 real frames classified correctly in Phase 0 report. |
| OCR text overflow fix / review UI | Implemented | Phase 0 fix and raw-text handling in Intelligence Center. |
| M1 evidence store and scoring (`evidence.py`, `m1score.py`) | Implemented | Draft/confirmed cases, schema v2, 11 draft real frames imported (not ground truth). |
| Evidence library (`evidence_library.py`) | Implemented | SHA-256 + dHash dedupe, provenance, search, trust labels, simulator hints, recognition review. |
| Data integrity audit (`integrity.py`) | Implemented | Read-only 10-category audit; `deleted: 0`, `modified: 0`, `preserved_evidence: true`; injected defects reported and preserved. |
| Runtime reliability audit (`reliability.py`) | Implemented | Process/GPU/DB/retention/services/errors/backup recovery helpers and reports. |
| Real vs synthetic evidence audit (`gameplay_evidence.py`, `validation.py`) | Implemented | 13 real images audited; explicitly separates validated, partial and unverified systems. |

## Game workspace and desktop interface

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Chrome/Edge/Steam game workspace | Implemented | Launches browser at public game site, docks beside sidebar, collapse/fullscreen, restore hotkey, client-area capture. Windows-specific. |
| Windows interface (`ui/app.py`, 16 tabs) | Implemented | Tkinter desktop app: Dashboard, Intelligence Center, Visual, Strategic Intelligence, Combat, Economy, Diplomacy, History, Settings, Sidebar, Command Center, Military, Map, Economic, Briefing, Training Academy. |
| Compact overlay (`ui/overlay.py`) | Implemented | Movable/resizable/always-on-top translucent text panel; cannot act on game. |
| Explorer drag-and-drop (`ui/dropfiles.py`) | Unverified | Windows message hook loads, but a real Explorer drop was not exercised in automated tests. |
| Local model settings and GPU release | Implemented | Model names, context, image width, keep-loaded, release GPU action. `vision_image_width` has no UI control. |
| Supremacy 1914 support | Partially implemented | Timing, size factors, morale rules and partial ruleset exist; per-unit damage values are not machine-readable. |

## Campaign database and memory

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Main campaign database schemas and migrations (`db.py`, schema v9) | Implemented | Additive migrations preserve campaigns/agreements/geography/economy/history; backup helper. |
| Intelligence store, status and history (`intel.py`) | Implemented | Provisional/confirmed/conflict/stale/estimated states, provenance, screen log, conflict resolution. |
| Campaign memory and change detection (`campaign.py`) | Implemented | Observations, changes, stale handling, campaign isolation. |
| Separate Training Academy storage | Implemented | `academy.db`, per-campaign training DBs, `evidence.db`, archive DB; main campaign DB not written by training. |
| Sync and worker support tables | Implemented | Signed packages, rollback, conflicts, worker metadata/events. |

## Command Center, ministries and diplomacy

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Campaign Command Center (`command.py`, `ui/command_center.py`) | Implemented | Objectives, instructions, revisions/revoke, agreements, corrections, alerts, history, geography/economic planning; intent guard protects agreement partners. |
| Diplomatic agreements and player dossiers | Implemented | Agreements with terms/expiry/invalidation and official-status separation; diplomatic identities, aliases, coalition members and confirmation workflow. Official diplomacy panel recognition is unverified. |
| Cabinet ministries (strategic, military, economic, diplomatic, geographic) | Implemented | Implemented as modules feeding `strategy.py`/`briefing_center.py`; labels are conceptual, not literal UI ministries. |
| Chief of Staff coordination and advisor chat (`strategy.py`, `advisor.py`) | Implemented | Unified situation, five collective checks, short/medium/detailed briefing, consolidated requests, local-model chat. Chat answer quality on a full real campaign unverified. |
| Independent Inspector General functions | Implemented | Integrity, reliability, evidence audit and validation modules; label is conceptual, not a literal class name. |
| Agreement violation alerts | Implemented | Verified/suspected states separated; suspected cannot release a target. |

## Military and combat

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Military intelligence (`military.py`, `ui/military_center.py`) | Implemented | Army memory, identities, threats, requests, guided collection, history. Real ARMIES list validation: 201/210 field comparisons (95.7%). |
| Individual Army Information panel (`army_detail.py`) | Unverified | Parser/composition/events/combat assessment tested on synthetic layout; 0 real detail-panel screenshots available. |
| Geographic army locations and map counters | Partially implemented | Map counters read; counter-to-province association is weak (1/16 and 0/7 above threshold in real views); stored as unknown-side sightings. |
| Combat calculator (`combat.py`, `rules.py`) | Implemented | Cited formulas, top-10 stack rule, HP efficiency, terrain/home defence, damage distribution, 30-min rounds, ranges, Monte Carlo. Real battle outcomes not validated. |
| Call of War ruleset (`cow_rules.json`, `cow_units.json`) | Implemented | `cow-2.0-2026.12`: 173 source rows (169 unique keys), 16 buildings, rules and 12 sources. Building/research costs, exact terrain values and fortification percentages unknown; doctrine modifiers estimated. |
| Combat assessment between remembered armies (`engagement.py`) | Implemented | Uses visible units and local ruleset; hidden forts/reinforcements/random rolls flagged as uncertainty; agreement guard enforced. |

## Geographic intelligence

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Persistent strategic map memory (`geography.py`, schema v9) | Implemented | Province/city fields, ownership history, co-visibility relative layout, sightings, coverage gaps, freshness, guarded planning. |
| Map recognition (`mapvis.py`, `mapread.py`) | Partially implemented | Real captures: 9 and 2 labels, 16 and 7 counters; 2 real views/2 zoom levels only. Pan/zoom stability synthetic. |
| Strategic Map UI (`ui/strategic_map.py`) | Implemented | Canvas with confirmed/provisional/outdated styles, selected province, coverage, planning, sightings, manual confirm/edit. |
| Map mosaic/world-coordinate alignment | Planned / not implemented | Explicitly deferred in `docs/LIVE_RECON_v1.md`; relative positions used instead. |
| Visual map coverage / border inference | Experimentally supported / planned | Coverage guidance exists; automatic border/adjacency inference is not implemented. |

## Economic intelligence

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Persistent economic memory (`economy.py`, schema v9) | Implemented | Resources, production, buildings, queues, research, Stock Market, history, conflicts, disruptions. |
| Verified resource identity recognition | Implemented | Map top bar 32/32 values correct on 4 real frames; money/war bonds only from explicit labels; rejects login/homepage/unrelated content and implausible values. |
| Stock Market offers and trades | Implemented | Real frames: 3/3 buy offers correct, 5 doubtful rejected; My Trades 7 rows and 4/4 spending totals; traded resource not guessed. One market state only. |
| Province Administration economic rows | Implemented | Real frame: 10 rows accepted with production/buildings/infrastructure/queue; resource identity behind production not guessed. |
| Construction/research/production queues | Unverified | Parsers tested on synthetic text only; 0 real queue screenshots. |
| Resource overview panel | Unverified | Top bar validated; separate resource overview panel not captured. |
| Economic forecasting | Implemented | Linear projections for shortage time, 1/6/24 h availability, reserves, affordable production, bottlenecks; labelled as projections. Not validated over long play. |
| Economic production planner | Implemented | Uses ruleset unit costs/times and explicit costs for unknown items; plan save/compare; `action_taken: none`. |
| Economic Intelligence UI | Implemented | Resources/warnings, trends/forecasts, planner, coverage/guided collection, corrections, strategic integration. |

## Strategic advisor and briefing

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Rule-based strategic engine (`analysis.py`) | Implemented | Explainable priorities, evidence, risk, confidence; local model writes prose around facts. |
| Unified strategic briefing (`strategy.py`, `ui/briefing_center.py`) | Implemented | Objectives, progress, agreements, readiness, sustainability, vulnerabilities, threats, risks, priorities, missing info; no fake victory percentage. |
| Strategic priorities | Implemented | Merges ministry advice, reapplies agreement guard, dedupes, orders by priority, shows five collective checks. |
| Consolidated intelligence requests | Implemented | Capped at 8 (at most 2 per category), scored by usefulness, names manual panel/target, `Automation: none`. |
| Advisor retrieval and local chat (`advisor.py`) | Implemented | Uses stored records, labels confirmed/provisional/stale/unknown, local text model only. Real chat quality unverified. |
| Guided manual validation session | Implemented | 8 ordered steps; 6/6 required steps outstanding in real evidence; Stock Market completed; optional Battle Reports missing. |

## Training Academy, learning and supervisor

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Offline practice simulator (`academy_sim.py`) | Implemented | Deterministic seeded, 13 scenarios, 5 fixed policies, 48-turn long-term campaign, incomplete mechanics labelled. Practice values are not official. |
| Training Academy storage and controls (`training.py`) | Implemented | Separate DBs, campaigns, runs, background worker, pause/resume/stop, checkpoints, recovery, resource settings, designations. |
| Experience memory and lessons (`learning.py`) | Implemented | Decisions/outcomes, replay, revisits, lessons/revisions, knowledge categories, gated promotion and rollback. |
| Learned decision policy (`policy.py`) | Experimentally supported | Linear Q-function with replay; matched benchmark learned 84.45 vs balanced 76.33 on 13 scenarios, beat balanced on 10/13. Independent supervisor still returns `not_yet` on many claims; not a proven general learning gain. |
| Continuous independent learning cycle (`autonomous.py`) | Implemented | Adaptive curriculum, long-term campaigns, idle/CPU/RAM/daily limits, checkpoints, recovery, metrics; short benchmarks documented. |
| Independent Training Supervisor (`supervisor.py`) | Implemented | Progress, repeated mistakes, reasoning, assumptions, ruleset, evidence gaps, improvement, lesson gate, challenges. |
| Independent supervisor assessment (`supervisor_assess.py`) | Implemented | Own baseline/history, unseen-seed evaluations, seen-seed refusal, strategy consistency, economy/objective checks, verdicts (`genuinely_improving`, `not_yet`, `declining`). |
| Continuous Learning UI and Training Worker UI | Implemented | 11 Training Academy sub-sections including Continuous Learning and Training Worker; sidebar shortcuts. |
| Lesson confidence calibration | Partially implemented | Evidence-ratio confidence, not statistically calibrated; promotion deliberately conservative. |
| Evidence-linked curriculum / recognition review | Experimentally supported | Maps evidence coverage to exercises; coverage is not accuracy proof. |

## Linux worker, synchronization and operations

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Portable standalone worker (`worker_runtime.py`, `worker_cli.py`, `worker_protocol.py`) | Implemented | Authorization token hash, single lock, heartbeat, monitor thread, start/pause/resume/stop/recover, stale-lock cleanup, SIGINT/SIGTERM, protocol `0.1.0`. |
| Linux resource management (`resource_monitor.py`) | Implemented | `/proc` CPU/RSS, `nice`, idle via `xprintidle`/GNOME D-Bus/gnome-screensaver with explicit unavailable reason, CPU/RAM throttling, optional `nvidia-smi` presence only, no GPU model. |
| Signed local-folder synchronization (`sync.py`) | Implemented | HMAC-SHA256 pairing signatures, SHA-256 checksums, six package types, duplicate/stale/`.part`/tamper/version/unauthorized handling, conflicts, rollback, no executed code. |
| Retention and archival (`maintenance.py`, `retention.py`) | Implemented | Cycle/campaign archival, archive trimming, sync-log pruning, safe recording cleanup preview. |
| Portable Linux worker package | Implemented | `dist/lwc-worker-linux-0.1.0.tar.gz` and manifest; build script verifies archive safety, hashes, launcher mode, no service/system changes, no network imports. |
| Windows-side SSH worker controls and sync script (`remote_worker.py`, `scripts/wimblton_sync.py`) | Implemented | Fixed remote commands only; signed package transfer through `.part` temp files. Requires user-configured SSH host and credentials not stored in repo. |
| Linux deployment and endurance | Partially verified | Documented deployment on Zorin OS 18.2 with user systemd service, health checks and short benchmarks (20 iterations). Multi-hour endurance and proven learning gains remain unverified. Service unit/credentials not in repo. |
| GPU inference in worker | Planned / disabled | CPU-first; idle-GPU option stored but no model loaded; optional GPU detection only. |
| Authorized game test-environment adapter | Planned | `integration_hook()` boundary prepared; `connected_to_game: False`, no automation. |

## Tests, documentation, packaging and transfer

| Capability | Status | Evidence and notes |
| --- | --- | --- |
| Automated test suite | Implemented | 23 test files; documented Windows run 1658/1658 (2026-12-17), Linux 1628/1661 with 33 platform-specific failures. Not rerun for this preservation transfer. |
| Documentation and design history | Implemented | README, STRATEGY_v2, LIVE_RECON_v1, PHASE0/PHASE1 reports, M1 validation plan, TRAINING_ACADEMY_ROADMAP, DEVELOPMENT_NOTES, real-evidence/reliability reports, benchmarks, UI previews. |
| Sanitized real-game fixtures | Implemented | `tests/fixtures/real_20261216` (11 frames), `tests/fixtures/real_gameplay_20261216` (2 captures), `evidence/m1` (11 draft cases). Personal paths sanitized. |
| Packaging scripts | Implemented | Ruleset build/extract, Linux worker package builder, sync task wrapper, shortcut installer. |
| Git history preservation | Not available | Source folder had no `.git` directory; no prior history could be preserved. |
| DEVELOPMENT_CHECKPOINT.json / MASTER_DEVELOPMENT_PLAN.md | Created for transfer | Not present in the source folder; created from existing docs for this repository. |
| Newer Windows WebView2 integration | Planned (separate repository) | Newer app exists at `war-cabinet-app`; this repo has no HTTP API/sidecar yet. See `INTEGRATION_GUIDE.md`. |
| iPhone PWA integration | Planned (newer application) | Not implemented in this repository; PWA cannot run Python/Tesseract/Ollama/capture locally. See `INTEGRATION_GUIDE.md`. |
