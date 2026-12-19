# Performance, stability and reliability audit

Generated: 2026-12-17T06:15:46+00:00  
Method: withdrawn (headless) local Tk window, temporary cabinet data folder. No game window, browser, network or cloud service was opened.

## Lifespan measurements

- Startup to usable withdrawn window: **1.44 s**
- App RAM at startup: **65.1 MB** (peak 65.1 MB)
- Open all 15 notebook tabs once: **0.71 s**
- Switch short / medium / detailed briefing: **0.01 s**
- 20 briefing refresh cycles: **6.54 s** (327.0 ms per cycle), CPU spent 6.188 s, RAM change 0.1 MB (65.1 -> 65.2 MB; peak 66.3 MB)
- Workspace mode on/off RAM change: 0.0 MB
- Threads: 1 at startup, 1 after cycles
- Shutdown: **0.55 s**; leftover lwc threads: none

## Database and growth

- File: `<temp>\lwc_rel_audit_data\cabinet.db`
- Size: 0.742 MB; schema 9; integrity OK: True; free pages 0.0%
- Growth probe: 500 rows grew the file by 0.133 MB (0.27 KB per intel row). Synthetic rows added only to the temporary audit database; no real campaign data touched.
- Backups kept: 2 (limit 12)

## Backup and recovery

- Copy restored from backup and checked: OK = True, source integrity = True, restored integrity = True, row counts match = True, seconds = 0.031
- Message: ok; rows {'campaign': 1, 'observation': 0, 'intel': 0, 'recommendation': 0, 'event': 0, 'unit': 169, 'rule': 99, 'command_profile': 1, 'command_agreement': 1, 'command_history': 3, 'command_alert': 1, 'diplomatic_identity': 0, 'diplomatic_alias': 0, 'diplomatic_member': 0, 'military_army': 0, 'military_history': 0, 'geo_province': 1, 'geo_sighting': 0, 'econ_metric': 3, 'econ_history': 3, 'econ_conflict': 0, 'econ_disruption': 0}

## Screenshot and recording retention

- Captures: 0 files, 0.0 MB; automatic limit 120 newest captures
- Recording cleanup: preview only, candidates 0, protected sessions 0, would free 0.0 MB
- Interface preview images in docs/: 27

## GPU and background services

- GPU: available — NVIDIA GeForce RTX 3060 Ti, 2559, 8192, 58
- Threads: 1; lwc threads: none
- Duplicate named services: none
- Live engine at rest: {'present': False, 'running': False, 'worker_alive': False, 'session': None, 'campaign_id': None}
- Workspace hotkey thread alive: False
- System process snapshot (whole PC, local tools only): 36 rows — Whole-PC process list for common local tools; includes user-started programs, not only this app.
- Live reconnaissance is one background thread that runs only after Start live; there is no continuous polling daemon when it is off.

## Error handling and lightweight monitoring

- Log: `<temp>\lwc_rel_audit_data\cabinet.log`; exists: False; errors: 0; tracebacks: 0; warnings: 0
- Lightweight monitoring: live capture interval 1.0 s, vision during recording = False, monitor interval 60 s.
- Recording runs cheap window capture and change detection only; OCR/vision runs after stop or on changed screens in live mode. Lightweight monitoring is preserved.

## Result

Lifespan check passed: **True**. Raw numbers: `docs/reliability_audit.json`.

Limits: this is a short headless run on one Windows PC. It does not measure multi-hour sessions, live OCR load, GPU memory in use by the browser game, or thermal throttling. Live monitoring was not started during this audit.
