# Local War Cabinet — Training Academy and Continuous Learning Roadmap

Date: 2026-12-17
Scope: Training Academy (offline practice), independent Training Supervisor,
automatic evidence collection, controlled knowledge transfer and the future
authorized test-environment boundary. Local tools only. No cloud service, paid API
or game automation.

## 1. Architecture audit (before implementation)

The existing Local War Cabinet had 20 test files with 1,217 checks and one main
SQLite database (`cabinet.db`, schema v9). The following components were already
present and reusable:

| Existing component | Reuse in the Training Academy |
| --- | --- |
| `lwc/db.py`, `lwc/paths.py` | Campaign records, schema helpers, data-folder routing. New academy paths live beside `cabinet.db`, never inside it. |
| `lwc/rules.py`, `lwc/knowledge.py`, `lwc/data/cow_rules.json` | Offline ruleset reference (`cow-2.0-2026.12`), coverage, sources, unknown/estimated topics. Used to pin and audit practice results. |
| `lwc/classify.py`, `lwc/recorder.py` | Screen classification, dHash and perceptual Hamming distance. Reused for evidence classification and dedupe. |
| `lwc/live.py`, `lwc/collect.py` | Passive Live Recon process frame, provenance fields, session/frame model. Evidence hook added at the existing process-frame boundary. |
| `lwc/strategy.py`, `lwc/advisor.py` | Advisory context pipeline. Trusted lessons are appended as labelled advisory context only when active. |
| `lwc/reliability.py` | Process/DB/service/backup audit. Kept as the general reliability view. |
| `lwc/ui/briefing_center.py`, `lwc/ui/widgets.py` | Notebook/tab patterns, themed cards, text blocks, trees and buttons. Reused for the new tab. |
| `run_tests.py` check style | New checks follow the same count-and-report style so the complete suite stays one command. |

Main database schema version stays **9**. No existing campaign table or record is
changed by training operations.

## 2. Implemented architecture

### Separate storage

* `lwc/paths.py` adds:
  * `academy_dir()` → `<data>/academy`
  * `academy_db_path()` → `academy/academy.db` (registry, settings, designations,
    lessons, knowledge, supervisor runs/findings)
  * `training_campaigns_dir()` and `training_db_path(id)` →
    `academy/campaigns/training_<id>.db` (one independent database per training
    campaign for state, decisions, events, checkpoints, exercise results, runs)
  * `evidence_db_path()` → `academy/evidence.db`
  * `evidence_library_dir()` → `academy/evidence_library/`
* The main campaign database (`cabinet.db`) is never opened for writing by the
  Training Academy.

### Offline sandbox — `lwc/academy_sim.py`

* Deterministic seeded turn-based practice simulator, version `academy-sim-1.0`,
  pinned to ruleset `cow-2.0-2026.12`.
* 13 scenario categories: economic development, resource management, research
  priorities, military production, defensive planning, offensive planning, army
  composition, combat simulation, territorial expansion, diplomacy, coalition
  strategy, victory-point management and long-term strategic planning.
* Every scenario has an objective, focus actions, initial state overrides,
  difficulty modifiers, and an explicit `incomplete_mechanics` list.
* Missing official building/research values are practice-only values and are
  labelled as such. The simulator does not invent missing game statistics.
* 13 allowed practice actions; one seeded strength comparison for combat.
* `auto_action` follows scenario focus but avoids known pointless loops: it builds
  strength when an attack is too weak, picks valid building/fort targets, and
  changes fallback action when the scenario focus is exhausted.
* Exercise evaluation records objective progress, score, turn count, status
  (`in_progress`, `passed`, `partial`, `failed`, `needs_review`) and the
  incomplete-mechanics note.

### Training registry and runner — `lwc/training.py`

* Academy schema and per-campaign schema, context-managed connections.
* Campaign registry: create, get, list, rename, default, status.
* Persistent state save/load, events, reset, checkpoints with pruning, latest
  checkpoint restore, and crash recovery from the registry checkpoint if a
  campaign database is missing or corrupt.
