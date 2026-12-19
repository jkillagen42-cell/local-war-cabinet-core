"""Standalone offline Training Worker runtime for Windows and Linux.

Runs the same persistent continuous-learning cycle without the UI, with explicit
authorization, a single-process lock, heartbeat, health monitoring, resource
limits, checkpoints/recovery, clean shutdown and retention hooks. It contains no
network code and never sends input to a game.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import secrets
import shutil
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import autonomous, maintenance, paths, resource_monitor, sync, training, worker_protocol

WORKER_THREAD_NAME = "lwc-worker-daemon"
WORKER_MONITOR_INTERVAL = 0.2
HEARTBEAT_STALE_SECONDS = 120.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_meta (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS worker_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL
);
"""

_READY: set[str] = set()
_LOCK = threading.RLock()
_RUNTIME: dict = {"thread": None, "stop": None, "owner_id": None, "cycle_id": None,
                  "started_at": None, "sync_inbox": None, "sync_outbox": None,
                  "sync_interval": 120.0}
_PROCESS_LOCK_HELD = {"path": None, "pid": None}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (json.JSONDecodeError, TypeError):
        return default


def worker_dir() -> Path:
    folder = paths.academy_dir() / "worker"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def lock_path() -> Path:
    return worker_dir() / "worker.lock.json"


def heartbeat_path() -> Path:
    return worker_dir() / "heartbeat.json"


def _init() -> None:
    training.init_academy()
    key = str(paths.academy_db_path())
    if key in _READY:
        return
    with training.academy_conn() as conn:
        conn.executescript(SCHEMA)
    _READY.add(key)


def _meta_get(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM worker_meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    return _loads(row["value"], row["value"])


def _meta_set(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO worker_meta (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, json.dumps(value, default=str), _now()))


def _event(event: str, detail: dict | None = None) -> None:
    try:
        _init()
        with training.academy_conn() as conn:
            conn.execute("INSERT INTO worker_event (event, detail_json, created_at) VALUES (?,?,?)",
                         (event, json.dumps(detail or {}, default=str), _now()))
            old = conn.execute("SELECT id FROM worker_event ORDER BY id DESC LIMIT -1 OFFSET 500"
                               ).fetchall()
            for row in old:
                conn.execute("DELETE FROM worker_event WHERE id = ?", (row["id"],))
    except Exception:                         # noqa: BLE001 - event logging must not break work
        pass


def events(limit: int = 40) -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM worker_event ORDER BY id DESC LIMIT ?",
                            (int(limit),)).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["detail"] = _loads(item.pop("detail_json"), {})
        output.append(item)
    return output


# ------------------------------------------------------------- authorization

def authorize_worker(token: str | None = None, note: str = "") -> dict:
    """Explicit local worker authorization. Start is refused without it."""
    _init()
    if token is None:
        token = secrets.token_urlsafe(18)
    token = str(token)
    if len(token) < 8:
        raise ValueError("Worker authorization token must have at least 8 characters.")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    stamp = _now()
    with training.academy_conn() as conn:
        _meta_set(conn, "authorization", {"authorized": True, "token_hash": digest,
                                          "authorized_at": stamp, "note": note,
                                          "platform": sys.platform, "host": platform.node()})
    _event("authorized", {"note": note, "host": platform.node()})
    return {"authorized": True, "authorized_at": stamp, "token_saved": True,
            "token": token, "token_hash_prefix": digest[:12],
            "note": "Store this token safely. It is shown once and is not needed again for this data folder."}


def revoke_worker_authorization() -> dict:
    _init()
    with training.academy_conn() as conn:
        _meta_set(conn, "authorization", {"authorized": False, "revoked_at": _now()})
    _event("authorization_revoked")
    return {"authorized": False}


def verify_worker_token(token: str) -> bool:
    auth = _authorization()
    if not auth.get("authorized"):
        return False
    digest = hashlib.sha256(str(token).encode("utf-8")).hexdigest()
    return digest == auth.get("token_hash")


def _authorization() -> dict:
    _init()
    with training.academy_conn() as conn:
        return _meta_get(conn, "authorization", {}) or {}


def is_worker_authorized() -> bool:
    return bool(_authorization().get("authorized"))


# --------------------------------------------------------------- process lock

def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return int(code.value) == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:                     # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_lock() -> dict | None:
    path = lock_path()
    try:
        return _loads(path.read_text(encoding="utf-8"), None)
    except OSError:
        return None


