"""Measure local War Cabinet performance, stability, retention and recovery.

Uses a temporary cabinet data folder and a withdrawn (headless) GUI window.
No game window, browser, network or cloud service is touched. Writes
docs/reliability_audit.json and docs/reliability_report.md.

Usage: python scripts/reliability_audit.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = Path(tempfile.mkdtemp(prefix="lwc_rel_audit_data_"))
EVIDENCE = Path(tempfile.mkdtemp(prefix="lwc_rel_audit_ev_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVIDENCE)

from lwc import command, db, economy, intel, paths, reliability  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402

DOCS = ROOT / "docs"
DOCS.mkdir(exist_ok=True)
CYCLES = 20
LOAD_ROWS = 500


def _pump(app, seconds: float = 0.2):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        try:
            app.update()
        except Exception:                     # noqa: BLE001
            break
        time.sleep(0.02)


def _db_size_mb() -> float:
    target = paths.db_path()
    return round(target.stat().st_size / 1_048_576, 3) if target.exists() else 0.0


def _seed(app) -> None:
    cid = app.campaign_id
    command.save_profile(cid, {
        "desired_finish": "2nd place",
        "short_term_objectives": "Secure Topeka and West Texas",
        "economic_priorities": "Build a food stockpile and money",
    })
    command.add_agreement(cid, "non_aggression", "West Texas", terms="No attacks on either side",
                          agreed_position="They finish first, we finish second")
    command.save_instructions(cid, "Avoid attacking West Texas unless the agreement is violated.")
    intel.add(cid, [
        {"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
         "value": "peace", "confidence": 0.9},
        {"kind": "province", "subject": "Topeka", "attribute": "morale",
         "value": "80%", "numeric": 80, "confidence": 0.9},
    ])
    economy.observe(cid, [
        {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
         "value": "1000", "numeric": 1000, "confidence": 0.9},
        {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
         "value": "+50", "numeric": 50, "confidence": 0.9},
        {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
         "value": "-120", "numeric": 120, "confidence": 0.9},
    ])


def main() -> int:
    startup_start = time.perf_counter()
    app = CabinetApp()
    app.withdraw()
    startup_seconds = round(time.perf_counter() - startup_start, 2)
    _pump(app, 0.5)
    _seed(app)
    app.open_briefing(0)
    _pump(app, 0.2)

    startup_stats = reliability.process_stats()
    initial_services = reliability.services_audit(app=app)

    # Open every notebook tab once and time it.
    tab_count = app.notebook.index("end")
    open_start = time.perf_counter()
    for index in range(tab_count):
        try:
            app.notebook.select(index)
            app.update()
        except Exception:                     # noqa: BLE001
            pass
    open_tabs_seconds = round(time.perf_counter() - open_start, 2)

    # Exercise briefing levels and every unified sub-tab once.
    bc = app.briefing_center
    app.open_briefing(0)
    _pump(app, 0.05)
    level_start = time.perf_counter()
    for level in ("short", "medium", "detailed"):
        bc.set_level(level)
        app.update()
    levels_seconds = round(time.perf_counter() - level_start, 2)
    bc.set_level("medium")

    # Repeated refresh cycle for short-session stability.
    before_cycle = reliability.process_stats()
    cycle_start = time.perf_counter()
    for cycle in range(CYCLES):
        app.open_briefing(cycle % 8)
        app.update()
    cycle_seconds = round(time.perf_counter() - cycle_start, 2)
    after_cycle = reliability.process_stats()
    _pump(app, 0.3)

    workspace_before = reliability.process_stats()
    app._set_workspace_mode(True)
    app.update()
    app._set_workspace_mode(False)
    app.update()
    workspace_after = reliability.process_stats()

    # Database growth probe: add distinct synthetic rows to the temporary DB only.
    size_before = _db_size_mb()
    now = "2026-12-17T00:00:00+00:00"
    with db.connect() as conn:
        for index in range(LOAD_ROWS):
            conn.execute(
                "INSERT INTO intel_record (campaign_id, category, kind, subject, attribute, "
                "value, confidence, evidence_class, confirmed, stale, observed_at, source, screen) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (app.campaign_id, "province", "province", f"Load province {index}",
                 "morale", "50", 0.9, "ocr", 0, 0, now, "reliability probe",
                 "province_admin"))
    size_after = _db_size_mb()
    growth = {
        "rows_added": LOAD_ROWS,
        "size_before_mb": size_before,
        "size_after_mb": size_after,
        "growth_mb": round(size_after - size_before, 3),
        "kb_per_row": round((size_after - size_before) * 1024.0 / LOAD_ROWS, 2),
        "note": "Synthetic rows added only to the temporary audit database; no real campaign data touched.",
    }

    recovery = reliability.verify_backup_recovery()
    report = reliability.audit(app=app, include_gpu=True, include_system=True)
    report["lifespan"] = {
        "startup_seconds": startup_seconds,
        "startup_process": startup_stats,
        "open_all_tabs_seconds": open_tabs_seconds,
        "tab_count": tab_count,
        "briefing_levels_seconds": levels_seconds,
        "stability_cycles": CYCLES,
        "cycle_seconds": cycle_seconds,
        "cycle_average_ms": round(1000.0 * cycle_seconds / CYCLES, 1),
        "cycle_cpu_delta_seconds": round(
            (after_cycle.get("cpu_seconds") or 0) - (before_cycle.get("cpu_seconds") or 0), 3),
        "cycle_ram_delta_mb": round(
            (after_cycle.get("working_set_mb") or 0) - (before_cycle.get("working_set_mb") or 0), 1),
        "ram_before_cycle_mb": before_cycle.get("working_set_mb"),
        "ram_after_cycle_mb": after_cycle.get("working_set_mb"),
        "ram_peak_mb": after_cycle.get("peak_working_set_mb"),
        "workspace_toggle_ram_delta_mb": round(
            (workspace_after.get("working_set_mb") or 0)
            - (workspace_before.get("working_set_mb") or 0), 1),
        "threads_at_startup": startup_stats.get("threads"),
        "threads_after_cycles": after_cycle.get("threads"),
        "initial_services": initial_services,
        "db_growth_probe": growth,
        "backup_recovery": {key: recovery.get(key) for key in (
            "ok", "restored_copy_integrity_ok", "source_integrity_ok", "counts_match",
            "seconds", "message")},
    }

    # Shutdown and leftover worker check.
    shutdown_start = time.perf_counter()
    try:
        app._on_close()
    except Exception:                         # noqa: BLE001
        pass
    shutdown_seconds = round(time.perf_counter() - shutdown_start, 2)
    time.sleep(0.8)
    leftover = []
    for thread in threading.enumerate():
        if thread.is_alive() and thread.name.startswith("lwc-"):
            leftover.append({"name": thread.name, "daemon": bool(thread.daemon)})
    report["lifespan"]["shutdown_seconds"] = shutdown_seconds
    report["lifespan"]["leftover_lwc_threads"] = leftover
    report["lifespan"]["success"] = bool(
        startup_seconds < 15 and open_tabs_seconds < 15
        and not initial_services.get("lwc_threads")
        and not leftover
        and recovery.get("ok")
        and report["database"].get("integrity_ok"))

    json_path = DOCS / "reliability_audit.json"
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    life = report["lifespan"]
    lines = [
        "# Performance, stability and reliability audit",
        "",
        f"Generated: {report['audited_at']}  ",
        "Method: withdrawn (headless) local Tk window, temporary cabinet data folder. "
        "No game window, browser, network or cloud service was opened.",
        "",
        "## Lifespan measurements",
        "",
        f"- Startup to usable withdrawn window: **{life['startup_seconds']} s**",
        f"- App RAM at startup: **{life['startup_process'].get('working_set_mb')} MB** "
        f"(peak {life['startup_process'].get('peak_working_set_mb')} MB)",
        f"- Open all {life['tab_count']} notebook tabs once: **{life['open_all_tabs_seconds']} s**",
        f"- Switch short / medium / detailed briefing: **{life['briefing_levels_seconds']} s**",
        f"- {life['stability_cycles']} briefing refresh cycles: **{life['cycle_seconds']} s** "
        f"({life['cycle_average_ms']} ms per cycle), CPU spent "
        f"{life['cycle_cpu_delta_seconds']} s, RAM change "
        f"{life['cycle_ram_delta_mb']} MB "
        f"({life['ram_before_cycle_mb']} -> {life['ram_after_cycle_mb']} MB; "
        f"peak {life['ram_peak_mb']} MB)",
        f"- Workspace mode on/off RAM change: {life['workspace_toggle_ram_delta_mb']} MB",
        f"- Threads: {life['threads_at_startup']} at startup, {life['threads_after_cycles']} "
        "after cycles",
        f"- Shutdown: **{life['shutdown_seconds']} s**; leftover lwc threads: "
        f"{leftover or 'none'}",
        "",
        "## Database and growth",
        "",
        f"- File: `{report['database'].get('path')}`",
        f"- Size: {report['database'].get('size_mb')} MB; schema "
        f"{report['database'].get('schema_version')}; integrity OK: "
        f"{report['database'].get('integrity_ok')}; free pages "
        f"{report['database'].get('free_ratio_percent')}%",
        f"- Growth probe: {growth['rows_added']} rows grew the file by "
        f"{growth['growth_mb']} MB ({growth['kb_per_row']} KB per intel row). "
        f"{growth['note']}",
        f"- Backups kept: {report['database'].get('backups', {}).get('count', 0)} "
        f"(limit {report['database'].get('backups', {}).get('keep_limit')})",
        "",
        "## Backup and recovery",
        "",
        f"- Copy restored from backup and checked: OK = {recovery.get('ok')}, "
        f"source integrity = {recovery.get('source_integrity_ok')}, "
        f"restored integrity = {recovery.get('restored_copy_integrity_ok')}, "
        f"row counts match = {recovery.get('counts_match')}, "
        f"seconds = {recovery.get('seconds')}",
        f"- Message: {recovery.get('message')}",
        "",
        "## Screenshot and recording retention",
        "",
        f"- Captures: {report['retention']['captures'].get('files')} files, "
        f"{report['retention']['captures'].get('size_mb')} MB; automatic limit "
        f"{report['retention']['captures'].get('limit')} newest captures",
        f"- Recording cleanup: preview only, candidates "
        f"{report['retention']['recordings'].get('candidates')}, protected sessions "
        f"{report['retention']['recordings'].get('protected_sessions')}, would free "
        f"{report['retention']['recordings'].get('would_free_megabytes')} MB",
        f"- Interface preview images in docs/: {report['retention'].get('docs_interface_screenshots')}",
        "",
        "## GPU and background services",
        "",
        "- GPU: " + (
            f"available — {report.get('gpu', {}).get('raw')}"
            if report.get("gpu", {}).get("available")
            else f"not available — {report.get('gpu', {}).get('note', '')}"),
        f"- Threads: {report['services'].get('thread_count')}; lwc threads: "
        f"{report['services'].get('lwc_threads') or 'none'}",
        f"- Duplicate named services: "
        f"{report['services'].get('duplicate_named_services') or 'none'}",
        f"- Live engine at rest: "
        f"{(report['services'].get('app_services') or {}).get('live_engine')}",
        f"- Workspace hotkey thread alive: "
        f"{(report['services'].get('app_services') or {}).get('workspace', {}).get('hotkey_thread_alive')}",
        f"- System process snapshot (whole PC, local tools only): "
        f"{len(report['services'].get('system_processes') or [])} rows — "
        f"{report['services'].get('system_process_note')}",
        f"- {report['services'].get('monitor_note')}",
        "",
        "## Error handling and lightweight monitoring",
        "",
        f"- Log: `{report['errors'].get('log_path')}`; exists: "
        f"{report['errors'].get('exists')}; errors: {report['errors'].get('error_lines', 0)}; "
        f"tracebacks: {report['errors'].get('traceback_lines', 0)}; warnings: "
        f"{report['errors'].get('warning_lines', 0)}",
        f"- Lightweight monitoring: live capture interval "
        f"{report['lightweight_monitoring'].get('live_interval_s')} s, vision during "
        f"recording = {report['lightweight_monitoring'].get('vision_during_recording')}, "
        f"monitor interval {report['lightweight_monitoring'].get('monitor_interval_s')} s.",
        f"- {report['lightweight_monitoring'].get('note')}",
        "",
        "## Result",
        "",
        f"Lifespan check passed: **{life['success']}**. Raw numbers: "
        f"`docs/reliability_audit.json`.",
        "",
        "Limits: this is a short headless run on one Windows PC. It does not measure "
        "multi-hour sessions, live OCR load, GPU memory in use by the browser game, or "
        "thermal throttling. Live monitoring was not started during this audit.",
        "",
    ]
    report_path = DOCS / "reliability_report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"saved {json_path}")
    print(f"saved {report_path}")
    print(f"startup={startup_seconds}s tabs={open_tabs_seconds}s cycles={cycle_seconds}s "
          f"ram={after_cycle.get('working_set_mb')}MB shutdown={shutdown_seconds}s "
          f"leftover={leftover} recovery_ok={recovery.get('ok')} success={life['success']}")
    shutil.rmtree(DATA, ignore_errors=True)
    shutil.rmtree(EVIDENCE, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