* Runs:
  * synchronous `run_turns` with accelerated (zero delay) or normal speed;
  * one low-priority background worker thread named `lwc-training-worker`;
  * `start_auto_run`, `request_pause`, `resume_training`, `stop_auto_run`,
    `shutdown_runs`, `training_run_status`, `active_worker_count`;
  * pause waits without advancing the turn; stop joins the thread;
  * at most one active background training worker.
* Resource settings in academy settings: CPU-first, low-priority background
  training (`SetThreadPriority(-1)` on Windows, `os.nice` elsewhere), idle-only
  GPU option stored for future optional use, GPU inference forced off, turns per
  run clamped, normal delay, checkpoint retention.
* Windows no idle-GPU model is loaded in this build. Training is CPU-only.

### Learning architecture — `lwc/learning.py`

* Persistent decision memory: chosen action, alternatives, reasoning, expected
  outcome, actual outcome, outcome status, mistakes, score, confidence, revisits.
* Experience replay ranks informative past decisions (mistakes, failures, thin
  reasoning) for review.
* `extract_lessons` groups evaluated decisions by action in one training campaign
  and builds experimental lessons with evidence count, success/failure counts,
  confidence (`(success + 0.5) / (total + 2)`), source decision ids and versioned
  lesson revisions.
* `revisit_decisions` re-reads old decisions against current lessons and stores a
  reassessment note without changing the original actual outcome.
* No continuous neural-network retraining. Memory is lightweight SQLite plus
  retrieval, replay and rule refinement.

### Independent Training Supervisor — `lwc/supervisor.py`

* Runs independent checks and stores a run plus findings in `academy.db`.
* Check areas:
  * progress (turn, objective, decisions, exercise results, pending outcomes);
  * repeated mistakes (same mistake key twice or more);
  * reasoning quality (too-short reasoning, repeated over-optimistic expectations);
  * unsupported assumptions (certainty wording without visible-evidence wording,
    unknown simulator actions);
  * ruleset accuracy (offline ruleset availability, scenario pin match, key
    generic unit names, unknown/estimated topics, explicitly incomplete mechanics);
  * real-evidence coverage gaps for simulator areas;
  * improvement measurement across the early and later halves of evaluated
    decisions (refuses to claim improvement with fewer than 4 evaluations);
  * lesson gate (evidence, confidence, successes greater than failures);
  * exercise recommendations based on repeated mistakes, failed actions and weak
    exercise scores.
* Challenges the training agent with explicit questions/verdicts instead of
  automatically accepting conclusions.
* Lesson gate outcomes: `supervisor_endorsed` or `challenged`, with reasons and
  lesson revision records.
* Controlled promotion only through `promote_lesson` or explicit
  `supervise(..., promote_ready=True)` after a fresh gate. Weak or unapproved
  lessons are refused.

### Knowledge transfer — `lwc/learning.py` + `lwc/supervisor.py`

Five separate categories:

1. `confirmed_game_mechanics` (needs source references; recorded only)
2. `observed_gameplay_evidence` (needs source references; recorded only)
3. `experimental_strategies` (recorded only)
4. `unverified_hypotheses` (recorded only)
5. `validated_strategic_lessons` (pending validation, can be promoted)

Promotion requirements: category `validated_strategic_lessons`, supervisor
approval, at least 3 evaluated decisions, confidence >= 0.65, source decision
references present. Promotion and rollback keep revision history. Rollback marks
the item inactive/`rolled_back`, returns the lesson to `supervisor_endorsed` and
removes the trusted text from Campaign Advisor context.

Campaign Advisor integration (`lwc/strategy.py`): `advisor_context_text()` is
appended only when trusted lessons exist. In a fresh database the Campaign
Advisor output is unchanged. Trusted lessons are labelled advisory practice
lessons, not game facts.