def _lock_live() -> dict | None:
    data = read_lock()
    if not data:
        return None
    pid = int(data.get("pid") or 0)
    if pid and _pid_alive(pid):
        return data
    return None


def _acquire_lock() -> tuple[bool, dict | None, str]:
    path = lock_path()
    with _LOCK:
        existing = read_lock()
        if existing:
            pid = int(existing.get("pid") or 0)
            if pid and _pid_alive(pid):
                return False, existing, (f"Another training worker process is active "
                                         f"(pid {pid}, host {existing.get('host')}).")
            try:
                path.unlink()
            except OSError:
                pass
        payload = {"pid": os.getpid(), "host": platform.node(), "platform": sys.platform,
                   "started_at": _now(), "heartbeat_at": _now(),
                   "thread": WORKER_THREAD_NAME, "data_dir": str(paths.user_dir())}
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True)
        except FileExistsError:
            return False, read_lock(), "Worker lock was created by another process."
        except OSError as exc:
            return False, None, f"Could not create worker lock: {exc}"
        _PROCESS_LOCK_HELD.update({"path": str(path), "pid": os.getpid()})
        return True, payload, ""


def _refresh_lock(extra: dict | None = None) -> None:
    path = lock_path()
    payload = read_lock() or {"pid": os.getpid(), "host": platform.node(),
                              "platform": sys.platform, "started_at": _now()}
    if int(payload.get("pid") or 0) != os.getpid():
        return
    payload["heartbeat_at"] = _now()
    if extra:
        payload.update(extra)
    try:
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(temp, path)
        heartbeat_path().write_text(json.dumps({
            "pid": os.getpid(), "heartbeat_at": payload["heartbeat_at"],
            "thread": WORKER_THREAD_NAME, "host": platform.node(), "platform": sys.platform,
        }, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


def _release_lock() -> None:
    with _LOCK:
        data = read_lock()
        if data and int(data.get("pid") or 0) == os.getpid():
            try:
                lock_path().unlink()
            except OSError:
                pass
        _PROCESS_LOCK_HELD.update({"path": None, "pid": None})


# ----------------------------------------------------------------- runtime

def _worker_state() -> dict:
    _init()
    with training.academy_conn() as conn:
        state = _meta_get(conn, "state", {}) or {}
    return state


def _set_worker_state(**values) -> dict:
    _init()
    with training.academy_conn() as conn:
        state = _meta_get(conn, "state", {}) or {}
        state.update(values)
        state["updated_at"] = _now()
        _meta_set(conn, "state", state)
    return state


def _thread_alive() -> bool:
    thread = _RUNTIME.get("thread")
    return bool(thread is not None and thread.is_alive())


def _monitor_loop(owner_id: int, stop_event: threading.Event,
                  sync_inbox: str | None = None, sync_outbox: str | None = None,
                  sync_interval: float = 120.0) -> None:
    from . import autonomous as module
    last_retention = time.monotonic()
    last_sync = 0.0
    try:
        while not stop_event.is_set():
            _refresh_lock()
            _set_worker_state(last_heartbeat_at=_now(), status=(
                "running" if module._thread_alive() else "finishing"))
            if not module._thread_alive():
                break
            if (sync_inbox or sync_outbox) and time.monotonic() - last_sync >= max(5.0, sync_interval):
                try:
                    sync_result = sync.sync_cycle(sync_inbox, sync_outbox)
                    _set_worker_state(
                        last_sync_cycle_at=_now(), last_sync_error="",
                        last_sync_cycle_summary={key: sync_result.get(key) for key in
                                                 ("imported", "exported", "unchanged", "quarantined",
                                                  "rejected", "unauthorized", "duplicates", "stale")})
                    _event("sync_cycle", {key: sync_result.get(key) for key in
                                          ("imported", "exported", "unchanged", "quarantined",
                                           "rejected", "unauthorized")})
                except Exception as exc:      # noqa: BLE001 - sync must not stop training
                    _set_worker_state(last_sync_error=f"{type(exc).__name__}: {exc}")
                    _event("sync_cycle_error", {"error": str(exc)})
                last_sync = time.monotonic()
            if time.monotonic() - last_retention > 3600.0:
                try:
                    maintenance.run_retention()
                except Exception:             # noqa: BLE001
                    pass
                last_retention = time.monotonic()
            stop_event.wait(WORKER_MONITOR_INTERVAL)
    except Exception as exc:                  # noqa: BLE001
        _set_worker_state(status="error", last_error=str(exc))
        _event("monitor_error", {"error": str(exc)})
    finally:
        if not stop_event.is_set():
            # Cycle ended by itself (run limit, daily limit, error or stop).
            cycle = module.latest_cycle(owner_id)
            if cycle:
                remaining = int(cycle.get("iterations") or 0)
                _set_worker_state(status="idle" if cycle["status"] == "completed" else cycle["status"],
                                  cycle_id=cycle["id"], last_cycle_status=cycle["status"],
                                  last_iterations=remaining,
                                  last_error=cycle.get("last_error") or "")
                _event("cycle_finished", {"cycle_id": cycle["id"], "status": cycle["status"],
                                          "iterations": remaining})
            try:
                maintenance.run_retention()
            except Exception:                 # noqa: BLE001
                pass
            _set_worker_state(last_heartbeat_at=_now(), finished_at=_now())
            _release_lock()
            with _LOCK:
                if _RUNTIME.get("thread") is threading.current_thread():
                    thread = _RUNTIME.get("thread")
                    _RUNTIME["thread"] = None
                    _RUNTIME["cycle_id"] = None
                    _RUNTIME["owner_id"] = None
                    _RUNTIME["stop"] = None
                    if thread is not None:
                        try:
                            thread.join(timeout=0.2)
                        except RuntimeError:
                            pass
            training.set_setting("worker_runtime_active", False)


def start_worker(config: dict | None = None, owner_id: int | None = None,
                 max_iterations: int | None = None, authorize_token: str | None = None,
                 explicit_authorize: bool = False, sync_inbox: str | None = None,
                 sync_outbox: str | None = None, sync_interval: float = 120.0) -> dict:
    """Start the standalone worker. Requires explicit authorization."""
    _init()
    if authorize_token is not None or explicit_authorize:
        token = authorize_token or secrets.token_urlsafe(18)
        auth = authorize_worker(token)
        if authorize_token:
            auth.pop("token", None)
    if not is_worker_authorized():
        return {"started": False, "authorized": False,
                "reason": "Training Worker is not authorized. Run explicit worker authorization first."}
    with _LOCK:
        if _thread_alive():
            return {"started": False, "authorized": True,
                    "reason": "A Training Worker is already running; duplicate workers are prevented."}
        live = _lock_live()
        if live and int(live.get("pid") or 0) != os.getpid():
            return {"started": False, "authorized": True,
                    "reason": f"Another Training Worker process is active (pid {live.get('pid')})."}
        acquired, lock, reason = _acquire_lock()
        if not acquired:
            return {"started": False, "authorized": True, "reason": reason}
        try:
            resource_monitor.set_low_priority()
            merged = autonomous.get_config(int(owner_id)) if owner_id is not None else {}
            merged.update(config or {})
            if max_iterations is not None:
                merged["max_iterations_per_run"] = int(max_iterations)
            normalized = autonomous.normalize_config(merged)
            campaign = autonomous.ensure_long_term_campaign(owner_id)
            owner_id = int(campaign["id"])
            stale = autonomous.recover_stale_cycles(owner_id)
            latest = autonomous.latest_cycle(owner_id)
            resumed = None
            if latest and latest["status"] in ("paused", "interrupted"):
                resumed = autonomous.resume_cycle(owner_id=owner_id, config=normalized)
                if not resumed.get("resumed"):
                    _release_lock()
                    return {"started": False, "authorized": True, "owner_id": owner_id,
                            "reason": resumed.get("reason") or "Could not resume saved cycle."}
                cycle_id = int(resumed["cycle_id"])
            else:
                started = autonomous.start_cycle(owner_id, normalized)
                if not started.get("started"):
                    _release_lock()
                    return {"started": False, "authorized": True, "owner_id": owner_id,
                            "reason": started.get("reason") or "Could not start cycle."}
                cycle_id = int(started["cycle_id"])
            stop_event = threading.Event()
            thread = threading.Thread(
                target=_monitor_loop,
                args=(owner_id, stop_event, sync_inbox, sync_outbox, float(sync_interval)),
                name=WORKER_THREAD_NAME, daemon=True)
            _RUNTIME.update({"thread": thread, "stop": stop_event, "owner_id": owner_id,
                             "cycle_id": cycle_id, "started_at": _now(),
                             "sync_inbox": sync_inbox, "sync_outbox": sync_outbox,
                             "sync_interval": float(sync_interval)})
            training.set_setting("worker_runtime_active", True)
            _set_worker_state(status="running", owner_id=owner_id, cycle_id=cycle_id,
                              started_at=_now(), last_heartbeat_at=_now(), last_error="",
                              platform=sys.platform, host=platform.node(), pid=os.getpid(),
                              config=normalized, recovered_stale=len(stale),
                              resumed_from_saved=bool(resumed),
                              pid_file=str(lock_path()))
            _refresh_lock({"cycle_id": cycle_id, "owner_id": owner_id})
            _event("started", {"owner_id": owner_id, "cycle_id": cycle_id,
                               "resumed": bool(resumed), "max_iterations": normalized[
                                   "max_iterations_per_run"]})
            thread.start()
            return {"started": True, "authorized": True, "owner_id": owner_id,
                    "cycle_id": cycle_id, "thread_name": WORKER_THREAD_NAME,
                    "resumed": bool(resumed), "recovered_stale": len(stale),
                    "config": normalized, "lock": lock,
                    "message": "Standalone offline Training Worker started."}
        except Exception as exc:              # noqa: BLE001
            _release_lock()
            _set_worker_state(status="error", last_error=f"{type(exc).__name__}: {exc}")
            return {"started": False, "authorized": True, "reason": str(exc)}


def pause_worker(owner_id: int | None = None) -> dict:
    state = _worker_state()
    owner = int(owner_id if owner_id is not None else (autonomous._ACTIVE.get("owner_id")
                                                       or state.get("owner_id") or 0)) or None
    result = autonomous.pause_cycle(owner_id=owner)
    if result.get("paused"):
        _set_worker_state(status="paused")
        _event("paused", {"cycle_id": result.get("cycle_id")})
    return result


def resume_worker(config: dict | None = None, owner_id: int | None = None) -> dict:
    state = _worker_state()
    owner = int(owner_id if owner_id is not None else (state.get("owner_id")
                                                       or autonomous._ACTIVE.get("owner_id") or 0)) or None
    result = autonomous.resume_cycle(owner_id=owner, config=config)
    if result.get("resumed"):
        _set_worker_state(status="running", last_heartbeat_at=_now(), last_error="")
        _refresh_lock()
        _event("resumed", {"cycle_id": result.get("cycle_id")})
    return result


def stop_worker(timeout: float = 6.0) -> dict:
    """Stop the cycle and the worker monitor cleanly, then release the lock."""
    state = _worker_state()
    owner = int(state.get("owner_id") or _RUNTIME.get("owner_id")
                or autonomous._ACTIVE.get("owner_id") or 0) or None
    stop_event = _RUNTIME.get("stop")
    thread = _RUNTIME.get("thread")
    if stop_event is not None:
        stop_event.set()
    cycle_result = autonomous.stop_cycle(owner_id=owner, timeout=timeout)
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=max(0.5, min(3.0, float(timeout))))
    if not _thread_alive():
        _release_lock()
        training.set_setting("worker_runtime_active", False)
        _set_worker_state(status="stopped", stopped_at=_now(), last_heartbeat_at=_now())
        _event("stopped", {"cycle_id": cycle_result.get("cycle_id")})
    return {"stopped": not _thread_alive() and not bool(cycle_result.get("thread_alive")),
            "cycle": cycle_result, "worker_running": _thread_alive(),
            "lock_present": bool(_lock_live()),
            "status": _worker_state().get("status")}


def shutdown_worker(timeout: float = 4.0) -> dict:
    return stop_worker(timeout=timeout)


def recover_worker(owner_id: int | None = None, resume: bool = False,
                   config: dict | None = None) -> dict:
    """Recover interrupted cycles and stale locks without starting duplicate workers."""
    _init()
    if _thread_alive():
        return {"recovered": 0, "resumed": False, "active": True,
                "reason": "Worker is active; nothing to recover."}
    live = _lock_live()
    stale_lock_removed = False
    if live is None and lock_path().exists():
        try:
            lock_path().unlink()
            stale_lock_removed = True
        except OSError:
            pass
    recovered = autonomous.recover_cycles(owner_id=owner_id)
    resumed_result = None
    latest = autonomous.latest_cycle(owner_id)
    can_resume = bool(latest and latest.get("status") in ("paused", "interrupted"))
    if resume and (recovered.get("count") or can_resume):
        resumed_result = start_worker(config=config, owner_id=owner_id)
    _set_worker_state(last_recovery_at=_now(), recovered_count=recovered.get("count", 0),
                      stale_lock_removed=stale_lock_removed,
                      last_error="")
    _event("recovered", {"count": recovered.get("count", 0),
                         "stale_lock_removed": stale_lock_removed,
                         "resumed": bool(resumed_result and resumed_result.get("started"))})
    return {"recovered": recovered.get("count", 0), "cycles": recovered.get("recovered") or [],
            "stale_lock_removed": stale_lock_removed,
            "resumed": bool(resumed_result and resumed_result.get("started")),
            "resume": resumed_result,
            "active": _thread_alive(), "worker_recovered": True}


def run_worker_forever(config: dict | None = None, owner_id: int | None = None,
                       authorize_token: str | None = None, sync_inbox: str | None = None,
                       sync_outbox: str | None = None, sync_interval: float = 120.0) -> dict:
    """Blocking standalone entry point for the Linux launcher. Stops on SIGTERM."""
    started = start_worker(config=config, owner_id=owner_id, authorize_token=authorize_token,
                           sync_inbox=sync_inbox, sync_outbox=sync_outbox,
                           sync_interval=sync_interval)
    if not started.get("started"):
        return started
    stop_flag = threading.Event()
    previous = {}

    def _handle(signum, _frame):
        stop_flag.set()
        stop_worker(timeout=5.0)

    if threading.current_thread() is threading.main_thread():
        import signal
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    previous[sig] = signal.getsignal(sig)
                    signal.signal(sig, _handle)
                except (ValueError, OSError):
                    pass
    try:
        while not stop_flag.is_set() and _thread_alive():
            stop_flag.wait(0.25)
    finally:
        if not stop_flag.is_set():
            stop_worker(timeout=5.0)
        if threading.current_thread() is threading.main_thread():
            import signal
            for sig, handler in previous.items():
                try:
                    signal.signal(sig, handler)
                except (ValueError, OSError):
                    pass
    return {"started": True, "stopped": True, "cycle_id": started.get("cycle_id"),
            "owner_id": started.get("owner_id"), "status": _worker_state().get("status")}


def heartbeat_age_s() -> float | None:
    data = read_lock() or {}
    stamp = data.get("heartbeat_at")
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - when).total_seconds())
    except (ValueError, TypeError):
        return None


