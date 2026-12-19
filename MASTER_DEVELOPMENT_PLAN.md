# Local War Cabinet - Master Development Plan (Preservation Index)

Prepared 2026-12-19 from the 2026-12-17 development checkpoint.

This file was not present in the original source folder. It is created for this
transfer to index the existing plans and record their status. It does not add
new work or authorize changes to the installed application, services, training
worker, campaign databases or synchronization settings.

## 1. Current checkpoint

- Project: Local War Cabinet, local advisory-only strategic advisor for Call of
  War 2.0 and partially Supremacy 1914.
- Main campaign database schema: v9 (`lwc/db.py`).
- Ruleset: `cow-2.0-2026.12` (173 source unit rows -> 169 unique keys, 16
  buildings, 12 sources, verified 2026-12-17).
- Training Academy schema: v1; separate databases under `<data>/academy/`.
- Worker protocol: `0.1.0`; knowledge format version 1.
- Documented tests (2026-12-17): Windows 1658/1658 across 23 files; Linux
  1628/1661 with 33 platform-specific failures.
- Last development changes: learned policy from experience (`lwc/policy.py`),
  continuous independent learning, distributed Training Worker, signed sync,
  retention and Linux worker deployment (per docs, 2026-12-17).
- Git history: none existed in the source folder before this transfer.

## 2. Existing plan documents (preserved)

| Document | Scope | Current status |
| --- | --- | --- |
| `README.md` | Full system overview, usage, architecture, measurements, limitations, compliance | Current at 2026-12-17; sanitized for transfer |
| `docs/STRATEGY_v2.md` | Master strategy, principles, feature inventory, roadmap, risks | Historical/master strategy; later systems are documented in README and Training roadmap |
| `docs/LIVE_RECON_v1.md` | Live reconnaissance feasibility, verification model, phased roadmap | Phase 0 and Phase 1 implemented; Phase 2+ not started as a separate phase in that plan |
| `docs/PHASE0_REPORT.md` | Real-screenshot classifier/parser/overflow fixes | Implemented and verified on 11 real frames |
| `docs/PHASE1_REPORT.md` | LiveRecon loop, provisional/conflict workflow, UI strip | Implemented and verified (485 checks at that time) |
| `docs/M1_VALIDATION_PLAN.md` | Real-game screenshot validation plan | Plan exists; 11 draft cases imported, none confirmed; 6/6 required guided steps still outstanding |
| `docs/TRAINING_ACADEMY_ROADMAP.md` | Training Academy, supervisor, evidence, continuous learning, distributed worker | Phases 1-4 and worker/sync/retention/Linux package implemented; Phase 5 (test-environment adapter) not implemented |
| `docs/DEVELOPMENT_NOTES.md` | Learned policy root cause, implementation and benchmark | Implemented 2026-12-17; benchmark 84.45 learned vs 76.33 balanced, 10/13 scenarios |
| `docs/real_evidence_report.md` | Real vs synthetic evidence audit | Current: 13 real images, 5 validated, 1 partial, 6 not validated |
| `docs/validation_session.md` | Guided manual validation steps | Current; required real captures still missing |
| `docs/reliability_report.md` | Performance, stability, backup/recovery audit | Historical audit from 2026-12-17 |
| `INTEGRATION_GUIDE.md` | New transfer guide for backend integration | Created 2026-12-19 |
| `FEATURE_INVENTORY.md` | New per-capability status inventory | Created 2026-12-19 |
| `DEVELOPMENT_CHECKPOINT.json` | Machine-readable checkpoint | Created 2026-12-19 because the file was absent from source |

## 3. Implemented roadmap areas

1. Capture/OCR/local vision/combat/strategy foundation.
2. Campaign intelligence, review, LiveRecon provisional/conflict workflow.
3. Command Center, military intelligence, geographic memory, economic
   intelligence, unified Strategic Briefing and read-only integrity audit.
4. Training Academy, independent supervisor, evidence library, continuous
   learning cycle, learned policy from experience.
5. Standalone Windows/Linux worker, signed local-folder sync, retention,
   portable Linux package, documented Linux deployment.

## 4. Open items and future work (not implemented here)

- Real-screenshot validation for individual Army Information panels,
  diplomacy/coalition, construction/research/military production queues,
  resource overview, espionage and battle reports.
- Longer multi-hour endurance and matched learning-gain evaluation.
- Authorized Bytro test-environment adapter behind the existing
  `integration_hook` boundary (requires separate authorization; game remains
  passive/advisory).
- Optional idle-GPU inference (currently disabled; CPU-only).
- Supremacy 1914 complete damage data; numeric building/research costs; exact
  terrain and fortification values.
- New integration work in the separate newer Windows WebView2 app and iPhone
  PWA. Recommended approach is in `INTEGRATION_GUIDE.md`. The original backend
  has no HTTP API/service yet.
- Real Explorer drag-and-drop verification; Settings control for
  `vision_image_width`.

## 5. Transfer constraints (kept)

- Source preservation only: no new features, no merge of the two applications.
- Do not modify the installed War Cabinet application, running services, the
  existing training worker, campaign databases or synchronization settings.
- Keep the original Python project in its own private repository
  (`local-war-cabinet-core`); do not overwrite or modify `war-cabinet-app`.
- Keep advisory-only and local-only behavior: no game automation, no memory
  access, no cloud inference.