### Automatic evidence collection — `lwc/evidence_library.py` + `lwc/live.py`

* `evidence.db` plus a copied local library. Live Recon calls
  `collect_from_live` inside `process_frame`; failures never stop live analysis.
* Useful screen categories: Army Information/composition, Military production,
  Diplomacy/Coalition, Espionage, Economic information, Province Administration,
  Research, Construction, Stock Market, Battle reports and Geographic views.
* Rejects unknown panels, empty/missing files, homepage/login/browser content,
  and library limit overflow.
* Deduplicates by SHA-256 content hash and by dHash Hamming distance <= 2 within
  the same screen/category, including near duplicates with one changed pixel.
  Duplicate events are counted; the first copy is kept.
* Stores provenance (session, frame, observed time, original path, reader/screen
  fields when supplied), label, category, dimensions, bytes and created time.
* Searchable by text, category, screen, campaign, session and limit.
* `simulator_hints()` maps evidence coverage to simulator areas and labels missing
  areas as unverified; it states that coverage is not accuracy proof.
* Live snapshot reports `evidence_saved` and `evidence_duplicates`.

### Campaign designation and passive authority

* `campaign_designation` table in `academy.db` supports Main campaign, Training
  campaign and Observation-only for manually selected main-DB campaigns.
* `authority_for`: main → `advisory_only`; training → `offline_training_only`;
  observation-only → `observation_only`; a future test environment returns
  `test_environment_authorized_future` only when both Bytro authorization and
  test-environment flags are explicitly supplied, and never enables automation.
* `automation_status` always reports `automated_participation: False`,
  `automation_implemented: False` and `live_call_of_war_automation: disabled`.
* `integration_hook()` prepares the future authorized test-environment boundary
  (`academy_sim.new_state`, `academy_sim.step`, `training.load_state/save_state`,
  `learning.record_decision/apply_outcome`) while `connected_to_game: False`.
* Future Linux training worker: the sandbox is pure Python and CPU-only; the
  local database functions form a stable worker boundary. The local portable
  protocol is now in `lwc/worker_protocol.py` (see section 6). No remote worker,
  network transport or remote deployment is configured or started.

### Interface — `lwc/ui/training_center.py`, `lwc/ui/app.py`, `lwc/ui/workspace.py`

* Tab 15 **Training Academy** with short workspace label **Train**. Tabs 0–14
  retain their indices and titles.
* Sections: Status, Exercises, Decisions & Outcomes, Performance, Lessons,
  Supervisor, Knowledge Queue, Evidence Library, Resources, Continuous Learning.
* Top controls: campaign selector, New training campaign, difficulty/speed,
  Run accelerated, Run normal, Pause, Resume, Reset, Save checkpoint, Restore
  latest, Run supervisor, designation selector/apply, authority text.
* Sidebar direct shortcut **Training Academy** under the command card.
* Closing the app shuts down training workers.

## 3. Implementation phases

Phase 1 — Foundations (implemented and verified)
- Audit and reuse map; separate storage; sandbox; 13 scenarios; controls;
  checkpoints/recovery; resource settings; tests.

Phase 2 — Experience memory and supervisor (implemented and verified)
- Decision/outcome memory; replay; revisits; lessons/revisions; supervisor
  checks/challenges/recommendations; lesson gate; knowledge categories;
  promotion/rollback; Campaign Advisor context; tests.

Phase 3 — Evidence and interface (implemented and verified)
- Evidence library, dedupe, search, live hook, simulator hints; designation and
  passive authority; Training Academy UI; sidebar shortcut; screenshots; docs;
  full regression.

Phase 4 — Continuous independent learning (implemented and verified 2026-12-17)
- See section 6: autonomous cycle, adaptive curriculum, long-term campaigns,
  independent supervisor assessment, continuous controls and recovery,
  practice-only and OCR knowledge guards, evidence-linked curriculum, local
  portable worker protocol and Continuous Learning UI.