def _latest_supervisor_findings() -> list[dict]:
    try:
        _init()
        with training.academy_conn() as conn:
            rows = conn.execute(
                "SELECT id, kind, severity, title, detail, status, campaign_id, created_at "
                "FROM supervisor_finding ORDER BY id DESC LIMIT 10").fetchall()
        return [dict(row) for row in rows]
    except Exception:                         # noqa: BLE001
        return []


def _current_exercise() -> dict | None:
    try:
        rows = autonomous.cycle_iterations(limit=1)
        if rows:
            row = rows[0]
            return {"iteration": row.get("iteration"), "scenario": row.get("scenario"),
                    "difficulty": row.get("difficulty"), "strategy": row.get("strategy"),
                    "verdict": row.get("verdict"), "created_at": row.get("created_at")}
    except Exception:                         # noqa: BLE001
        pass
    return None


def worker_status() -> dict:
    """Complete status for CLI and the Training Worker management section."""
    _init()
    auth = _authorization()
    state = _worker_state()
    live_lock = _lock_live()
    external_running = bool(live_lock and int(live_lock.get("pid") or 0) != os.getpid())
    cycle_status = autonomous.cycle_status()
    if external_running and isinstance(cycle_status, dict):
        cycle_status = dict(cycle_status)
        cycle_status.update({"active": True, "thread_alive": True,
                             "note": "Continuous training is running in the standalone worker process."})
    cycle = cycle_status.get("cycle")
    owner = state.get("owner_id") or (cycle.get("owner_id") if cycle else None)
    metrics = autonomous.cycle_metrics(cycle_id=cycle["id"]) if cycle else {}
    snapshot = resource_monitor.resource_snapshot()
    age = heartbeat_age_s()
    running = _thread_alive() or external_running
    if cycle and isinstance(cycle.get("config"), dict):
        effective_config = autonomous.normalize_config(cycle["config"])
    elif owner:
        effective_config = autonomous.get_config(int(owner))
    else:
        effective_config = dict(autonomous.DEFAULT_CONFIG)
    health = resource_monitor.health_check(
        effective_config, heartbeat_age_s=age if running else None)
    try:
        sync_state = sync.sync_status()
    except Exception as exc:                  # noqa: BLE001
        sync_state = {"error": str(exc), "awaiting_lesson_count": 0, "authorized_peers": 0}
    availability = "running" if running else ("available_authorized" if auth.get("authorized")
                                              else "authorization_required")
    return {
        "authorized": bool(auth.get("authorized")),
        "authorized_at": auth.get("authorized_at"),
        "availability": availability,
        "paid_service": False,
        "network_service_exposed": False,
        "running": running,
        "worker_process_running": running,
        "worker_pid": (live_lock or {}).get("pid") if external_running else os.getpid(),
        "worker_present_on_disk": True,
        "platform": sys.platform, "host": platform.node(),
        "pid": os.getpid(), "thread_name": WORKER_THREAD_NAME,
        "worker_thread_alive": running,
        "cycle_thread_alive": running or any(t.name == autonomous.CYCLE_THREAD_NAME and t.is_alive()
                                             for t in threading.enumerate()),
        "duplicate_lock_live": live_lock is not None,
        "lock": live_lock or read_lock(),
        "status": "running" if running else state.get("status") or "stopped",
        "state": state,
        "heartbeat_age_s": None if age is None else round(age, 1),
        "heartbeat_stale": bool(age is not None and age > HEARTBEAT_STALE_SECONDS and running),
        "cycle": ({key: cycle.get(key) for key in
                   ("id", "owner_id", "status", "iterations", "checkpoints", "started_at",
                    "updated_at", "last_iteration_at", "last_note", "last_error",
                    "wait_reason", "thread_name")} if cycle else None),
        "cycle_status": cycle_status,
        "current_exercise": _current_exercise(),
        "metrics": {key: metrics.get(key) for key in
                    ("iterations", "total_cpu_seconds", "avg_cpu_percent_of_wall",
                     "avg_cpu_percent_of_total", "peak_ram_mb", "checkpoints",
                     "genuine_improvements", "difficulty_changes", "lessons_recorded",
                     "db_growth_bytes")}
        if metrics else {},
        "resources": snapshot,
        "health": health,
        "supervisor_findings": _latest_supervisor_findings(),
        "local_events": events(20),
        "last_sync": sync_state.get("last_sync_at"),
        "last_sync_at": sync_state.get("last_sync_at"),
        "last_import_at": sync_state.get("last_import_at"),
        "last_export_at": sync_state.get("last_export_at"),
        "last_sync_cycle_at": state.get("last_sync_cycle_at"),
        "last_sync_error": state.get("last_sync_error"),
        "last_sync_cycle_summary": state.get("last_sync_cycle_summary") or {},
        "sync": sync_state,
        "validated_lessons_awaiting_import": sync_state.get("awaiting_lesson_count", 0),
        "awaiting_lessons": sync_state.get("awaiting_lessons") or [],
        "errors": [item for item in (state.get("last_error"),
                                     (cycle or {}).get("last_error"),
                                     state.get("last_sync_error")) if item][:3],
        "recovery": {"last_recovery_at": state.get("last_recovery_at"),
                     "recovered_count": state.get("recovered_count", 0),
                     "stale_lock_removed": state.get("stale_lock_removed", False),
                     "resumed_from_saved": state.get("resumed_from_saved", False)},
        "resource_limits": effective_config,
    }


