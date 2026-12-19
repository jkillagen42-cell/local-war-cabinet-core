"""Performance, retention, stability and recovery audit helpers.

All checks are lightweight and read-only unless a caller explicitly runs the
separate backup recovery test. No monitoring loop is left running.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import capture, db, paths, retention
from .config import Settings

CAPTURE_LIMIT = 120


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _iso_from_ts(stamp: float | None) -> str | None:
    if stamp is None:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- process/GPU

def process_stats() -> dict:
    """CPU seconds, working set and thread/handle counts for this process."""
    stats = {"platform": platform.platform(), "python": sys.version.split()[0],
             "pid": os.getpid(), "working_set_mb": None, "peak_working_set_mb": None,
             "cpu_seconds": None, "threads": len(threading.enumerate()),
             "measurement": "unavailable"}
    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel32.GetCurrentProcess.restype = wt.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE,
                                                   ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                                                   wt.DWORD]
            psapi.GetProcessMemoryInfo.restype = wt.BOOL
            kernel32.GetProcessTimes.argtypes = [wt.HANDLE, ctypes.POINTER(wt.FILETIME),
                                                 ctypes.POINTER(wt.FILETIME),
                                                 ctypes.POINTER(wt.FILETIME),
                                                 ctypes.POINTER(wt.FILETIME)]

            def filetime_seconds(value) -> float:
                return ((int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)) / 1e7

            handle = kernel32.GetCurrentProcess()
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                stats["working_set_mb"] = round(counters.WorkingSetSize / 1_048_576, 1)
                stats["peak_working_set_mb"] = round(
                    counters.PeakWorkingSetSize / 1_048_576, 1)
            creation, exit_time, kernel, user = (wt.FILETIME(), wt.FILETIME(),
                                                 wt.FILETIME(), wt.FILETIME())
            if kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time),
                                        ctypes.byref(kernel), ctypes.byref(user)):
                stats["cpu_seconds"] = round(
                    filetime_seconds(kernel) + filetime_seconds(user), 3)
            stats["measurement"] = "Windows process API"
        except Exception as exc:              # noqa: BLE001 - keep audit usable
            stats["error"] = str(exc)
    else:
        # Linux: current RSS from /proc/self/statm, peak RSS and CPU from resource/procfs.
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            statm = Path("/proc/self/statm").read_text(encoding="utf-8").split()
            current_rss = int(statm[1]) * page_size if len(statm) > 1 else None
            if current_rss is not None:
                stats["working_set_mb"] = round(current_rss / 1_048_576, 1)
        except (OSError, ValueError, AttributeError):
            pass
        try:
            import resource
            usage = resource.getrusage(resource.RUSAGE_SELF)
            peak_mb = round(usage.ru_maxrss / 1024.0, 1)
            stats["peak_working_set_mb"] = peak_mb
            if stats.get("working_set_mb") is None:
                stats["working_set_mb"] = peak_mb
            stats["cpu_seconds"] = round(usage.ru_utime + usage.ru_stime, 3)
            stats["measurement"] = "Linux procfs/resource (current RSS + peak)"
        except Exception:                     # noqa: BLE001
            pass
        if stats.get("cpu_seconds") is None:
            try:
                fields = Path("/proc/self/stat").read_text(encoding="utf-8").split()
                ticks = os.sysconf("SC_CLK_TCK")
                stats["cpu_seconds"] = round((int(fields[13]) + int(fields[14])) / float(ticks), 3)
                stats["measurement"] = "Linux procfs"
            except (OSError, ValueError, IndexError, AttributeError):
                pass
        if stats.get("working_set_mb") is None:
            try:
                for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                    if line.startswith("VmRSS:"):
                        stats["working_set_mb"] = round(int(line.split()[1]) / 1024.0, 1)
                        break
            except (OSError, ValueError, IndexError):
                pass
    return stats


def gpu_usage() -> dict:
    """Optional one-shot GPU memory/utilization reading; never starts a loop."""
    result = {"available": False, "source": "nvidia-smi", "note": ""}
    try:
        run = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6)
        if run.returncode == 0 and run.stdout.strip():
            line = run.stdout.strip().splitlines()[0]
            parts = [part.strip() for part in line.split(",")]
            result.update({"available": True, "raw": line})
            if len(parts) >= 4:
                try:
                    result.update({
                        "gpu": parts[0], "memory_used_mb": int(float(parts[1])),
                        "memory_total_mb": int(float(parts[2])),
                        "utilization_percent": int(float(parts[3])),
                    })
                except ValueError:
                    pass
            result["note"] = ("Whole-GPU reading from nvidia-smi; shared with the game, "
                              "browser and vision model. The app itself uses CPU and does "
                              "not load a GPU model by default.")
        else:
            result["note"] = "GPU reading unavailable (nvidia-smi returned no data)."
    except Exception:                         # noqa: BLE001 - GPU is optional
        result["note"] = ("GPU reading unavailable (nvidia-smi not found or failed). "
                          "Lightweight monitoring does not require a GPU.")
    return result


# ----------------------------------------------------------------- database

def database_audit(path: Path | str | None = None) -> dict:
    target = Path(path) if path else paths.db_path()
    out = {
        "path": str(target), "exists": target.exists(), "size_mb": 0.0,
        "schema_version": None, "integrity_ok": None, "integrity_message": "",
        "page_count": None, "page_size": None, "free_pages": None,
        "free_ratio_percent": None, "tables": {}, "backups": {},
        "growth_note": "Size and row counts are a point-in-time snapshot.",
    }
    if not target.exists():
        out["integrity_message"] = "Database file does not exist yet."
        out["backups"] = backup_audit(target)
        return out
    try:
        out["size_mb"] = round(target.stat().st_size / 1_048_576, 3)
    except OSError:
        pass
    try:
        with db.connect(target) as conn:
            page_count = conn.execute("PRAGMA page_count").fetchone()[0]
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            free_pages = conn.execute("PRAGMA freelist_count").fetchone()[0]
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            schema_row = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            out.update({
                "integrity_ok": integrity == "ok",
                "integrity_message": integrity,
                "schema_version": schema_row["value"] if schema_row else None,
                "page_count": int(page_count), "page_size": int(page_size),
                "free_pages": int(free_pages),
                "free_ratio_percent": round(100.0 * free_pages / page_count, 2)
                if page_count else 0.0,
            })
            tables = (
                "campaign", "intel_record", "intel_conflict", "live_screen_log",
                "military_army", "military_history", "geo_province", "geo_sighting",
                "geo_relation", "geo_observation", "econ_metric", "econ_history",
                "econ_conflict", "econ_disruption", "command_history", "command_agreement",
                "command_alert", "command_profile", "diplomatic_identity",
                "diplomatic_alias", "diplomatic_member", "intel", "observation",
                "recommendation", "event", "unit", "ruleset", "rule",
            )
            for table in tables:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,)).fetchone()
                if exists:
                    out["tables"][table] = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except Exception as exc:                  # noqa: BLE001
        out["error"] = str(exc)
    out["backups"] = backup_audit(target)
    return out


def backup_audit(path: Path | str | None = None) -> dict:
    target = Path(path) if path else paths.db_path()
    folder = target.parent / "backups"
    files = []
    if folder.exists():
        for item in sorted(folder.glob("*.db")) + sorted(folder.glob("*.sqlite*")):
            try:
                stat = item.stat()
                files.append({"name": item.name, "size_mb": round(stat.st_size / 1_048_576, 3),
                              "modified": _iso_from_ts(stat.st_mtime)})
            except OSError:
                continue
        # Some databases use another suffix; include any regular backup file once.
        known = {row["name"] for row in files}
        for item in sorted(folder.iterdir()):
            if item.is_file() and item.name not in known and not item.name.startswith("."):
                try:
                    stat = item.stat()
                    files.append({"name": item.name,
                                  "size_mb": round(stat.st_size / 1_048_576, 3),
                                  "modified": _iso_from_ts(stat.st_mtime)})
                except OSError:
                    continue
    files.sort(key=lambda row: row.get("modified") or "", reverse=True)
    settings = Settings.load()
    return {
        "folder": str(folder), "exists": folder.exists(), "count": len(files),
        "keep_limit": settings.backup_keep, "latest": files[0] if files else None,
        "files": files[:8], "automatic": "startup and campaign switches call db.backup_database()",
    }


def verify_backup_recovery(path: Path | str | None = None) -> dict:
    """Create one backup and verify a restored copy in a temp folder."""
    target = Path(path) if path else paths.db_path()
    if not target.exists():
        return {"ok": False, "reason": "database file does not exist"}
    started = time.perf_counter()
    backup = db.backup_database(keep=12, path=target)
    if backup is None or not Path(backup).exists():
        return {"ok": False, "reason": "backup_database returned no file"}
    temp_dir = Path(tempfile.mkdtemp(prefix="lwc_restore_check_"))
    restored = temp_dir / "restored.db"
    try:
        shutil.copy2(backup, restored)
        ok, message = db.integrity_check(restored)
        source_ok, _source_message = db.integrity_check(target)
        with db.connect(target) as source, db.connect(restored) as copy:
            counts_match = True
            for table in ("campaign", "intel_record", "military_army", "geo_province",
                          "econ_metric", "command_agreement"):
                try:
                    left = source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    right = copy.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    if left != right:
                        counts_match = False
                except Exception:             # noqa: BLE001
                    continue
        return {
            "ok": bool(ok and source_ok and counts_match),
            "backup": str(backup), "restored_copy_integrity_ok": bool(ok),
            "source_integrity_ok": bool(source_ok), "counts_match": counts_match,
            "message": message, "seconds": round(time.perf_counter() - started, 3),
            "temp_folder": str(temp_dir),
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------- retention

def _folder_stats(folder: Path) -> dict:
    files = []
    if folder.exists():
        try:
            files = [path for path in folder.rglob("*") if path.is_file()]
        except OSError:
            files = []
    total = 0
    newest = None
    oldest = None
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        total += stat.st_size
        newest = stat.st_mtime if newest is None else max(newest, stat.st_mtime)
        oldest = stat.st_mtime if oldest is None else min(oldest, stat.st_mtime)
    return {"folder": str(folder), "exists": folder.exists(), "files": len(files),
            "size_mb": round(total / 1_048_576, 3), "oldest": _iso_from_ts(oldest),
            "newest": _iso_from_ts(newest)}


def retention_audit(captures_dir: Path | str | None = None,
                    recordings_dir: Path | str | None = None,
                    settings: Settings | None = None) -> dict:
    cfg = settings or Settings.load()
    captures_target = Path(captures_dir) if captures_dir else paths.captures_dir()
    caps = _folder_stats(captures_target)
    pngs = []
    if captures_target.exists():
        try:
            pngs = sorted(captures_target.glob("*.png"))
        except OSError:
            pngs = []
    caps["limit"] = CAPTURE_LIMIT
    caps["above_limit_count"] = max(0, len(pngs) - CAPTURE_LIMIT)
    caps["policy"] = "New screenshots prune the oldest capture beyond the newest 120."
    recordings_target = Path(recordings_dir) if recordings_dir else retention.recordings_root()
    try:
        plan = retention.plan_cleanup(recordings_target, keep_days=cfg.recording_keep_days,
                                      keep_mb=cfg.recording_keep_mb)
        rec = {
            "folder": plan["recordings_dir"],
            "exists": Path(plan["recordings_dir"]).exists(),
            "total_megabytes": plan["total_megabytes"],
            "would_free_megabytes": plan["would_free_megabytes"],
            "candidates": len(plan.get("candidates") or []),
            "protected_sessions": len(plan.get("protected") or {}),
            "limits": plan.get("limits"),
            "policy": "Preview only: cleanup never deletes protected sessions; apply is manual.",
            "preview": plan,
        }
    except Exception as exc:                  # noqa: BLE001
        rec = {"folder": str(recordings_target), "error": str(exc)}
    evidence_root = paths.CODE_DIR / "evidence" / "m1"
    cases_root = evidence_root / "cases"
    cases = 0
    if cases_root.exists():
        for folder in cases_root.iterdir():
            if folder.is_dir():
                if (folder / "expected.json").exists():
                    cases += 1
                else:
                    cases += sum(1 for child in folder.iterdir()
                                 if (child / "expected.json").exists())
    docs_root = paths.CODE_DIR / "docs"
    docs_png = len(list(docs_root.glob("*.png"))) if docs_root.exists() else 0
    return {
        "captures": caps,
        "recordings": rec,
        "evidence_cases": cases,
        "docs_interface_screenshots": docs_png,
        "note": ("Screenshot retention was audited without deleting anything. "
                 "Captures are bounded; recordings use a manual cleanup preview; "
                 "docs UI previews are project files."),
    }


# ------------------------------------------------------------ services/errors

def services_audit(app=None, include_system: bool = False) -> dict:
    threads = []
    for thread in threading.enumerate():
        threads.append({"name": thread.name, "daemon": bool(thread.daemon),
                        "alive": bool(thread.is_alive())})
    name_counts: dict[str, int] = {}
    for thread in threads:
        name_counts[thread["name"]] = name_counts.get(thread["name"], 0) + 1
    duplicates = {name: count for name, count in name_counts.items()
                  if count > 1 and name in ("lwc-live-worker", "lwc-workspace-hotkey")}
    services = {}
    if app is not None:
        engine = getattr(app, "recon_engine", None)
        worker_alive = bool(engine and getattr(engine, "worker", None)
                            and engine.worker.is_alive())
        if engine is not None and getattr(engine, "_worker", None) is not None:
            worker_alive = bool(engine._worker.is_alive())
        workspace = getattr(app, "workspace", None)
        hotkey = getattr(workspace, "_hotkey", None) if workspace else None
        answer_thread = getattr(app, "answer_thread", None)
        services = {
            "live_engine": {
                "present": engine is not None,
                "running": bool(getattr(engine, "running", False)),
                "worker_alive": worker_alive,
                "session": getattr(engine, "session", None),
                "campaign_id": getattr(engine, "campaign_id", None),
            },
            "live_engine_singleton": engine is not None and getattr(app, "recon_engine", None)
            is engine,
            "workspace": {
                "present": workspace is not None,
                "hotkey_ok": bool(getattr(workspace, "_hotkey_ok", False)),
                "hotkey_thread_alive": bool(hotkey and getattr(hotkey, "_thread", None)
                                            and hotkey._thread.is_alive()),
            },
            "answer_thread_alive": bool(answer_thread and answer_thread.is_alive()),
            "monitor_job_pending": bool(getattr(app, "monitor_job", None)),
            "drain_job_pending": bool(getattr(app, "_drain_job", None)),
            "live_workers": name_counts.get("lwc-live-worker", 0),
            "hotkey_threads": name_counts.get("lwc-workspace-hotkey", 0),
            "duplicate_services": duplicates,
        }
    out = {
        "thread_count": len(threads),
        "threads": threads,
        "duplicate_named_services": duplicates,
        "lwc_threads": [thread for thread in threads if thread["name"].startswith("lwc-")],
        "app_services": services,
        "monitor_note": ("Live reconnaissance is one background thread that runs only after "
                         "Start live; there is no continuous polling daemon when it is off."),
    }
    if include_system:
        try:
            script = (
                "$names = 'tesseract','ollama','chrome','msedge','python','pythonw','ww2'; "
                "$p = Get-Process -ErrorAction SilentlyContinue | Where-Object { $names -contains $_.ProcessName }; "
                "$p | ForEach-Object { '{0},{1},{2}' -f $_.ProcessName,$_.Id,[math]::Round($_.WorkingSet64/1MB,1) }"
            )
            run = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script],
                                 capture_output=True, text=True, timeout=12)
            rows = []
            for line in run.stdout.splitlines():
                parts = line.strip().split(",")
                if len(parts) == 3:
                    rows.append({"process": parts[0], "pid": int(parts[1]),
                                 "working_set_mb": float(parts[2])})
            out["system_processes"] = rows
            out["system_process_note"] = ("Whole-PC process list for common local tools; "
                                          "includes user-started programs, not only this app.")
        except Exception as exc:              # noqa: BLE001
            out["system_processes"] = []
            out["system_process_note"] = f"process list unavailable: {exc}"
    return out


def errors_audit(limit_lines: int = 4000) -> dict:
    log = paths.log_path()
    if not log.exists():
        return {"log_path": str(log), "exists": False, "size_kb": 0.0,
                "error_lines": 0, "traceback_lines": 0, "warning_lines": 0,
                "samples": [], "note": "No cabinet.log yet in this data folder."}
    try:
        size = log.stat().st_size
        with log.open("r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()[-limit_lines:]
    except OSError as exc:
        return {"log_path": str(log), "exists": True, "error": str(exc)}
    errors = [line.strip() for line in lines if " ERROR " in line or line.startswith("ERROR")]
    warnings = [line.strip() for line in lines if " WARNING " in line or line.startswith("WARNING")]
    tracebacks = [line.strip() for line in lines if "Traceback (most recent call last)" in line]
    return {
        "log_path": str(log), "exists": True, "size_kb": round(size / 1024.0, 1),
        "error_lines": len(errors), "traceback_lines": len(tracebacks),
        "warning_lines": len(warnings), "samples": (errors + tracebacks)[-8:],
        "note": "Counts cover the tail of the local log only; no log content is uploaded.",
    }


def audit(app=None, path=None, settings: Settings | None = None,
          include_gpu: bool = False, include_system: bool = False) -> dict:
    """Run all lightweight checks and return one structured report."""
    data = {
        "audited_at": _now(),
        "process": process_stats(),
        "database": database_audit(path),
        "retention": retention_audit(settings=settings),
        "services": services_audit(app=app, include_system=include_system),
        "errors": errors_audit(),
        "lightweight_monitoring": {
            "live_interval_s": (settings or Settings.load()).live_capture_interval_s,
            "vision_during_recording": False,
            "monitor_interval_s": (settings or Settings.load()).monitor_interval_s,
            "note": ("Recording runs cheap window capture and change detection only; "
                     "OCR/vision runs after stop or on changed screens in live mode. "
                     "Lightweight monitoring is preserved."),
        },
        "note": ("Read-only audit except an optional explicit backup recovery test. "
                 "No monitoring loop is started by this audit."),
    }
    if include_gpu:
        data["gpu"] = gpu_usage()
    return data


def audit_text(data: dict | None = None) -> str:
    report = data or audit()
    proc = report["process"]
    db_info = report["database"]
    ret = report["retention"]
    services = report["services"]
    errors = report["errors"]
    lines = [
        "PERFORMANCE AND STABILITY AUDIT",
        f"Audited: {report['audited_at']} | {proc.get('platform', '')} | Python {proc.get('python', '')}",
        f"CPU: {proc.get('cpu_seconds')} s | RAM working set: {proc.get('working_set_mb')} MB "
        f"(peak {proc.get('peak_working_set_mb')} MB) | Threads: {proc.get('threads')}",
    ]
    if "gpu" in report:
        gpu = report["gpu"]
        lines.append("GPU: " + ("available — " + str(gpu.get("raw")) if gpu.get("available")
                                else "not available — " + str(gpu.get("note"))))
    lines.extend([
        "",
        "DATABASE",
        f"Path: {db_info['path']} | size: {db_info['size_mb']} MB | schema: {db_info.get('schema_version')} "
        f"| integrity: {db_info.get('integrity_ok')} | free pages: {db_info.get('free_ratio_percent')}%",
        "Row counts: " + (", ".join(f"{k}={v}" for k, v in db_info.get("tables", {}).items()
                                    if v) or "no rows yet"),
        f"Backups: {db_info.get('backups', {}).get('count', 0)} "
        f"(keep {db_info.get('backups', {}).get('keep_limit')}; latest "
        f"{(db_info.get('backups', {}).get('latest') or {}).get('name', 'none')})",
        "",
        "SCREENSHOT AND RECORDING RETENTION",
        f"Captures: {ret['captures'].get('files')} file(s), {ret['captures'].get('size_mb')} MB "
        f"(limit {ret['captures'].get('limit')}, above limit {ret['captures'].get('above_limit_count')})",
        f"Recordings: {ret['recordings'].get('total_megabytes', 0)} MB; cleanup candidates "
        f"{ret['recordings'].get('candidates', 0)}; protected sessions "
        f"{ret['recordings'].get('protected_sessions', 0)}",
        f"Evidence cases: {ret['evidence_cases']} | docs interface previews: "
        f"{ret['docs_interface_screenshots']}",
        "",
        "BACKGROUND SERVICES AND THREADS",
        f"Threads: {services['thread_count']} | lwc threads: {len(services['lwc_threads'])} "
        f"| duplicate services: {services['duplicate_named_services'] or 'none'}",
        f"App services: {json.dumps(services.get('app_services') or {}, default=str)}",
        f"Monitor note: {services['monitor_note']}",
        "",
        "ERROR HANDLING LOG",
        f"Log: {errors.get('log_path')} | exists: {errors.get('exists')} | errors: "
        f"{errors.get('error_lines', 0)} | tracebacks: {errors.get('traceback_lines', 0)} "
        f"| warnings: {errors.get('warning_lines', 0)}",
        errors.get("note", ""),
        "",
        report["lightweight_monitoring"]["note"],
        report["note"],
    ])
    return "\n".join(lines)