Phase 5 — Future, not implemented (needs separate authorization)
- Authorized Bytro test-environment adapter using `integration_hook` entry points.
- Remote copy of the portable Linux worker to Wimblton after local verification,
  including a Linux idle-input source, explicit queue/transport and deployment
  approval; no network service exists now.
- Optional idle-GPU inference only if a model is added and the user explicitly
  enables it; currently forced off.
- More advanced calibration of simulator values against verified real evidence.
- Richer adaptive scenario generator and multi-turn planning agents.

## 4. Limitations

* The offline simulator is a teaching sandbox, not the official game engine.
  Hidden units, fog of war, full combat rounds, building slots, queues, research
  blueprints, Stock Market depth, weather and human diplomacy are simplified or
  unknown. Practice values are not official numbers.
* Auto practice policy is a simple deterministic heuristic. Some scenarios finish
  below the objective target; the supervisor records this and recommends repeat
  exercises rather than hiding it.
* Confidence is a simple evidence-ratio formula, not a statistically calibrated
  probability.
* Evidence classification depends on existing Live Recon screen recognition;
  panel OCR/recognition accuracy is not proven by collection alone.
* Evidence coverage hints show which areas lack real screenshots; they do not
  prove recognition accuracy.
* Promotion is gated and conservative. No automated participation in Call of War
  is implemented, and live games stay passive.

## 5. Recommended next steps

1. Collect real screenshots of each useful panel manually during normal play and
   compare the evidence library with recognition results.
2. Use supervisor recommendations to run repeated exercises and inspect lessons
   that remain `challenged`.
3. Add scenario-specific success criteria or stronger practice policies only after
   checking against confirmed rules and real evidence.
4. Build an authorized test-environment adapter later, behind the documented
   `integration_hook`, with explicit user authorization and no change to passive
   live-game defaults.

## 6. Continuous independent learning (implemented and verified 2026-12-17)

### Components

* `lwc/academy_sim.py`: five strategy policies (`balanced`, `economy_first`,
  `defense_first`, `aggressive`, `diplomatic`), private-copy plan simulation,
  strategy comparison, persistent 48-turn long-term state, seven objective areas
  and summary/labelling of incomplete mechanics. Scenario categories stay at 13;
  `long_term_strategic_planning` is the long-term campaign scenario.
* `lwc/autonomous.py`: tables `learning_cycle`, `cycle_iteration`, `curriculum`,
  `long_term_campaign`, `learner_meta` in `academy.db`. Persistent cycle pipeline:
  evaluate knowledge, analyze weaknesses, select exercise, compare strategies,
  execute offline, record lessons, ask supervisor, run baseline plus two fresh
  unseen-seed evaluations, assess independently, update curriculum, checkpoint,
  repeat. Adaptive priority uses repeated mistakes, insufficient knowledge, poor
  performance, unverified assumptions, recent real evidence, verified ruleset
  fingerprint changes and unsuccessful objectives. Difficulty (easy -> normal ->
  hard) increases only after supervisor genuine improvement and competence checks.
  It never increases from repetition alone.
* Continuous controls: Start, Pause, Resume, Stop, Recover, one synchronous
  iteration, train only while idle (Windows `GetLastInputInfo`), max CPU duty
  cycle, max RAM guard, max daily workload, auto checkpoint every iteration,
  single thread named `lwc-academy-cycle`, low process priority, duplicate worker
  refusal, recovery of abandoned cycles as `interrupted`, and persistent controls.
* `lwc/supervisor_assess.py` plus wrappers in `supervisor.py`: independent
  baseline, observation history, unseen evaluations with seen-seed refusal,
  strategy consistency, economic sustainability, objective completion, repeated
  mistakes, overconfidence, knowledge quality and recognition review. Stored in
  `supervisor_observation`, `supervisor_baseline`, `supervisor_evaluation` and
  `supervisor_assessment`. The training agent cannot grade itself.
