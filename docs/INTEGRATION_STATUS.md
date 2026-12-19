# Integration status — Python backend and the newer app

Updated 2026-12-19 (working tree; changes are local commits, not pushed or released).

## Starting points

| Repository | Recorded baseline | Current state |
| --- | --- | --- |
| `local-war-cabinet-core` | `main` at `0151a61` | Loopback API, adapter, schema v10 order lifecycle, headless game workspace, continuous LiveRecon control and event-driven analysis added |
| `War Cabinet Mobile` | `main` at `32cfc1e`, release 1.0.1 | Desktop shell sidecar control, web backend client and connected UI added; web version files moved to 1.1.0 (not yet deployed) |

## Decisions enforced

- The Python ruleset `cow-2.0-2026.12` stays authoritative; the newer `cow-1.0` engines (Swift, C#, JS) remain the offline fallback.
- `cabinet.db` has one writer: the Python process. The Windows shell and the web app use `lwc.api` over loopback (`127.0.0.1`, ephemeral port, per-launch token in `X-LWC-Token`, constant-time compare).
- Schema v10 is additive: `campaign.campaign_uid`, and order lifecycle columns on `recommendation` (`order_uid`, `department`, `status`, `decision_at`, `commander_note`, `reason`, `guided_steps`, `expires_at`, `completed_at`, `failure_reason`). A verified backup is written before a v9 → v10 migration.
- Campaign identity is the `campaign_uid` (the app's UUID). Import matches by that id, never overwrites a decided order or a confirmed/protected record, and never invents missing values.
- Orders remain advisory; nothing is sent to the game. LiveRecon reads the visible client area only (capture + OCR). AI vision is off; the local text model is used by advisor chat only when Ollama is reachable, with a rules-only fallback.
- No credentials, tokens or campaign data are published. No push, page deployment or release was made in this step.

## Implemented

### Python backend (Phase 2)

- `lwc/api.py` — standard-library loopback API. Prints one JSON line with port, token and pid to stdout; binds `127.0.0.1`; token required on every request (missing/wrong → 403); CORS preflight for `https://warcabinet.local`. Endpoints:
  - `GET /health` — Version, API version, ruleset (`cow-2.0-2026.12`), schema 10, data folder, app ruleset `cow-1.0`.
  - `GET /v1/campaigns`, `POST /v1/campaigns` — List and create rounds.
  - `GET /v1/campaigns/{uid}/snapshot` — Interchange document (`schemaVersion` 1, `campaign`, `orders`).
  - `POST /v1/campaigns/{uid}/import` — Import an interchange file or web store export; rejects a newer schema with a plain message.
  - `POST /v1/campaigns/{uid}/intel/text` — Recognised text → Python classifier/parsers → provisional records and conflicts (province table, espionage, map, and the economic panels via `economy.observe_text`).
  - `GET /v1/campaigns/{uid}/intel`, `POST …/intel/{id}/confirm|correct|retire|dispute`, `POST …/conflicts/{id}/resolve`.
  - `GET /v1/campaigns/{uid}/briefing?level=`, `POST …/advisor/chat`.
  - `GET/POST …/orders`, `POST …/orders/{id}/decision` (approve/reject/defer/start/complete/fail/expire; outcome-only updates accepted).
  - `GET …/records/province/{name}`, `…/records/army/{name}`, `…/records/player` — Read-only dossier views.
  - `GET /v1/windows`, `POST /v1/workspace/launch|select|detect|layout`, `GET /v1/workspace/status`.
  - `POST /v1/liverecon/start|pause|resume|stop`, `GET /v1/liverecon/status`.
  - `GET /v1/events?since=&campaign=&wait=` — Revisioned change log, coalesced automatic briefing, optional long poll.
- `lwc/adapter.py` — Python ↔ app interchange shape (campaign, provinces, armies, intel, economy, research, diplomacy, market, objectives, orders), briefing shape, advisor chat, dossier views, import/reconciliation.
- `lwc/workspace.py` — Headless game workspace: visible-window list scored for Call of War, automatic detection, manual selection, browser launch through existing `lwc.ui.workspace` helpers (normal profile), dock rectangle suggestion/application. Reuses `lwc.capture`; no Tk root.
- `lwc/events.py` — Revisioned event hub; one coalescing analysis worker (2 s quiet / 10 s maximum wait), `wait_since`, and module-level publish attached by the API. `intel.add`, `intel.add_live` and conflict resolution publish changes.
- `lwc/db.py` — Schema v10 migration with backup, stable campaign uid helpers, order lifecycle (`add_order`, `orders`, `get_order`, `update_order`, `decide_order`).
- Small hooks: `lwc/geography.py` stores `terrain`/`capital` extras with province data; `lwc/intel.py` publishes record changes; `tests/test_api.py`, `tests/test_adapter.py`, `tests/test_workspace_api.py` added to `run_tests.py`.

### Windows shell and web app (Phase 2 and the presentation side of Phase 3)

- `windows/WarCabinet.Desktop/Program.cs` — **Backend** menu with status, **Connect backend** and **Disconnect backend**. Starts `python -m lwc.api --port 0` (configured python path, then `python`, then `py -3`), sets `LWC_DATA_DIR` to `%LOCALAPPDATA%\LocalWarCabinet`, reads the one-line announcement, verifies `/health` with a short timeout, keeps the token in memory only, kills the child on exit. Bridge messages `backend`, `backendStart`, `backendStop`. The core folder is found from `backend.json`, `LWC_CORE`, nearby folders, or a folder picker.
- `web/backend.js` — Dependency-free loopback client (token never stored).
- `web/app.js` — Backend/Offline preview indicator in the top bar; automatic connect on launch when the shell has a backend; round list and snapshots synced from Python; automatic game-window detection and continuous LiveRecon auto-start; LiveRecon controls; Python review queue (confirm, retire, conflict resolution); pasted text sent to Python; order decisions sent to Python; Python briefing; advisor chat; settings panel with **Send Current Round to Python**; unknown morale shown as not observed.
- `web/native.js`, `web/sw.js`, `web/engine.js` (unknown morale handling), `web/version.json`/`package.json` (1.1.0), `.github/workflows/web.yml` (`node --check web/backend.js`).

## Verification on this machine (2026-12-19)

### Gameplay observation, collection and performance update (backend 0.2.0)

- **Committed:** guided `Collect All Intelligence` checklist and persisted session (15 groups, full and quick modes, pause/resume/cancel/recovery, completion event and automatic deep Cabinet analysis), bounded background Cabinet analysis worker, collection and Cabinet API routes, and a private backend runtime release workflow.
- **Live reliability:** SQLite now uses WAL, `NORMAL` synchronous mode and a 15-second busy timeout; backups use SQLite's online backup API after a WAL checkpoint. Geography sync is incremental (`since_id`) and hot snapshots/cycles/dossiers read `provinces(sync=False)`. The automatic analysis cycle caches the full briefing instead of rebuilding it on every change.
- **Diagnostics:** separates capture attempts, changed frames, duplicate skips, queue-replaced frames, capture errors, unreadable screens and inactive-window skips; measures capture rate, OCR, queue wait, storage, ministry analysis, API response and database operation times. The current window title is checked before capture and non-game windows are skipped. The top strip is read for the day and speed when OCR cannot see the clock, and unknown days stay `None`/`0` instead of Day 1.
- **Parsers:** explicit diplomacy/coalition, battle report and standings lines are read conservatively; values without an explicit label/outcome are not invented.
- **Tests on the build Mac (Python 3.9.6, Pillow 11.3.0, pytesseract):** `test_collection.py` **34/34**, `test_api.py` **124/124**, `test_cycle.py` **24/24**, `test_adapter.py` **23/23**, `test_workspace_api.py` **25/25**; live non-Tk suites **129/129**; geography non-Tk checks **49/50** (one pre-existing schema-version expectation at v9). Tk suites still abort on the headless Mac. Web tests on Node: **PASS 1,802 checks** and all shipped scripts pass `node --check`. The private backend workflow passed and published `backend-v0.2.0`; the private desktop workflow's Windows 11 host/installer/portable job passed for `v1.2.0-desktop-win11`.
- **Not yet verified on Windows 11:** the remote backend release download/install path, Windows notification, real gameplay capture and the new desktop layout still need the target PC run.

### Continuous campaign and diagnostics update

- **Committed:** event-driven cycle (ministries → Inspector General → Chief of Staff → saved operation report), schema v11 campaign clock and report history, `GET /v1/campaigns/{uid}/cycle`, `GET/POST …/clock`, `GET …/diagnostics`.
- **Automatic clock:** recognised text records the in-game day and speed (for example `Day 128`, `Speed: 2x`), and the LiveRecon OCR reader wrapper stores the clock from each frame; the clock can also be set by hand.
- **Diagnostics:** the endpoint aggregates the detected window and capture state, live counters and errors, recent recognition results, saved intelligence counts, ministry/Inspector General activity, database schema/size/backup count, dependency availability and recent errors.
- **OCR path:** `LWC_TESSERACT_CMD` (set by the Windows shell when it finds or installs Tesseract) overrides the configured Tesseract command in the sidecar.
- **Tests on the build Mac (Python 3.9.6, Pillow 11.3.0, pytesseract):** `test_api.py` **112/112**, `test_cycle.py` **24/24**, `test_adapter.py` **23/23**, `test_workspace_api.py` **25/25**; existing non-Tk suites were re-checked with no regressions. Web tests on Node 22.24.0: **PASS 1,787 checks**; desktop shell rebuild: **0 errors** (one pre-existing WindowsBase warning).

### Earlier verification in this session

- Focused tests: `test_api.py` **97/97**, `test_adapter.py` **23/23**, `test_workspace_api.py` **25/25** (Python 3.9.6, Pillow 11.3.0, pytesseract, macOS build Mac).
- Existing non-Tk Python suites re-run: `test_engine` 12/12, `test_parsing` 5/5, `test_intel` 72/72, `test_hidden_subprocess` 9/9, `test_capture` 4/5 (Windows-only window list check).
- Tk Python suites (`test_live`, `test_workspace`, `test_command_center`, `test_app_quality`, `test_app_intel`, `test_m1`, ...) abort on this headless Mac when a Tk root is created; they were not changed in behaviour and still need the Windows run. `test_phase3`/`test_phase4` are partial here because Tesseract is not installed.
- Web: `node web/tests/run.mjs` → **PASS 1775 checks** (Node 22.24.0); `node --check` on `app.js`, `engine.js`, `backend.js`, `native.js`, `sw.js`.
- Windows desktop shell: compiled on macOS with a temporary .NET 9 SDK and local NuGet feed (`dotnet build windows/WarCabinet.Desktop/... -p:EnableWindowsTargeting=true`) → **0 errors** (pre-existing WindowsBase MSB3277 warnings). Not packaged.

## Not yet verified

- Real Windows 11 run: sidecar start from the shell, real Call of War window detection, client-area capture, Windows OCR/Tesseract and LiveRecon on a live game.
- Migrating a real existing `cabinet.db` from v9 to v10 and confirming the backup and row counts on the user's PC.
- Advisor chat against a real local Ollama model (rules-only fallback is tested).
- The WinForms shell's own window docking/collapse/fullscreen/Ctrl+Alt+S hotkey (still in the Tk workspace); the API/UI can detect/select/launch the game window and compute/apply its dock rectangle.
- Phases 4–7: ministries, Inspector General, player dossier (backend API provides a first read-only view), private iPhone pairing, Training/Wimblton integration, packaging and release.
- The public mirror and deployed Pages/desktop release were not touched; visibility and contents still need the pre-push check.

## Recovery

- Stop the sidecar with **Backend → Disconnect backend** (or the web app's **Stop Python Backend**); it also exits with the shell.
- A migration backup is written under `<data folder>\backups` before v9 → v10 changes.
- Offline mode is unchanged: without the backend the web app keeps working from its own store and the existing JS engine (`Offline preview`).
- Local commits can be reverted with the usual git tools; nothing was pushed.