def worker_text(status: dict | None = None) -> str:
    data = status or worker_status()
    cycle = data.get("cycle") or {}
    exercise = data.get("current_exercise") or {}
    resources = data.get("resources") or {}
    health = data.get("health") or {}
    sync_state = data.get("sync") or {}
    recovery = data.get("recovery") or {}
    lines = [
        "TRAINING WORKER MANAGEMENT",
        f"Availability: {data.get('availability')} | Worker status: {data.get('status')} | "
        f"Authorized: {'YES' if data.get('authorized') else 'NO'} | "
        f"Platform: {data.get('platform')} | Host: {data.get('host')}",
        f"Worker process/thread: {data.get('thread_name')} | Lock present: "
        f"{'YES' if data.get('lock') else 'NO'} | Duplicate workers prevented: YES",
        f"Training cycle: #{cycle.get('id') or '-'} status={cycle.get('status') or 'idle'} | "
        f"iterations={cycle.get('iterations', 0)} | checkpoints={cycle.get('checkpoints', 0)} | "
        f"last note: {cycle.get('last_note') or 'none'}",
        f"Current/last exercise: {exercise.get('scenario') or 'none'} "
        f"[{exercise.get('difficulty') or '-'}] strategy={exercise.get('strategy') or '-'} "
        f"verdict={exercise.get('verdict') or '-'}",
        f"Last sync: {data.get('last_sync_at') or 'never'} | Last import: "
        f"{data.get('last_import_at') or 'never'} | Last export: {data.get('last_export_at') or 'never'}",
        f"Supervisor findings: {len(data.get('supervisor_findings') or [])} local | "
        f"Validated lessons awaiting import: {data.get('validated_lessons_awaiting_import', 0)} "
        f"(authorized peers {sync_state.get('authorized_peers', 0)})",
        "",
        "RESOURCE CONSUMPTION (CPU-FIRST; NO GPU MODEL LOADED)",
        f"CPU seconds: {resources.get('cpu_seconds')} | System CPU: "
        f"{resources.get('cpu_percent_system')}% ({resources.get('cpu_source')}) | RAM: "
        f"{resources.get('ram_mb')} MB (peak {resources.get('peak_working_set_mb')} MB) | "
        f"Threads: {resources.get('threads')}",
        f"Idle: {resources.get('idle_seconds')} s ({resources.get('idle_source')}) | Priority: "
        f"{(resources.get('priority') or {}).get('priority')} | GPU detection: "
        f"{'available' if (resources.get('gpu') or {}).get('available') else 'not available'} "
        f"(models loaded: {(resources.get('gpu') or {}).get('models_loaded')})",
        f"Limits: CPU {((data.get('resource_limits') or {}).get('max_cpu_percent'))}% of "
        f"{((data.get('resource_limits') or {}).get('cpu_limit_basis') or 'total_system').replace('_', ' ')} "
        f"| RAM {((data.get('resource_limits') or {}).get('max_ram_mb'))} MB | GPU inference: disabled",
        f"Worker health: {health.get('status')} | Heartbeat age: "
        f"{data.get('heartbeat_age_s') if data.get('heartbeat_age_s') is not None else '-'} s | "
        f"Issues: {', '.join(health.get('issues') or []) or 'none'}",
        "",
        "RECOVERY AND ERRORS",
        f"Last recovery: {recovery.get('last_recovery_at') or 'never'} | recovered cycles: "
        f"{recovery.get('recovered_count', 0)} | stale lock removed: "
        f"{recovery.get('stale_lock_removed')}",
        "Errors: " + (" | ".join(str(item) for item in data.get("errors") or []) or "none"),
        "",
        "VALIDATED LESSONS AWAITING IMPORT",
    ]
    awaiting = data.get("awaiting_lessons") or []
    if awaiting:
        for item in awaiting[:8]:
            lines.append(f"- {item.get('title')} (confidence {item.get('confidence')}, "
                         f"evidence {item.get('evidence_count')}, sender {item.get('sender')})")
    else:
        lines.append("- none")
    lines.append("")
    lines.append("LATEST SUPERVISOR FINDINGS")
    findings = data.get("supervisor_findings") or []
    if findings:
        for item in findings[:8]:
            lines.append(f"- [{item.get('severity')}] {item.get('title')}")
    else:
        lines.append("- none")
    return "\n".join(lines)