* `lwc/learning.py`: guards reject practice-only simulation values for confirmed
  game mechanics and low-confidence/unverified OCR for observed gameplay evidence.
  Existing lesson gate, revisions, promotion and rollback stay in control of
  trusted strategic lessons.
* `lwc/evidence_library.py`: `evidence_trust`, `recent_items` and
  `recognition_review` classify verified vs unverified/unknown OCR, report
  recognition/simulator-coverage gaps and map categories to exercises without
  treating unverified OCR as fact.
* `lwc/worker_protocol.py`: local-only JSON job/result envelopes with SHA-256
  checksums, POSIX relative layout, canonical version `0.1.0`, knowledge format
  version `1`, knowledge snapshot export/validation, roundtrip execution and
  local verification. Future Zorin Linux target **Wimblton** is planned, not
  deployed. No network code exists.
* `lwc/ui/training_center.py`: tenth section **Continuous Learning** with five
  inner views (Cycle & Metrics, Adaptive Curriculum, Iterations, Long-term
  Campaign, Portable Worker); resources panel shows continuous metrics and
  protocol boundary. Closing the app stops the cycle worker.

### Measured sustained offline benchmark

`scripts/continuous_learning_benchmark.py --iterations 8` in a temporary data
folder; JSON in `docs/continuous_learning_benchmark.json`:

* 8 iterations in 22.105 s, CPU 5.234 s (23.7% of wall time including CPU-guard
  waits), peak RAM 33.5 MB, 8 checkpoints, DB growth 1.184 MB.
* Duplicate Start refused; simulated unexpected shutdown recovered 1 cycle at
  `auto-cycle-1-iter-8`, resumed 2 extra iterations to 10 total.
* Final: CPU 6.593 s, peak RAM 33.7 MB, DB 0.055 -> 1.238 MB (+1,241,088 bytes,
  10 campaign DB files), 10 supervisor assessments (1 genuine, 8 `not_yet`,
  1 `declining`; 9 unproven/declining claims blocked), 22 lessons recorded,
  9 scenarios attempted, 1 difficulty increase (long-term easy -> normal),
  long-term score 56.41 -> 66.14, objective 50.3% -> 54.9%, overall 45.0% ->
  51.3%, 7 incomplete mechanics labelled.
* No cycle/training threads remained; existing campaign data preserved.

### Limitations and next steps (superseded by section 7)

* Baseline uses the balanced policy. Scenarios where no alternative policy beats
  balanced honestly stay `not_yet` and do not gain difficulty; this is the
  supervisor blocking unsupported improvement claims, not a hidden failure.
* The benchmark is a short run on one Windows PC; multi-hour endurance and the
  Linux worker on Wimblton are not tested. Section 7 adds Linux idle detection
  (xprintidle / GNOME-Mutter D-Bus / gnome-screensaver) with an explicit reason
  when no idle source is available.
* No remote deployment to Wimblton occurred. Section 7 adds the standalone
  worker, signed local-folder sync, retention and verified portable package.
  Next step: user-approved copy to Wimblton and a real Zorin OS run.
* Simulator values remain practice-only; strategic policies are simple heuristics
  and long-term campaign turns are condensed with simplified events.

---

## 7. Distributed Training Worker (implemented and verified locally 2026-12-17)

Status: implemented, tested locally, packaged locally. **Not deployed to Wimblton.**
No existing Linux service, project or system setting was changed.

### What was added

* **Portable standalone worker** (`lwc/worker_runtime.py`, `lwc/worker_cli.py`):
  Windows/Linux offline worker with explicit authorization token hash, single
  process/thread lock, heartbeat, monitor thread, persistent cycle execution,
  pause/resume/stop/recover, stale-lock cleanup and clean SIGINT/SIGTERM
  shutdown. It reuses the autonomous cycle (adaptive curriculum, long-term
  simulations, supervisor, checkpoints, local experience DBs), so it continues
  when Windows is offline.
* **Linux resource management** (`lwc/resource_monitor.py`, `lwc/reliability.py`,
  `lwc/autonomous.py`, `lwc/training.py`): CPU from `/proc/stat`, RSS from
  `/proc/self/statm`, idle via `xprintidle` / GNOME/Mutter D-Bus / gnome-screensaver
  with explicit unavailable reason, `nice` priority, CPU/RAM throttling, health,
  optional `nvidia-smi` detection only (`models_loaded=False`). CPU-first; no GPU
  model is loaded.
* **Controlled sync** (`lwc/sync.py`): signed JSON packages in a user-managed
  shared folder; HMAC-SHA256 pairing-code signatures and SHA-256 package/payload
  hashes; six package types (validated lessons, supervisor findings, training
  progress, ruleset updates, selected evidence, knowledge revisions); duplicate,
  stale, `.part`, corrupt/tampered, version/ruleset mismatch and unauthorized
  sender handling; conflict log/resolution; package and remote rollback;
  local-rollback preservation; OCR trust labels on evidence. No network service,
  no port and no shared writable SQLite DB; received code is never executed.
* **Retention/archival** (`lwc/maintenance.py`): old `cycle_iteration` rows to
  `academy/archive/cycle_archive.db`, inactive campaign DBs to
  `academy/archive/campaigns/` with registry path update, archive trimming and
  sync-log pruning; autonomous cycle applies retention every 25 iterations.
* **Management UI**: eleventh Training Academy subtab **Training Worker** plus
  sidebar shortcut. Shows authorization, availability, training state, current
  exercises, resource use, last sync, pending validated lessons, supervisor
  findings, errors/recovery, and Start/Pause/Resume/Stop/Recover/Authorize,
  sync import/export and retention controls.
* **Local package tooling**: `scripts/build_linux_worker_package.py` builds
  `dist/lwc-worker-linux-0.1.0.tar.gz` with `lwc-worker` launcher and
  `INSTALL_LINUX.txt`; verifies archive safety, manifest SHA-256, launcher
  executable bit, no service/system changes, no network imports, and runs the
  extracted worker's isolated verification.
* **Tests**: `tests/test_worker.py` (96 checks) covers resource monitor, worker
  runtime/auth/lock/controls/recovery/CLI, sync/conflicts/rollback/security,
  retention, Training Worker UI and package build verification. Added to
  `run_tests.py`.

### Local endurance benchmark (Windows PC, isolated temp data)

`scripts/worker_endurance_benchmark.py --iterations 16 --max-cpu 60` -> JSON in
`docs/worker_endurance_benchmark.json`; PASSED all 11 verification measures:

* 16 iterations in 20.379 s; CPU 10.923 s (53.6% of wall); peak RAM 35.2 MB;
  16 checkpoints; live DB growth 1.805 MB; 4 long-term turns; duplicate start
  refused.
* Recovery after simulated shutdown: 1 interrupted cycle resumed, +2 iterations
  (18 total), checkpoints 16 -> 18; latest checkpoint restored.
* Final CPU 12.329 s, avg iteration 0.972 s, peak RAM 36.4 MB, process working
  set 34.5 MB, DB growth 2.031 MB across 18 campaign DB files.
* Learning: 9 scenarios, 46 lessons, 1 genuine improvement, 1 difficulty
  increase; long-term score 56.41 -> 66.14, objective 50.3% -> 54.9%.
* Supervisor: 18 assessments (1 genuine, 16 `not_yet`, 1 `declining`), 17
  blocked claims, 36 unseen evaluations on 36 unique seeds, seen-seed reuse
  refused. Repeated non-genuine run 17; repeated mistakes none recorded.
* Unseen scenarios: 1 positive score+objective iteration; mixed-scenario average
  score 79.9 -> 58.9 (-21.0), average objective 61.61%. The benchmark reports
  this negative change honestly; supervisor keeps weak claims blocked.
* Retention: 10 cycle rows archived; live DB 2.141 -> 1.977 MB, archive 0.219 MB,
  history preserved. No leftover worker threads, lock or training workers.