# -------------------------------------------------------------- verification

@contextmanager
def _isolated_data_dir():
    folder = Path(tempfile.mkdtemp(prefix="lwc_worker_verify_"))
    old_data = os.environ.get("LWC_DATA_DIR")
    old_evidence = os.environ.get("LWC_EVIDENCE_DIR")
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    try:
        yield folder
    finally:
        if old_data is None:
            os.environ.pop("LWC_DATA_DIR", None)
        else:
            os.environ["LWC_DATA_DIR"] = old_data
        if old_evidence is None:
            os.environ.pop("LWC_EVIDENCE_DIR", None)
        else:
            os.environ["LWC_EVIDENCE_DIR"] = old_evidence
        shutil.rmtree(folder, ignore_errors=True)


def _wait_for(predicate, timeout: float = 40.0, step: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def verify_local_runtime() -> dict:
    """Run an isolated one-iteration worker check. Uses a temporary data folder."""
    checks = []
    old_ready = _READY.copy()
    old_runtime = dict(_RUNTIME)
    with _isolated_data_dir() as folder:
        # Clear memoized table-ready keys for the temporary database.
        _READY.clear()
        _RUNTIME.update({"thread": None, "stop": None, "owner_id": None, "cycle_id": None,
                         "started_at": None})
        try:
            snapshot = resource_monitor.resource_snapshot()
            checks.append({"name": "CPU/RAM monitoring available",
                           "passed": snapshot.get("cpu_seconds") is not None
                           and snapshot.get("ram_mb") is not None})
            checks.append({"name": "CPU-first with no GPU model loaded",
                           "passed": snapshot.get("cpu_first") is True
                           and snapshot.get("gpu_models_loaded") is False
                           and (snapshot.get("gpu") or {}).get("models_loaded") is False})
            checks.append({"name": "idle detection result is explicit",
                           "passed": bool(snapshot.get("idle_source"))
                           and (snapshot.get("idle_measurable") is True
                                or "unavailable" in str(snapshot.get("idle_source")).lower()
                                or "no " in str(snapshot.get("idle_source")).lower())})
            refused = start_worker({"iteration_sleep_s": 0.0, "train_only_when_idle": False})
            checks.append({"name": "worker refuses start without explicit authorization",
                           "passed": refused.get("started") is False
                           and "not authorized" in str(refused.get("reason")).lower()})
            auth = authorize_worker("local-verification-token")
            checks.append({"name": "explicit worker authorization succeeds",
                           "passed": auth.get("authorized") is True and is_worker_authorized()})
            started = start_worker({
                "train_only_when_idle": False, "iteration_sleep_s": 0.0, "base_delay_s": 0.0,
                "max_cpu_percent": 95.0, "max_ram_mb": 2048.0, "checkpoint_every": 1,
                "max_iterations_per_run": 1, "unseen_evaluations": 2,
            }, max_iterations=1)
            checks.append({"name": "standalone worker starts with a single lock",
                           "passed": started.get("started") is True
                           and started.get("thread_name") == WORKER_THREAD_NAME
                           and lock_path().exists()})
            finished = _wait_for(lambda: not _thread_alive(), timeout=45.0)
            cycle = autonomous.latest_cycle()
            metrics = autonomous.cycle_metrics(cycle_id=cycle["id"]) if cycle else {}
            checks.append({"name": "worker completes one persistent cycle iteration",
                           "passed": bool(finished and cycle and int(cycle["iterations"]) >= 1
                                          and int(cycle["checkpoints"]) >= 1)})
            checks.append({"name": "local experience database records the exercise",
                           "passed": bool(cycle and metrics.get("total_cpu_seconds", 0) >= 0
                                          and len(autonomous.curriculum_rows(int(cycle["owner_id"])))
                                          >= 13)})
            checks.append({"name": "worker lock is released cleanly after stop",
                           "passed": not lock_path().exists() and not _thread_alive()
                           and not any(t.name == autonomous.CYCLE_THREAD_NAME and t.is_alive()
                                       for t in threading.enumerate())})
            checks.append({"name": "no duplicate worker threads remain",
                           "passed": training.active_worker_count() == 0
                           and not any(t.name == WORKER_THREAD_NAME and t.is_alive()
                                       for t in threading.enumerate())})
        finally:
            try:
                stop_worker(timeout=2.0)
            except Exception:                 # noqa: BLE001
                pass
            _release_lock()
            _READY.clear()
            _READY.update(old_ready)
            _RUNTIME.clear()
            _RUNTIME.update(old_runtime)
    passed = all(item["passed"] for item in checks)
    return {
        "passed": passed, "checks": checks, "isolated_temp_data": True,
        "platform": sys.platform, "os": platform.platform(),
        "linux": sys.platform.startswith("linux"),
        "no_network_used": True, "current_data_untouched": True,
        "note": "Standalone worker verified locally in a temporary data folder.",
    }


def runtime_text(result: dict | None = None) -> str:
    data = result or {"checks": [], "passed": False,
                      "platform": sys.platform, "os": platform.platform()}
    lines = ["STANDALONE TRAINING WORKER VERIFICATION (LOCAL, ISOLATED)",
             f"Platform: {data.get('platform')} | OS: {data.get('os')} | "
             f"Network used: NO | Current data untouched: YES"]
    for item in data.get("checks") or []:
        lines.append(f"- [{'PASS' if item['passed'] else 'FAIL'}] {item['name']}")
    lines.append(f"Overall standalone runtime verification: "
                 f"{'PASS' if data.get('passed') else 'FAIL'}")
    return "\n".join(lines)