### Package verification (local only)

Historical local-only build: `dist/lwc-worker-linux-0.1.0.tar.gz`: 557,419 bytes,
73 files, SHA-256 `027078bb9d93fefd51efa70265957ac628ef4eb13f63f498751d13fad9a164c1`;
all 12 local package checks PASS. Superseded by section 8 deployment. The copy
in this repository was rebuilt from sanitized source for transfer (576,965
bytes, 75 files, SHA-256
`185bb4eeab37d9ee81e6a2b7914b6707879c39d89d6c150136cb904aea99c46a`; all 12
local checks PASS).

### Remaining limitations

* Actual run on Wimblton (Zorin OS, Ryzen 7 2700, 16 GB RAM) is not tested yet;
  Linux paths are unit-tested on Windows only until user-approved deployment.
* Short 16-iteration benchmark shows mostly `not_yet` genuine-improvement claims;
  unseen average score fell across mixed/difficulty-raised scenarios. Longer
  multi-hour runs and same-scenario unseen comparisons are still needed.
* Network-failure/interrupted-transfer behavior is tested using local files and
  corrupted/partial packages; real LAN shared-folder timing on two hosts is not
  tested.
* Shared-folder transport is user-managed; there is no automatic file watcher or
  service, by design (no system changes without approval).
* Optional GPU detection is presence-only and loads no model.

---

## 8. Wimblton deployment (user-approved, verified 2026-12-17)

Status: **deployed, enabled and running on Wimblton (Zorin OS 18.2)** with the
user's approval. Existing Linux services and projects were not changed.

### Installed state

* Transfer reused a user-configured SSH host entry with Windows OpenSSH
  `ssh.exe`/`scp.exe`. Host address, user name and key path are intentionally
  omitted from this repository. Package checksum was verified on Wimblton.
* Installed app: `~/.local/opt/lwc-worker-linux-0.1.0`; launchers
  `~/.local/bin/lwc-worker` and `~/lwc-worker`; data:
  `~/.local/share/LocalWarCabinet`.
* Deployed package: `dist/lwc-worker-linux-0.1.0.tar.gz` (568,188 bytes, 74 files),
  SHA-256 `2bd0ceae8216c49104b87c79d0706e62a7585781a7f589af8880d7a80bba0a9c`.
  (Final build includes the stable changed-only sync digest fix.) The copy
  tracked in this repository is the sanitized transfer rebuild (576,965 bytes,
  75 files, SHA-256
  `185bb4eeab37d9ee81e6a2b7914b6707879c39d89d6c150136cb904aea99c46a`).
* User service: `~/.config/systemd/user/lwc-worker.service`, enabled and active.
  CPUQuota=400% (25% of 16 logical CPUs), MemoryMax=1G, MemoryHigh=900M,
  Nice=10, `LWC_DISABLE_GPU=1`, `--no-idle --max-cpu 25 --max-ram 1024`,
  sync inbox/outbox every 120 seconds. Linger was already enabled.
* Launcher fix: resolves symlinks with `readlink -f` so the `~/.local/bin`
  launcher finds the app folder.
* Linux import fix: `lwc/capture.py` only loads WinDLL on Windows; worker modules
  import cleanly on Linux. Worker status detects another live worker process by
  lock/heartbeat and uses the running cycle config for health.
* Added `lwc.supervisor.baseline_for` wrapper for matched baseline lookup.

### Live verification on Wimblton

* Service health: active/running, healthy, no errors. Cycle 3 reached 60
  iterations and 60 checkpoints while checked.
* Resource sample over 10 seconds: 4.27 CPU-seconds, 2.67% of total system
  capacity (16 CPUs), systemd memory 47.4 MB, peak cycle RAM 55.2 MB,
  `LWC_DISABLE_GPU=1` present in the process environment, `models_loaded=False`.
* Crash recovery test: `kill -9` of the service process; systemd restarted it;
  cycle 3 resumed with `recovered_stale=1`, `resumed_from_saved=True`;
  iterations 30 -> 33 and checkpoints 30 -> 33 were kept; health healthy.
* Retention: `academy/archive/cycle_archive.db` and 43 archived campaign files
  in `academy/archive/campaigns/`.
* Existing services active before and after: local-art-studio, local-art-studio-engine,
  smutt-ace-step, smutt-guardian, smutt-local, smutt-qwen-gguf, smutt-sentinel.

### Native Linux endurance benchmark

`docs/wimblton_endurance_benchmark.json`; 20 iterations, max CPU 25%, max RAM
1024 MB, isolated temporary folder on Wimblton; **PASSED all 12 measures**:

* 20 iterations in 29.736 s; CPU 7.463 s (25.1% of wall, single-core figure =
  1.57% of total 16-CPU capacity); peak RAM 32.4 MB; 20 checkpoints; DB growth
  2.25 MB; 4 long-term turns.
* Simulated shutdown recovered 1 interrupted cycle, resumed +2 iterations
  (22 total, 22 checkpoints), latest checkpoint restored.
* Learning: 9 scenarios, 58 lessons, 1 genuine improvement, 1 difficulty
  increase; long-term score 56.41 -> 66.14, objective 50.3% -> 54.9%.
* Supervisor: 20 assessments (1 genuinely_improving, 20 not_yet, 1 declining),
  21 blocked/non-genuine iterations, 44 unseen evaluations on 44 unique seeds,
  seen-seed reuse refused.
* Matched evaluation (same scenario, consistent difficulty): 9 groups, 44
  evaluations, score change 0.00, objective change 0.00, 0/9 groups improved.
  Mixed-scenario average score change was -17.18; it is not used for
  improvement claims. Matched evaluation shows no proven improvement yet.
* Retention: archived 12 cycle rows; live DB 2.594 -> 2.391 MB; archive
  0.262 MB; history preserved. No leftover worker threads or lock.

### Automatic authenticated sync

* Pairing code (not stored in the project or docs) configured on both machines:
  Windows `windows-advisor` / `campaign_advisor`; Linux `linux-wimblton` /
  `training_worker`.
* Linux worker runs local signed package sync cycle every 120 seconds using
  `academy/sync/inbox` and `academy/sync/outbox`. It continues training when
  Windows is offline.
* Windows `scripts/wimblton_sync.py` uses SSH only as file transport:
  pushes changed signed packages to Linux inbox, runs one remote sync cycle,
  pulls Linux outbox packages atomically, imports locally, cleans transferred
  files. `.part` files are ignored/never treated as complete packages.
* Windows user scheduled task `LocalWarCabinet-WimbltonSync` runs
  `scripts/wimblton_sync_task.cmd` every 5 minutes; logon mode is
  `Interactive only`; test run result was 0. Live cycles exchanged 6 packages
  each way with 0 quarantined, 0 rejected, 0 unauthorized, 0 open conflicts.
* No network service or shared writable SQLite database. Received scripts or
  code are never executed.
* Windows-side controls in Training Academy -> Training Worker: Remote status,
  start, pause, resume, stop, recover, and Sync with Wimblton now. Remote
  operations send only fixed commands; unknown actions are rejected.

### Remaining limitations

* Scheduled Windows sync runs only while the signed-in Windows user is logged on (interactive
  task). The Linux worker itself runs without login because linger is enabled.
* Matched evaluation shows no proven improvement yet on the short 20-iteration
  run; most supervisor verdicts are honestly `not_yet`.
* Multi-hour endurance is still not measured; the 20-iteration run and live
  service checks cover startup, CPU/RAM limits, checkpoints, crash recovery and
  retention.
* Headless service has no desktop display session, so idle detection reports an
  explicit reason; continuous training is enabled with `--no-idle` as requested.
* Linux idle tools (`xprintidle`) are not installed; no system package was
  installed or system setting changed.
