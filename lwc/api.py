"""Loopback-only local API for the Python War Cabinet backend.

Started by the Windows desktop shell, or from a terminal:

    python -m lwc.api [--data-dir PATH] [--port 0] [--campaign ID]

The standard library only. The server binds 127.0.0.1 (never 0.0.0.0), needs the
per-launch token in X-LWC-Token, and prints exactly one JSON line with the port
and token to stdout. This Python process is the only writer of cabinet.db; the
Windows shell and the web app go through this API. Nothing is sent to the game.
"""
from __future__ import annotations

import argparse
import hmac
import importlib.util
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import (__version__, adapter, capture, classify, collect, collection, cycle, db,
               economy, events, geography, intel, live, mapread, ocr, paths, reports,
               strategy)
from .config import GAMES, Settings
from .workspace import (BROWSER_IDS, WorkspaceController, is_game_window,
                        normalize_browser)

API_VERSION = "0.1.0"
MAX_BODY_BYTES = 16 * 1024 * 1024
ALLOWED_ORIGINS = ("https://warcabinet.local", "http://warcabinet.local")
ECONOMIC_SCREENS = ("stock_market", "resource_overview", "construction", "research",
                    "military_production")
NO_TEXT_PARSER = ("army_info", "newspaper")
DAY_PATTERN = re.compile(r"(?i)\b(?:game\s+)?day\s*[:#-]?\s*(\d{1,5})\b(?!\s*(?:of|availability))")
SPEED_PATTERNS = (
    re.compile(r"(?i)\bspeed\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*[x\u00d7]?"),
    re.compile(r"(?i)\b(\d+(?:[.,]\d+)?)\s*[x\u00d7]\s*(?:game\s*)?speed\b"),
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _number(value, default, low, high):
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = float(default)
    return max(float(low), min(float(high), result))


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)


# ------------------------------------------------------------------ LiveRecon

class LiveReconService:
    """One passive LiveRecon session at a time, wrapped for the local API."""

    def __init__(self, state):
        self.state = state
        self.engine = None
        self.campaign_id: int | None = None
        self.campaign_uid_value = ""
        self.window_label = ""
        self.session = ""
        self.started_at: str | None = None
        self.last_summary: dict = {}
        self.last_error = ""
        self.last_events: deque = deque(maxlen=20)
        self._lock = threading.RLock()

    @property
    def running(self) -> bool:
        engine = self.engine
        try:
            return bool(engine is not None and engine.running)
        except Exception:                              # noqa: BLE001
            return False

    def _make_engine(self, campaign_id: int, window, **kwargs):
        factory = self.state.live_factory
        if factory is not None:
            return factory(campaign_id, window, **kwargs)
        return live.LiveRecon(campaign_id, window, **kwargs)

    def start(self, campaign_row, window=None, params: dict | None = None,
              replace: bool = False) -> dict:
        params = params if isinstance(params, dict) else {}
        campaign_id = int(campaign_row["id"])
        with self._lock:
            engine = self.engine
            if self.running:
                if self.campaign_id == campaign_id:
                    return {**self.status(), "alreadyRunning": True}
                if not replace:
                    raise ApiError(
                        409, "LiveRecon is already observing another campaign. Stop it first.")
                old_engine = self.engine
            else:
                old_engine = None
        if old_engine is not None:
            try:
                summary = old_engine.stop(timeout=4.0)
                with self._lock:
                    self.last_summary = dict(summary or {})
            except Exception:                          # noqa: BLE001
                pass
            with self._lock:
                self.engine = None
        if window is None:
            window = self.state.workspace.window
        if window is None:
            raise ApiError(409, "No game window is selected. Open Call of War, or detect or "
                                "choose the game window first.")
        settings = self.state.settings
        interval = _number(params.get("interval"), settings.live_capture_interval_s or 1.0,
                           0.4, 10.0)
        settle = _number(params.get("settle_seconds", params.get("settle")),
                         settings.live_settle_seconds, 0.0, 10.0)
        min_confidence = _number(params.get("min_confidence"),
                                 settings.live_min_confidence, 0.0, 1.0)
        auto_pause = bool(params.get("auto_pause_minimized",
                                     settings.live_auto_pause_minimized))
        map_recognition = bool(params.get("map_recognition", True))
        source = (capture.WindowCaptureSource(window, client_area=True)
                  if isinstance(window, capture.WindowInfo) else window)
        campaign_owner = str(campaign_row["nation"] or "") if campaign_row is not None else ""
        tesseract_cmd = (os.environ.get("LWC_TESSERACT_CMD") or settings.tesseract_cmd)
        kwargs = {
            "interval": interval, "settle_seconds": settle,
            "min_confidence": min_confidence, "auto_pause_minimized": auto_pause,
            "tesseract_cmd": tesseract_cmd,
            "db_path": self.state.db_path,
            "on_event": self._on_event, "max_review": settings.live_max_review_items,
            "map_recognition": map_recognition,
            "campaign_owner": campaign_owner,
            "clock_reader": lambda path: collect.read_clock_text(path, tesseract_cmd),
            "reader": self.state.live_reader or self._reader_for(campaign_id),
        }
        if self.state.recordings_root is not None:
            kwargs["root"] = self.state.recordings_root
        try:
            engine = self._make_engine(campaign_id, source, **kwargs)
        except Exception as exc:                       # noqa: BLE001
            raise ApiError(500, f"LiveRecon could not start: {exc}")
        label = ""
        try:
            label = str(source.label() or "")
        except Exception:                              # noqa: BLE001
            label = ""
        # Set the campaign before start so the 'started' event is attributed right.
        with self._lock:
            self.engine = engine
            self.campaign_id = campaign_id
            self.campaign_uid_value = adapter.campaign_uid(campaign_id,
                                                            path=self.state.db_path)
            self.window_label = label
            self.session = str(getattr(engine, "session", "") or "")
            self.started_at = _iso_now()
            self.last_error = ""
            self.last_summary = {}
        try:
            started = engine.start()
        except ValueError as exc:
            with self._lock:
                if self.engine is engine:
                    self.engine = None
            raise ApiError(409, str(exc))
        except Exception as exc:                       # noqa: BLE001
            with self._lock:
                if self.engine is engine:
                    self.engine = None
            raise ApiError(500, f"LiveRecon could not start: {exc}")
        if not started:
            with self._lock:
                if self.engine is engine:
                    self.engine = None
            raise ApiError(409, "LiveRecon is already running.")
        with self._lock:
            self.session = str(getattr(engine, "session", "") or self.session)
        return self.status()

    def _reader_for(self, campaign_id: int):
        """Wrap the OCR reader so recognised text also updates the game clock."""
        def reader(path, tesseract_cmd="tesseract"):
            item = collect.read_screen(path, tesseract_cmd)
            try:
                text = "\n".join(part for part in (
                    str((item or {}).get("text") or ""),
                    str((item or {}).get("clock_text") or "")) if part)
                if text:
                    self.state.observe_clock(campaign_id, text)
            except Exception:                          # noqa: BLE001 - clock is optional
                pass
            return item
        # Lets LiveRecon use the map fast path through this wrapper as well.
        reader.lwc_collect_reader = True
        return reader

    def pause(self) -> dict:
        engine = self.engine
        if engine is None or not self.running:
            raise ApiError(409, "LiveRecon is not running.")
        changed = bool(engine.pause())
        return {**self.status(), "changed": changed}

    def resume(self) -> dict:
        engine = self.engine
        if engine is None or not self.running:
            raise ApiError(409, "LiveRecon is not running.")
        changed = bool(engine.resume())
        return {**self.status(), "changed": changed}

    def stop(self, timeout: float = 6.0) -> dict:
        with self._lock:
            engine = self.engine
            if engine is None:
                return {**self.status(), "changed": False, "summary": None}
            self.engine = None
        try:
            summary = engine.stop(timeout=timeout) or {}
        except Exception as exc:                       # noqa: BLE001
            summary = {"error": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            self.last_summary = dict(summary)
            self.session = str(summary.get("session") or self.session)
        return {**self.status(), "changed": True, "summary": summary}

    def _on_event(self, event: dict) -> None:
        event = event if isinstance(event, dict) else {"kind": "update"}
        kind = str(event.get("kind") or "update")
        stamp = _iso_now()
        detail: dict = {"kind": kind}
        if kind == "observation":
            detail.update({"screen": event.get("screen"), "status": event.get("status"),
                           "text": str(event.get("text") or "")[:240],
                           "seconds": event.get("seconds")})
        elif kind == "review":
            entry = event.get("entry") or {}
            detail.update({"screen": entry.get("screen"), "reason": entry.get("reason")})
        elif kind == "error":
            detail["text"] = str(event.get("text") or "")[:400]
        elif kind in ("started", "paused", "resumed", "stopped"):
            if event.get("session"):
                detail["session"] = event.get("session")
        with self._lock:
            if kind == "error":
                self.last_error = str(event.get("text") or "")
            self.last_events.append({"at": stamp, **detail})
            campaign_id = self.campaign_id
        if campaign_id is not None:
            self.state.publish(campaign_id, "liverecon_" + kind, detail=detail)

    def status(self) -> dict:
        with self._lock:
            engine = self.engine
            campaign_uid_value = self.campaign_uid_value
            window_label = self.window_label
            last_summary = dict(self.last_summary) if self.last_summary else None
            last_error = self.last_error
            started_at = self.started_at
            recent = list(self.last_events)
            session = self.session
        if engine is None:
            return {"running": False, "state": "off", "campaign": campaign_uid_value or None,
                    "window": window_label, "session": session, "summary": last_summary,
                    "lastError": last_error, "startedAt": started_at, "recentEvents": recent}
        try:
            snapshot = dict(engine.snapshot())
        except Exception as exc:                       # noqa: BLE001
            snapshot = {"state": "unknown", "running": False,
                        "last_error": f"{type(exc).__name__}: {exc}"}
        snapshot["campaign"] = campaign_uid_value
        snapshot["window"] = window_label
        snapshot["startedAt"] = started_at
        snapshot["lastError"] = last_error or snapshot.get("last_error") or ""
        snapshot["recentEvents"] = recent
        snapshot.setdefault("summary", last_summary)
        snapshot["running"] = bool(snapshot.get("running", self.running))
        return snapshot


# ------------------------------------------------------------------ analysis
class CabinetAnalysisService:
    """One bounded background worker for deep Cabinet analysis.

    A request never blocks capture or HTTP handlers. If a campaign is already
    queued or running, another request coalesces onto it instead of piling up.
    """

    def __init__(self, state):
        self.state = state
        self._cond = threading.Condition()
        self._pending: list[int] = []
        self._queued: set[int] = set()
        self._status: dict[int, dict] = {}
        self._thread: threading.Thread | None = None
        self._closed = True

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> bool:
        with self._cond:
            if self.running:
                return False
            self._closed = False
            self._thread = threading.Thread(target=self._worker, name="lwc-cabinet-analysis",
                                            daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout: float = 3.0) -> None:
        with self._cond:
            self._closed = True
            self._pending.clear()
            self._queued.clear()
            self._cond.notify_all()
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def request(self, campaign_id: int, kinds: list[str] | None = None) -> dict:
        cid = int(campaign_id)
        stamp = _iso_now()
        with self._cond:
            current = self._status.get(cid) or {}
            if current.get("state") == "running":
                return {**current, "alreadyRunning": True}
            if cid not in self._queued:
                if len(self._pending) >= 8:
                    dropped = self._pending.pop(0)
                    self._queued.discard(dropped)
                self._pending.append(cid)
                self._queued.add(cid)
            self._status[cid] = {
                "state": "queued", "running": False, "queued": True,
                "campaign": cid, "queuedAt": stamp, "startedAt": current.get("startedAt"),
                "finishedAt": current.get("finishedAt"), "durationMs": None,
                "error": "", "kinds": list(kinds or ["cabinet_analysis"]),
                "briefingAt": current.get("briefingAt"),
            }
            self._cond.notify_all()
            return dict(self._status[cid])

    def status(self, campaign_id: int) -> dict:
        cid = int(campaign_id)
        with self._cond:
            item = self._status.get(cid)
            if item is not None:
                return dict(item)
        return {"state": "idle", "running": False, "queued": False, "campaign": cid,
                "startedAt": None, "finishedAt": None, "durationMs": None, "error": "",
                "kinds": [], "briefingAt": None}

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._closed and not self._pending:
                    self._cond.wait(0.25)
                if self._closed:
                    return
                cid = self._pending.pop(0)
                self._queued.discard(cid)
                previous = self._status.get(cid) or {}
                kinds = list(previous.get("kinds") or ["cabinet_analysis"])
                started_at = _iso_now()
                self._status[cid] = {
                    "state": "running", "running": True, "queued": False,
                    "campaign": cid, "queuedAt": previous.get("queuedAt"),
                    "startedAt": started_at, "finishedAt": None, "durationMs": None,
                    "error": "", "kinds": kinds, "briefingAt": previous.get("briefingAt"),
                }
            started = time.perf_counter()
            briefing = None
            report = None
            error = ""
            try:
                briefing = adapter.briefing_for(cid, level="detailed",
                                                path=self.state.db_path)
                self.state._store_briefing(cid, briefing)
                report = cycle.build_executor(self.state.db_path).execute(
                    cid, list(kinds or ["cabinet_analysis"]))
                self.state.hub.set_analysis(cid, {
                    "campaign_id": cid, "revision": self.state.hub.revision(),
                    "kinds": list(kinds or ["cabinet_analysis"]),
                    "analysed_at": _iso_now(), "duration_ms": round(
                        (time.perf_counter() - started) * 1000.0, 3),
                    "data": {"briefing": briefing, "cycle": report, "kinds": list(kinds),
                             "deep": True},
                })
            except Exception as exc:                   # noqa: BLE001 - report, do not stop worker
                error = f"{type(exc).__name__}: {exc}"
            duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
            finished_at = _iso_now()
            with self._cond:
                self._status[cid] = {
                    "state": "error" if error else "done", "running": False, "queued": False,
                    "campaign": cid, "queuedAt": previous.get("queuedAt"),
                    "startedAt": started_at, "finishedAt": finished_at,
                    "durationMs": duration_ms, "error": error, "kinds": kinds,
                    "briefingAt": (briefing.get("generatedAt") if isinstance(briefing, dict)
                                   else previous.get("briefingAt")),
                    "findings": len((briefing or {}).get("findings") or [])
                    if isinstance(briefing, dict) else 0,
                    "priorities": len((briefing or {}).get("priorities") or [])
                    if isinstance(briefing, dict) else 0,
                    "cycleVersion": (report or {}).get("reportVersion")
                    if isinstance(report, dict) else None,
                }
            try:
                self.state.publish(cid, "cabinet_analysis", detail={
                    "ok": not bool(error), "error": error, "durationMs": duration_ms,
                    "findings": len((briefing or {}).get("findings") or [])
                    if isinstance(briefing, dict) else 0,
                    "briefingAt": (briefing or {}).get("generatedAt")
                    if isinstance(briefing, dict) else None,
                })
            except Exception:                          # noqa: BLE001 - publish must not stop
                pass


# ------------------------------------------------------------------ API state

class ApiState:
    """Everything the HTTP handlers share: database path, hub, workspace, live."""

    def __init__(self, db_path=None, settings: Settings | None = None,
                 window_lister=None, window_launcher=None, work_area_fn=None,
                 move_window_fn=None, live_factory=None, live_reader=None,
                 ollama_client=None, client_factory=None, watch_windows: bool = False,
                 watch_interval: float = 5.0, auto_start_live: bool = True,
                 analysis_delay: float = 2.0, analysis_max_wait: float = 10.0,
                 recordings_root=None):
        self.db_path = Path(db_path) if db_path else None
        self.settings = settings or Settings.load()
        self.recordings_root = recordings_root
        self.live_reader = live_reader
        self.live_factory = live_factory
        self.ollama_client = ollama_client
        self.client_factory = client_factory
        self.auto_start_live = bool(auto_start_live)
        self.watch_interval = max(0.2, float(watch_interval))
        self.workspace = WorkspaceController(
            self.settings, lister=window_lister, launcher=window_launcher,
            work_area_fn=work_area_fn, move_window_fn=move_window_fn)
        self.live = LiveReconService(self)
        self.hub = events.EventHub(analyse=self._analyse, delay=analysis_delay,
                                   max_wait=analysis_max_wait)
        self.analysis_service = CabinetAnalysisService(self)
        self._briefing_cache: dict[int, dict] = {}
        self._briefing_cached_at: dict[int, float] = {}
        self._briefing_lock = threading.RLock()
        self._api_lock = threading.Lock()
        self._api_timing: deque = deque(maxlen=50)
        self._api_count = 0
        self._api_total = 0.0
        self._api_max = 0.0
        self._api_last = 0.0
        self._api_last_at: str | None = None
        self._collection_stop = threading.Event()
        self._collection_thread: threading.Thread | None = None
        self._collection_lock = threading.RLock()
        self.watch_windows = bool(watch_windows)
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None
        self._prepared = False
        self._prepare_lock = threading.Lock()
        self._closed = False

    # ------------------------------------------------------------- life cycle

    def prepare(self) -> None:
        with self._prepare_lock:
            if self._prepared:
                return
            db.init_db(path=self.db_path)
            try:
                db.backup_database(path=self.db_path)
            except Exception:                          # noqa: BLE001 - backup is best effort
                pass
            self.hub.start()
            events.attach(self.hub)
            self.analysis_service.start()
            self._recover_collections()
            self._start_collection_monitor()
            self.workspace.add_listener(self._on_workspace_event)
            if self.watch_windows:
                self._start_watcher()
            self._prepared = True

    def close(self) -> None:
        self._closed = True
        self._watch_stop.set()
        self._collection_stop.set()
        thread = self._watch_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        collection_thread = self._collection_thread
        if collection_thread is not None and collection_thread is not threading.current_thread():
            collection_thread.join(timeout=2.0)
        try:
            self.live.stop(timeout=3.0)
        except Exception:                              # noqa: BLE001
            pass
        self.analysis_service.stop(timeout=3.0)
        self.hub.stop()
        events.detach(self.hub)

    def _recover_collections(self) -> None:
        """A backend restart pauses any session that was collecting."""
        try:
            rows = db.campaigns(path=self.db_path)
        except Exception:                              # noqa: BLE001
            return
        for row in rows:
            try:
                cid = int(row["id"])
                session = collection.load_session(cid, path=self.db_path)
                if session.get("state") in ("collecting", "paused"):
                    collection.recover_session(cid, path=self.db_path)
            except Exception:                          # noqa: BLE001 - one session is optional
                pass

    def _start_collection_monitor(self) -> None:
        thread = self._collection_thread
        if thread is not None and thread.is_alive():
            return
        self._collection_stop.clear()
        self._collection_thread = threading.Thread(
            target=self._collection_monitor_loop, name="lwc-collection-monitor", daemon=True)
        self._collection_thread.start()

    def _collection_monitor_loop(self) -> None:
        while not self._collection_stop.is_set() and not self._closed:
            try:
                rows = db.campaigns(path=self.db_path)
            except Exception:                              # noqa: BLE001
                rows = []
            for row in rows:
                if self._collection_stop.is_set() or self._closed:
                    break
                try:
                    self._collection_tick(int(row["id"]))
                except Exception:                          # noqa: BLE001 - monitor never stops
                    pass
            self._collection_stop.wait(1.25)

    def _collection_tick(self, campaign_id: int) -> None:
        """Complete an active session when every target is current."""
        cid = int(campaign_id)
        with self._collection_lock:
            session = collection.load_session(cid, path=self.db_path)
            if session.get("state") not in ("collecting", "paused"):
                return
            if not collection.is_complete(cid, path=self.db_path):
                return
            snapshot = collection.complete_session(cid, path=self.db_path)
            self.publish(cid, "collection_complete", detail={
                "progress": snapshot.get("progress"),
                "state": snapshot.get("state"),
                "completedAt": snapshot.get("completedAt"),
            })
        try:
            self.analysis_service.request(cid, kinds=["collection_complete", "cabinet_analysis"])
        except Exception:                                  # noqa: BLE001 - collection stays complete
            pass

    def _start_watcher(self) -> None:
        thread = self._watch_thread
        if thread is not None and thread.is_alive():
            return
        self._watch_stop.clear()
        self._watch_thread = threading.Thread(target=self._watch_loop,
                                              name="lwc-window-watch", daemon=True)
        self._watch_thread.start()

    def _watch_loop(self) -> None:
        while not self._watch_stop.is_set() and not self._closed:
            try:
                current = self.workspace.window
                if current is None or not is_game_window(current):
                    self.workspace.auto_detect()
            except Exception:                          # noqa: BLE001 - watcher never stops
                pass
            self._watch_stop.wait(self.watch_interval)

    def _auto_live_campaign(self):
        try:
            campaigns = db.campaigns(path=self.db_path)
        except Exception:                              # noqa: BLE001
            return None
        if not campaigns:
            return None
        active = getattr(self.settings, "active_campaign_id", None)
        if active is not None:
            try:
                row = db.get_campaign(int(active), path=self.db_path)
            except Exception:                          # noqa: BLE001
                row = None
            if row is not None:
                return row
        if len(campaigns) == 1:
            return campaigns[0]
        return None

    def _on_workspace_event(self, event: str, window) -> None:
        if event != "selected":
            return
        if self._closed or not self.auto_start_live:
            return
        if not getattr(self.settings, "workspace_auto_start_live", True):
            return
        if self.live.running:
            return
        row = self._auto_live_campaign()
        if row is None:
            return
        try:
            self.live.start(row, window=window)
        except ApiError as exc:
            self.publish(int(row["id"]), "liverecon_error", detail={"error": exc.message})
        except Exception as exc:                       # noqa: BLE001
            self.publish(int(row["id"]), "liverecon_error",
                         detail={"error": f"{type(exc).__name__}: {exc}"})

    # ---------------------------------------------------------------- helpers

    def publish(self, campaign_id: int, kind: str, detail=None) -> int:
        return self.hub.publish(int(campaign_id), kind, detail=detail)

    def _cached_briefing(self, campaign_id: int, max_age: float = 30.0) -> dict | None:
        with self._briefing_lock:
            briefing = self._briefing_cache.get(int(campaign_id))
            cached_at = float(self._briefing_cached_at.get(int(campaign_id), 0.0))
        if briefing is None:
            return None
        if time.time() - cached_at > max(0.0, float(max_age)):
            return None
        return briefing

    def _store_briefing(self, campaign_id: int, briefing: dict) -> dict:
        with self._briefing_lock:
            self._briefing_cache[int(campaign_id)] = briefing
            self._briefing_cached_at[int(campaign_id)] = time.time()
        return briefing

    def _analyse(self, campaign_id: int, kinds) -> dict:
        """Run the event-driven operational cycle when campaign memory changes.

        The full strategic briefing is cached and refreshed by the bounded deep
        analysis worker (or by the explicit briefing request), so the live
        snapshot and API handlers are not made to wait for it on every change.
        """
        cid = int(campaign_id)
        executor = cycle.build_executor(self.db_path)
        report = executor.execute(cid, list(kinds))
        briefing = self._cached_briefing(cid, max_age=30.0)
        if briefing is None:
            briefing = self._store_briefing(
                cid, adapter.briefing_for(cid, level="medium", path=self.db_path))
        return {"briefing": briefing, "cycle": report, "kinds": list(kinds)}

    def record_api(self, method: str, path: str, status: int, seconds: float) -> None:
        value = max(0.0, float(seconds))
        stamp = _iso_now()
        with self._api_lock:
            self._api_count += 1
            self._api_total += value
            self._api_max = max(self._api_max, value)
            self._api_last = value
            self._api_last_at = stamp
            self._api_timing.append({
                "at": stamp, "method": str(method or "GET")[:8],
                "path": str(path or "")[:120], "status": int(status or 0),
                "ms": round(value * 1000.0, 3),
            })

    def api_timing(self) -> dict:
        with self._api_lock:
            count = int(self._api_count)
            return {
                "requests": count,
                "averageMs": round((self._api_total / count) * 1000.0, 3) if count else 0.0,
                "maxMs": round(self._api_max * 1000.0, 3),
                "lastMs": round(self._api_last * 1000.0, 3),
                "lastAt": self._api_last_at,
                "recent": list(self._api_timing)[-5:],
            }

    def campaign_row(self, ref):
        text = str(ref or "").strip()
        if not text:
            raise ApiError(404, "Campaign not found.")
        row = db.campaign_by_uid(text, path=self.db_path)
        if row is None and text.isdigit():
            row = db.get_campaign(int(text), path=self.db_path)
        if row is None:
            raise ApiError(404, "Campaign not found.")
        return row

    def campaign_id(self, row) -> int:
        return int(row["id"])

    # ------------------------------------------------------------------ health

    def health(self) -> dict:
        ruleset = db.active_ruleset("call_of_war", path=self.db_path)
        folder = str(self.db_path.parent) if self.db_path else str(paths.user_dir())
        return {
            "ok": True,
            "version": __version__,
            "apiVersion": API_VERSION,
            "schema": db.SCHEMA_VERSION,
            "dataFolder": folder,
            "ruleset": ({
                "id": ruleset["id"], "game": ruleset["game"], "name": ruleset["name"],
                "gameVersion": ruleset["game_version"], "verifiedOn": ruleset["verified_on"],
            } if ruleset is not None else None),
            "appRuleset": "cow-1.0",
            "advisoryOnly": True,
            "modelAvailable": bool(self.ollama_client is not None
                                   or self.client_factory is not None),
        }

    # --------------------------------------------------------------- campaigns

    def list_campaigns(self) -> dict:
        return {"campaigns": [adapter.campaign_summary(row, path=self.db_path)
                              for row in db.campaigns(path=self.db_path)]}

    def create_campaign(self, payload: dict) -> dict:
        name = str(payload.get("name") or "").strip()[:200]
        if not name:
            raise ApiError(400, "A campaign name is required.")
        game = str(payload.get("game") or "call_of_war").strip()
        if game not in GAMES:
            game = "call_of_war"
        doctrine = adapter.doctrine(payload.get("doctrine"))
        nation = str(payload.get("nation") or "").strip()[:120]
        try:
            campaign_id = db.create_campaign(name, game, nation, doctrine, path=self.db_path)
        except Exception as exc:                       # noqa: BLE001
            raise ApiError(500, f"The campaign could not be created: {exc}")
        row = db.get_campaign(campaign_id, path=self.db_path)
        return {"campaign": adapter.campaign_summary(row, path=self.db_path)}

    def snapshot(self, row) -> dict:
        document = adapter.interchange_document(self.campaign_id(row), path=self.db_path)
        if document is None:
            raise ApiError(404, "Campaign not found.")
        return document

    def briefing(self, row, level: str = "medium") -> dict:
        level = str(level or "medium").strip().lower()
        if level not in ("short", "medium", "detailed"):
            level = "medium"
        cid = self.campaign_id(row)
        briefing = adapter.briefing_for(cid, level=level, path=self.db_path)
        self._store_briefing(cid, briefing)
        return briefing

    def cycle_report(self, row) -> dict:
        cid = self.campaign_id(row)
        cached = self.hub.analysis(cid)
        if cached and isinstance(cached.get("data"), dict) and cached["data"].get("cycle"):
            return {"cycle": cached["data"]["cycle"], "revision": cached.get("revision"),
                    "analysedAt": cached.get("analysed_at"), "pending": self.hub.is_pending(cid)}
        stored = db.last_operation_report(cid, path=self.db_path)
        return {"cycle": (stored or {}).get("payload"), "revision": None,
                "analysedAt": (stored or {}).get("created_at"), "pending": self.hub.is_pending(cid)}

    def observe_clock(self, campaign_id: int, text: str) -> dict:
        """Read the in-game day and speed when the recognised text shows them."""
        parsed = ocr.parse_clock_text(text or "")
        day = parsed.get("gameDay")
        speed = parsed.get("gameSpeed")
        if day is None and speed is None:
            return db.campaign_clock(campaign_id, path=self.db_path)
        return db.set_campaign_clock(campaign_id, game_day=day, game_speed=speed,
                                     path=self.db_path)

    def _finish_text(self, campaign_id: int, screen: str, out: dict, source: str) -> dict:
        try:
            intel.log_screen(campaign_id, "pasted-text", screen,
                             str(out.get("status") or "no_records"),
                             method="pasted text", source=source,
                             note=str(out.get("note") or "")[:240], path=self.db_path)
        except Exception:                                  # noqa: BLE001 - logging is optional
            pass
        return out

    def clock(self, row) -> dict:
        cid = self.campaign_id(row)
        stored = db.campaign_clock(cid, path=self.db_path)
        last = None
        try:
            log = intel.screen_log(cid, limit=1, path=self.db_path)
            if log:
                last = log[0].get("observed_at")
        except Exception:                              # noqa: BLE001
            pass
        if not last:
            try:
                newest = intel.records(cid, include_stale=False, limit=1, path=self.db_path)
                if newest:
                    last = newest[0].get("observed_at")
            except Exception:                              # noqa: BLE001
                pass
        if not last:
            try:
                with db.connect(self.db_path) as conn:
                    last = conn.execute(
                        "SELECT MAX(observed_at) FROM observation WHERE campaign_id = ?",
                        (cid,)).fetchone()[0]
            except Exception:                              # noqa: BLE001
                pass
        age = None
        if last:
            try:
                stamp = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                age = max(0.0, (datetime.now(timezone.utc) - stamp).total_seconds())
            except Exception:                           # noqa: BLE001
                pass
        return {
            "gameDay": stored["gameDay"],
            "gameSpeed": stored["gameSpeed"],
            "observedFrom": stored["observedFrom"],
            "lastObservationAt": last,
            "lastObservationAgeSeconds": round(age, 1) if age is not None else None,
            "fresh": bool(age is not None and age < 3600 * 6),
        }

    def set_clock(self, row, payload: dict) -> dict:
        cid = self.campaign_id(row)
        db.set_campaign_clock(cid,
                              game_day=payload.get("gameDay"),
                              game_speed=payload.get("gameSpeed"),
                              observed_from=payload.get("observedFrom"),
                              path=self.db_path)
        return self.clock(row)

    def diagnostics(self, row) -> dict:
        """Everything the in-app diagnostic panel needs, from live data only."""
        cid = self.campaign_id(row)
        workspace = self.workspace.status()
        live = self.live.status()
        clock = self.clock(row)
        summary = adapter.campaign_summary(row, path=self.db_path)
        counts = dict(summary.get("counts") or {})
        try:
            with db.connect(self.db_path) as conn:
                counts["economyMetrics"] = int(conn.execute(
                    "SELECT COUNT(*) FROM econ_metric WHERE campaign_id = ?",
                    (cid,)).fetchone()[0] or 0)
                counts["screensLogged"] = int(conn.execute(
                    "SELECT COUNT(*) FROM live_screen_log WHERE campaign_id = ?",
                    (cid,)).fetchone()[0] or 0)
                counts["observations"] = int(conn.execute(
                    "SELECT COUNT(*) FROM observation WHERE campaign_id = ?",
                    (cid,)).fetchone()[0] or 0)
        except Exception:                                  # noqa: BLE001
            pass
        screens: list[dict] = []
        try:
            screens = intel.screen_log(cid, limit=8, path=self.db_path)
        except Exception:                                  # noqa: BLE001
            screens = []
        cycle_entry = self.cycle_report(row)
        cycle_data = cycle_entry.get("cycle") if isinstance(cycle_entry, dict) else None
        ministry_summary: list[dict] = []
        cycle_view = None
        if isinstance(cycle_data, dict):
            rank = {"critical": 0, "caution": 1, "unknown": 2, "sound": 3}
            for ministry in cycle_data.get("ministries") or []:
                items = ministry.get("findings") or []
                severities = [str(item.get("severity") or "unknown") for item in items]
                ministry_summary.append({
                    "department": ministry.get("department"),
                    "findings": len(items),
                    "verified": sum(1 for item in items if item.get("verified")),
                    "highest": min(severities, key=lambda value: rank.get(value, 9))
                    if severities else "sound",
                })
            chief = cycle_data.get("chief") or {}
            cycle_view = {
                "createdAt": cycle_data.get("createdAt"),
                "significant": bool(cycle_data.get("significant")),
                "chiefSummary": chief.get("summary") or "",
                "needsAttention": chief.get("needsAttention", 0),
                "developments": [item.get("title") for item in
                                 (chief.get("developments") or [])][:6],
                "verification": cycle_data.get("verification") or {},
                "ministries": ministry_summary,
                "advisoryOnly": True,
            }
        db_file = Path(self.db_path) if self.db_path else paths.db_path()
        try:
            size_bytes = db_file.stat().st_size if db_file.exists() else 0
        except OSError:
            size_bytes = 0
        try:
            backups = len(list((db_file.parent / "backups").glob("cabinet-*.db")))
        except OSError:
            backups = 0
        configured_tesseract = (os.environ.get("LWC_TESSERACT_CMD")
                                or self.settings.tesseract_cmd)
        tesseract_path = ""
        if configured_tesseract:
            found = shutil.which(configured_tesseract)
            if found:
                tesseract_path = found
            elif Path(configured_tesseract).exists():
                tesseract_path = configured_tesseract
        errors: list[str] = []
        for text in (live.get("lastError"), workspace.get("lastError")):
            if text and str(text) not in errors:
                errors.append(str(text))
        for event in live.get("recentEvents") or []:
            if event.get("kind") == "error" and event.get("text") \
                    and str(event["text"]) not in errors:
                errors.append(str(event["text"]))
        analysis = self.analysis_service.status(cid)
        if analysis.get("error") and str(analysis["error"]) not in errors:
            errors.append(str(analysis["error"]))
        session = collection.load_session(cid, path=self.db_path)
        db_timing = db.timing()
        return {
            "campaign": {"uid": summary.get("uid"), "name": summary.get("name"),
                         "gameDay": clock.get("gameDay"),
                         "gameSpeed": clock.get("gameSpeed")},
            "clock": clock,
            "workspace": workspace,
            "capture": {
                "method": "client area",
                "window": workspace.get("window"),
                "state": workspace.get("state"),
                "framesSeen": live.get("frames_seen", 0),
                "captures": live.get("captures", live.get("frames_seen", 0)),
                "changedFrames": live.get("frames_seen", 0),
                "analyzed": live.get("analyzed", 0),
                "errors": live.get("errors", 0),
                "readerErrors": live.get("reader_errors", 0),
                "captureErrors": live.get("capture_errors", 0),
                "unreadable": live.get("unreadable", 0),
                "duplicates": live.get("duplicates", 0),
                "queueReplaced": live.get("queue_replaced", live.get("dropped", 0)),
                "inactiveWindowSkips": live.get("inactive_window_skips", 0),
                "activeWindow": live.get("active_window", True),
                "windowTitle": live.get("window_title") or "",
                "captureRatePerMinute": live.get("capture_rate_per_minute", 0),
                "lastSuccess": live.get("last_success") or "",
                "lastSuccessAt": live.get("last_success_at"),
                "lastObservation": live.get("last_observation") or "",
                "lastReadSeconds": live.get("last_read_seconds"),
                "queueDepth": live.get("queue_depth", 0),
                "dropped": live.get("dropped", 0),
                "timings": live.get("timings") or {},
            },
            "live": live,
            "recognition": {"lastScreen": live.get("screen"),
                            "lastLabel": live.get("screen_label"),
                            "screens": screens},
            "counts": counts,
            "cycle": cycle_view,
            "analysis": analysis,
            "timings": {
                "capture": {
                    "captures": live.get("captures", live.get("frames_seen", 0)),
                    "changedFrames": live.get("frames_seen", 0),
                    "duplicates": live.get("duplicates", 0),
                    "captureErrors": live.get("capture_errors", 0),
                    "unreadable": live.get("unreadable", 0),
                    "inactiveWindowSkips": live.get("inactive_window_skips", 0),
                    "ratePerMinute": live.get("capture_rate_per_minute", 0),
                },
                "ocr": live.get("timings") or {},
                "ministry": {"lastMs": analysis.get("durationMs"),
                             "at": analysis.get("finishedAt")},
                "api": self.api_timing(),
                "database": db_timing,
            },
            "collection": {"state": session.get("state"),
                           "mode": session.get("mode"),
                           "session": session.get("id")},
            "database": {
                "schema": db.SCHEMA_VERSION, "folder": str(db_file.parent),
                "sizeBytes": int(size_bytes), "backups": int(backups),
                "lastReportAt": (db.last_operation_report(cid, path=self.db_path)
                                 or {}).get("created_at"),
                "operations": db_timing,
            },
            "dependencies": {
                "python": sys.version.split()[0],
                "pillow": importlib.util.find_spec("PIL") is not None,
                "pytesseract": importlib.util.find_spec("pytesseract") is not None,
                "tesseractConfigured": configured_tesseract,
                "tesseractFound": bool(tesseract_path),
                "tesseractPath": tesseract_path,
                "modelAvailable": bool(self.ollama_client is not None
                                       or self.client_factory is not None),
                "ollamaUrl": self.settings.ollama_url,
            },
            "errors": errors[:8],
            "events": live.get("recentEvents") or [],
            "advisoryOnly": True,
        }


    # ------------------------------------------------------------------- intel

    def intel_text(self, row, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "Some text is required.")
        text = text[:20000]
        self.observe_clock(campaign_id, text)
        title = str(payload.get("title") or "").strip()[:200]
        source = str(payload.get("source") or "pasted text").strip()[:200] or "pasted text"
        panel = str(payload.get("panel") or payload.get("screen") or "auto").strip()
        if panel and panel.casefold() not in ("auto", "automatic"):
            screen = None
            for key, label in classify.LABELS.items():
                if panel.casefold() in (key.casefold(), str(label).casefold()):
                    screen = key
                    break
            if screen is None:
                raise ApiError(400, "Unknown panel name.")
            decision = {"screen": screen, "label": classify.label_for(screen),
                        "confidence": 1.0, "reason": "panel chosen by the player"}
        else:
            decision = classify.classify(text, title)
        screen = str(decision.get("screen") or "unknown")
        label = str(decision.get("label") or classify.label_for(screen))
        now = db.now_iso()
        session = "pasted-text"
        provenance = {"method": "pasted text", "source": source, "title": title,
                      "screen": screen, "reader": "text parser"}
        out = {
            "screen": screen, "label": label,
            "confidence": decision.get("confidence", 0.0),
            "classification": {"screen": screen, "label": label,
                               "confidence": decision.get("confidence", 0.0),
                               "reason": decision.get("reason") or "",
                               "alternatives": decision.get("alternatives") or []},
            "status": "no_records", "note": "", "added": 0, "matched": 0,
            "conflicts": 0, "rejected": 0, "records": [],
            "provisional": 0, "openConflicts": 0,
        }
        if screen in ECONOMIC_SCREENS:
            try:
                outcome = economy.observe_text(campaign_id, text, screen, title=title,
                                               source=source, observed_at=now,
                                               path=self.db_path)
            except Exception as exc:                   # noqa: BLE001
                out["status"] = "error"
                out["note"] = f"{type(exc).__name__}: {exc}"
                return self._finish_text(campaign_id, screen, out, source)
            out["added"] = int(outcome.get("added", 0))
            out["matched"] = int(outcome.get("unchanged", 0))
            out["conflicts"] = int(outcome.get("conflicts", 0))
            out["rejected"] = int(outcome.get("rejected_count") or len(
                outcome.get("rejected") or []))
            out["economy"] = {key: outcome.get(key) for key in
                              ("added", "updated", "unchanged", "conflicts", "accepted")}
            if out["added"] or out["matched"] or int(outcome.get("updated", 0)):
                out["status"] = "stored"
                out["note"] = (f"{out['added']} new, {int(outcome.get('updated', 0))} updated, "
                               f"{out['matched']} unchanged, {out['conflicts']} conflict(s)")
                self.publish(campaign_id, "economy_text")
            elif out["rejected"]:
                out["status"] = "unreadable"
                out["note"] = "No economic value could be read with an explicit label."
            else:
                out["note"] = "No economic value was recognised on this panel."
            out["provisional"] = int(intel.provisional_count(campaign_id, path=self.db_path))
            out["openConflicts"] = int(intel.open_conflict_count(campaign_id,
                                                                  path=self.db_path))
            return self._finish_text(campaign_id, screen, out, source)

        records: list[dict] = []
        try:
            if screen == "province_admin":
                rows = reports.parse_province_admin(text)
                if len(rows) < 2:
                    out["status"] = "unreadable"
                    out["note"] = "The province table could not be read; nothing was saved."
                else:
                    records = reports.province_records(
                        rows, source=source, observed_at=now,
                        owner=str(row["nation"] or ""))
            elif screen == "espionage":
                found = reports.parse_espionage(text, frame=0)
                records = reports.report_records(found, source=source, observed_at=now)
                if not records:
                    out["status"] = "unreadable"
                    out["note"] = "No espionage report could be read; nothing was saved."
            elif screen in ("diplomacy", "coalition"):
                records = reports.parse_diplomacy_records(
                    text, source=source, observed_at=now, screen=screen)
                if not records:
                    out["note"] = ("No explicit nation-and-relation line was read. "
                                   "Nothing was guessed.")
            elif screen == "combat_report":
                records = reports.parse_battle_records(
                    text, source=source, observed_at=now, screen=screen)
                if not records:
                    out["note"] = ("No explicit battle outcome or field was read. "
                                   "Nothing was guessed.")
            elif screen == "victory_points":
                records = reports.parse_standings_records(
                    text, source=source, observed_at=now, screen=screen)
                if not records:
                    found = mapread.find_provinces(text, game=str(row["game"] or "call_of_war"))
                    records = mapread.province_records(found, source=source, observed_at=now)
            elif screen == "strategic_map":
                found = mapread.find_provinces(text, game=str(row["game"] or "call_of_war"))
                records = mapread.province_records(found, source=source, observed_at=now)
            elif screen in NO_TEXT_PARSER:
                out["note"] = (f"The Python backend has no text parser for the {label} panel "
                               "yet. Read a screenshot from the game window, or keep the "
                               "entry in the offline web app.")
            elif screen == "unknown":
                out["note"] = ("The text matched no known panel. Choose the panel by hand, "
                               "then read it again.")
            else:
                records = []
        except Exception as exc:                       # noqa: BLE001
            out["status"] = "error"
            out["note"] = f"{type(exc).__name__}: {exc}"
            return self._finish_text(campaign_id, screen, out, source)

        records = [dict(record) for record in records if isinstance(record, dict)]
        for record in records:
            record.setdefault("source", source)
            record["source"] = record.get("source") or source
            record["screen"] = screen
            record["observed_at"] = record.get("observed_at") or now
            record["method"] = "pasted text"
        out["records"] = [{
            "kind": item.get("kind"), "subject": item.get("subject"),
            "attribute": item.get("attribute"), "value": item.get("value"),
            "confidence": item.get("confidence"),
        } for item in records]
        if records:
            try:
                result = intel.add_live(
                    campaign_id, records, session=session, source=source,
                    method="pasted text", provenance=provenance, path=self.db_path)
            except Exception as exc:                   # noqa: BLE001
                out["status"] = "error"
                out["note"] = f"{type(exc).__name__}: {exc}"
                return self._finish_text(campaign_id, screen, out, source)
            out["added"] = int(result.get("added", 0))
            out["matched"] = int(result.get("matched", 0))
            out["conflicts"] = int(result.get("conflicts", 0))
            if out["added"] or out["matched"] or out["conflicts"]:
                out["status"] = "stored"
                out["note"] = (f"{out['added']} new, {out['matched']} matched, "
                               f"{out['conflicts']} conflict(s)")
                if out["added"]:
                    try:
                        geography.sync_from_intel(campaign_id, path=self.db_path)
                    except Exception:                  # noqa: BLE001 - memory must not fail
                        pass
                self.publish(campaign_id, "intel_text")
            else:
                out["status"] = "no_records"
                out["note"] = "The reading matched nothing that could be stored."
        out["provisional"] = int(intel.provisional_count(campaign_id, path=self.db_path))
        out["openConflicts"] = int(intel.open_conflict_count(campaign_id,
                                                              path=self.db_path))
        return self._finish_text(campaign_id, screen, out, source)

    def intel_list(self, row, include_stale: bool = False) -> dict:
        campaign_id = self.campaign_id(row)
        records = intel.records(campaign_id, include_stale=include_stale, limit=200,
                                path=self.db_path)
        conflicts_list = intel.conflicts(campaign_id, include_resolved=False,
                                         path=self.db_path)
        return {
            "records": records,
            "conflicts": conflicts_list,
            "counts": {
                "provisional": int(intel.provisional_count(campaign_id, path=self.db_path)),
                "conflicts": int(intel.open_conflict_count(campaign_id, path=self.db_path)),
                "records": len(records),
            },
        }

    def _find_record(self, campaign_id: int, record_id: int) -> dict | None:
        for record in intel.records(campaign_id, include_stale=True, limit=5000,
                                    path=self.db_path):
            if int(record.get("id") or 0) == int(record_id):
                return record
        return None

    def intel_review(self, row, record_id: int, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        if self._find_record(campaign_id, record_id) is None:
            raise ApiError(404, "Intelligence record not found in this campaign.")
        action = str(payload.get("action") or "").strip().casefold()
        try:
            if action in ("retire", "retired"):
                result = intel.retire(record_id, reason=str(payload.get("reason") or ""),
                                      path=self.db_path)
            elif action in ("correct", "edit", "corrected"):
                result = intel.manual_edit(
                    record_id, value=payload.get("value"), attribute=payload.get("attribute"),
                    notes=payload.get("notes"), numeric=payload.get("numeric"),
                    path=self.db_path)
            elif action in ("dispute", "disputed"):
                result = intel.dispute(record_id, note=str(payload.get("note") or ""),
                                       path=self.db_path)
            elif action in ("unconfirm", "unconfirmed"):
                intel.confirm([record_id], confirmed=False, path=self.db_path)
                result = None
            else:
                confirmed = payload.get("confirmed")
                if confirmed is None:
                    confirmed = action not in ("reject", "false")
                intel.confirm([record_id], confirmed=bool(confirmed), path=self.db_path)
                result = None
        except ValueError as exc:
            raise ApiError(400, str(exc))
        self.publish(campaign_id, "intel_review")
        record = self._find_record(campaign_id, record_id)
        return {"record": record, "result": result if isinstance(result, dict) else None}

    def conflict_resolve(self, row, conflict_id: int, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        known = intel.conflicts(campaign_id, include_resolved=True, path=self.db_path)
        if not any(int(item.get("id") or 0) == int(conflict_id) for item in known):
            raise ApiError(404, "Conflict not found in this campaign.")
        accept_new = payload.get("accept_new", payload.get("acceptNew"))
        if accept_new is None:
            raise ApiError(400, "accept_new must say whether the new reading replaces the "
                                "confirmed one.")
        try:
            result = intel.resolve_conflict(conflict_id, accept_new=bool(accept_new),
                                            path=self.db_path)
        except ValueError as exc:
            raise ApiError(400, str(exc))
        self.publish(campaign_id, "conflict_resolved")
        return {"resolution": result.get("resolved"), "value": result.get("value"),
                "conflict_id": result.get("conflict_id"), "result": result,
                "openConflicts": int(
                    intel.open_conflict_count(campaign_id, path=self.db_path))}

    # ------------------------------------------------------------------ orders

    def orders_list(self, row) -> dict:
        return {"orders": adapter.orders_for(self.campaign_id(row), path=self.db_path)}

    def order_create(self, row, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        uid = adapter.campaign_uid(campaign_id, path=self.db_path)
        title = str(payload.get("title") or "").strip()
        if not title:
            raise ApiError(400, "An order title is required.")
        order = adapter.order_input(payload, uid)
        if db.get_order(order["order_uid"], path=self.db_path) is not None:
            raise ApiError(409, "An order with that id already exists.")
        try:
            stored = db.add_order(campaign_id, order, path=self.db_path)
        except Exception as exc:                       # noqa: BLE001
            raise ApiError(400, f"The order could not be stored: {exc}")
        self.publish(campaign_id, "orders")
        return {"order": adapter.order_to_app(stored, uid)}

    def order_decision(self, row, ref: str, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        uid = adapter.campaign_uid(campaign_id, path=self.db_path)
        existing = db.get_order(ref, path=self.db_path)
        if existing is None or int(existing.get("campaign_id") or 0) != campaign_id:
            raise ApiError(404, "Order not found in this campaign.")
        decision = payload.get("decision") or payload.get("status")
        outcome = payload.get("outcome")
        if not decision:
            if outcome is None:
                raise ApiError(400, "A decision is required.")
            updated = db.update_order(existing["order_uid"], path=self.db_path,
                                      outcome=outcome)
            if updated is None:
                raise ApiError(404, "Order not found in this campaign.")
            self.publish(campaign_id, "orders")
            return {"order": adapter.order_to_app(updated, uid)}
        note = str(payload.get("note") or payload.get("commanderNote")
                   or payload.get("commander_note") or "").strip()
        reason = str(payload.get("reason") or "").strip()
        objective = payload.get("objective")
        if isinstance(objective, str) and objective.strip():
            db.update_order(existing["order_uid"], path=self.db_path,
                            objective=objective.strip())
        try:
            updated = db.decide_order(existing["order_uid"], decision, note=note,
                                      reason=reason, outcome=outcome, path=self.db_path)
        except ValueError as exc:
            raise ApiError(400, str(exc))
        if updated is None:
            raise ApiError(404, "Order not found in this campaign.")
        self.publish(campaign_id, "orders")
        return {"order": adapter.order_to_app(updated, uid)}

    # ---------------------------------------------------------------- advisor

    def chat(self, row, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        question = str(payload.get("question") or "").strip()
        if not question:
            raise ApiError(400, "A question is required.")
        question = question[:2000]
        use_model = bool(payload.get("useModel", payload.get("use_model", True)))
        client = None
        if use_model:
            if self.ollama_client is not None:
                client = self.ollama_client
            elif self.client_factory is not None:
                try:
                    client = self.client_factory()
                except Exception:                      # noqa: BLE001
                    client = None
        try:
            result = adapter.advisor_reply(
                campaign_id, question, path=self.db_path, client=client,
                model=self.settings.text_model, use_model=use_model, keep_loaded=False)
        except ValueError as exc:
            raise ApiError(404, str(exc))
        result["advisoryOnly"] = True
        return result

    # ----------------------------------------------------------------- records

    def dossier(self, row, kind: str, name: str) -> dict:
        campaign_id = self.campaign_id(row)
        cached = self.hub.analysis(campaign_id)
        briefing = None
        if cached and isinstance(cached.get("data"), dict):
            briefing = cached["data"].get("briefing")
        result = adapter.dossier(campaign_id, kind, name, path=self.db_path,
                                 briefing=briefing)
        if result is None:
            raise ApiError(404, f"No {kind} record named '{name}' was found.")
        return result

    # ------------------------------------------------------------------ import

    def import_campaign(self, uid: str, payload: dict) -> dict:
        uid = str(uid or "").strip()
        if not uid:
            raise ApiError(400, "A campaign id is required.")
        doc = payload
        if not isinstance(doc, dict):
            raise ApiError(400, "Not a War Cabinet export.")
        for key in ("schemaVersion", "schema"):
            value = adapter.number(doc.get(key))
            if value is not None and int(value) > 1:
                raise ApiError(400, "This campaign file was written by a newer version of "
                                    f"War Cabinet (schema {int(value)}) and cannot be read.")
        if isinstance(doc.get("campaign"), dict):
            incoming = dict(doc["campaign"])
            incoming_id = str(incoming.get("id") or "").strip()
            if incoming_id and incoming_id != uid:
                raise ApiError(400, "The file belongs to a different campaign. Open that "
                                    "round first, or import it from the round picker.")
            incoming["id"] = uid
            doc = {"schemaVersion": 1, "campaign": incoming,
                   "orders": doc.get("orders") if isinstance(doc.get("orders"), list) else []}
        elif isinstance(doc.get("campaigns"), list):
            campaigns_in = [item for item in doc["campaigns"] if isinstance(item, dict)]
            matched = next((item for item in campaigns_in
                            if str(item.get("id") or "") == uid), None)
            if matched is None and len(campaigns_in) == 1:
                matched = dict(campaigns_in[0])
                matched["id"] = uid
            if matched is None:
                raise ApiError(404, "The file does not contain this campaign.")
            orders_map = doc.get("orders") if isinstance(doc.get("orders"), dict) else {}
            orders_in = orders_map.get(uid) or orders_map.get(matched.get("id")) or []
            doc = {"schemaVersion": 1, "campaign": matched,
                   "orders": orders_in if isinstance(orders_in, list) else []}
        elif "name" in doc and ("provinces" in doc or "nation" in doc):
            incoming = dict(doc)
            incoming_id = str(incoming.get("id") or "").strip()
            if incoming_id and incoming_id != uid:
                raise ApiError(400, "The file belongs to a different campaign. Open that "
                                    "round first, or import it from the round picker.")
            incoming["id"] = uid
            doc = {"schemaVersion": 1, "campaign": incoming, "orders": []}
        else:
            raise ApiError(400, "Not a War Cabinet export.")
        try:
            totals = adapter.import_document(doc, path=self.db_path)
        except ValueError as exc:
            raise ApiError(400, str(exc))
        row = db.campaign_by_uid(uid, path=self.db_path)
        if row is None:
            raise ApiError(400, "The file does not contain a campaign that could be imported.")
        campaign_id = int(row["id"])
        self.publish(campaign_id, "import")
        return {"imported": totals,
                "campaign": adapter.campaign_summary(row, path=self.db_path)}

    # --------------------------------------------------------------- workspace

    def windows(self) -> dict:
        return {"windows": self.workspace.list_windows(),
                "selected": self.workspace.selection(),
                "live": self.live.status()}

    def workspace_select(self, payload: dict) -> dict:
        handle = payload.get("handle")
        auto = bool(payload.get("auto"))
        if handle is None and not auto:
            raise ApiError(400, "A window handle or auto is required.")
        try:
            selection = self.workspace.select(handle=handle, auto=auto)
        except ValueError as exc:
            message = str(exc)
            status = 404 if "not found" in message.lower() else 400
            raise ApiError(status, message)
        if selection is None:
            return {"selected": False, "window": None,
                    "workspace": self.workspace.status(), "live": self.live.status()}
        return {"selected": True, "window": selection["window"],
                "workspace": self.workspace.status(), "live": self.live.status()}

    def workspace_detect(self) -> dict:
        try:
            selection = self.workspace.auto_detect()
        except ValueError as exc:
            raise ApiError(400, str(exc))
        if selection is None:
            return {"detected": False, "window": None,
                    "workspace": self.workspace.status(), "live": self.live.status()}
        return {"detected": True, "window": selection["window"],
                "workspace": self.workspace.status(), "live": self.live.status()}

    def workspace_launch(self, payload: dict) -> dict:
        browser = payload.get("browser")
        if browser is not None:
            name = str(browser).strip().lower()
            if name not in BROWSER_IDS:
                raise ApiError(400, "Unknown browser. Use chrome, edge or steam.")
            browser = name
        result = self.workspace.launch(browser)
        result["workspace"] = self.workspace.status()
        result["live"] = self.live.status()
        return result

    def workspace_status(self) -> dict:
        data = self.workspace.status()
        data["capture"] = "client area"
        data["layoutAvailable"] = os.name == "nt" or self.workspace.work_area_fn is not None
        data["live"] = self.live.status()
        return data

    def workspace_layout(self, payload: dict) -> dict:
        width = payload.get("sidebarWidth", payload.get("sidebar_width"))
        if width is not None:
            width = int(_number(width, 460, 320, 1200))
        return self.workspace.layout(sidebar_width=width, apply=bool(payload.get("apply")))

    # --------------------------------------------------------------- LiveRecon

    def liverecon_start(self, payload: dict) -> dict:
        uid = str(payload.get("campaign") or "").strip()
        if uid:
            row = self.campaign_row(uid)
        else:
            row = self._auto_live_campaign()
            if row is None:
                raise ApiError(400, "A campaign is required.")
        handle = payload.get("window")
        if handle is not None:
            try:
                handle = int(handle)
            except (TypeError, ValueError):
                raise ApiError(400, "The window handle is not a number.")
            try:
                self.workspace.select(handle=handle)
            except ValueError as exc:
                message = str(exc)
                raise ApiError(404 if "not found" in message.lower() else 400, message)
        window = self.workspace.window
        if window is None:
            try:
                self.workspace.auto_detect()
            except ValueError as exc:
                raise ApiError(409, str(exc))
            window = self.workspace.window
        if window is None:
            raise ApiError(409, "No Call of War window was found. Open the game window, "
                                "or choose it from the window list.")
        result = self.live.start(row, window=window, params=payload, replace=True)
        return {"live": result, "workspace": self.workspace.status()}

    def liverecon_status(self) -> dict:
        return {"live": self.live.status(), "workspace": self.workspace.status()}

    # --------------------------------------------------------- collection workflow

    def _collection_snapshot(self, campaign_id: int) -> dict:
        cid = int(campaign_id)
        analysis = self.hub.analysis(cid)
        cycle_data = None
        if isinstance(analysis, dict) and isinstance(analysis.get("data"), dict):
            cycle_data = analysis["data"].get("cycle")
        return collection.snapshot(cid, path=self.db_path,
                                   briefing=self._cached_briefing(cid, max_age=3600),
                                   cycle=cycle_data)

    def _ensure_live_for_collection(self, row) -> str:
        cid = int(row["id"])
        if self.live.running and self.live.campaign_id == cid:
            return ""
        window = self.workspace.window
        if window is None:
            try:
                self.workspace.auto_detect()
            except ValueError as exc:
                return str(exc)
            window = self.workspace.window
        if window is None:
            return ("No Call of War window is selected. Open the game, or detect or "
                    "choose the window, then LiveRecon can read the panels you open.")
        try:
            self.live.start(row, window=window, params={"replace": True})
        except ApiError as exc:
            return exc.message
        except Exception as exc:                       # noqa: BLE001
            return f"{type(exc).__name__}: {exc}"
        return ""

    def collection_status(self, row) -> dict:
        return self._collection_snapshot(self.campaign_id(row))

    def collection_start(self, row, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        mode = "quick" if str((payload or {}).get("mode") or "").strip().lower() == "quick" \
            else "full"
        with self._collection_lock:
            snapshot = collection.start_session(campaign_id, mode=mode, path=self.db_path)
            self.publish(campaign_id, "collection_started",
                         detail={"mode": mode, "session": snapshot.get("session"),
                                 "progress": snapshot.get("progress")})
        warning = self._ensure_live_for_collection(row)
        try:
            self._collection_tick(campaign_id)
        except Exception:                              # noqa: BLE001 - status still returns
            pass
        snapshot = self.collection_status(row)
        if warning:
            snapshot["warning"] = warning
        return snapshot

    def collection_action(self, row, action: str) -> dict:
        campaign_id = self.campaign_id(row)
        act = str(action or "").strip().lower()
        with self._collection_lock:
            snapshot = collection.set_state(campaign_id, act, path=self.db_path)
            self.publish(campaign_id, "collection_" + act,
                         detail={"state": snapshot.get("state"),
                                 "progress": snapshot.get("progress")})
        warning = ""
        if act == "resume":
            warning = self._ensure_live_for_collection(row)
            try:
                self._collection_tick(campaign_id)
            except Exception:                          # noqa: BLE001
                pass
            snapshot = self.collection_status(row)
        if warning:
            snapshot["warning"] = warning
        return snapshot

    def collection_missing(self, row) -> dict:
        data = self.collection_status(row)
        return {
            "generatedAt": data.get("generatedAt"),
            "session": data.get("state"),
            "mode": data.get("mode"),
            "progress": data.get("progress"),
            "missing": data.get("missing") or [],
            "missingCount": data.get("missingCount", 0),
            "guidance": data.get("guidance"),
            "estimatedSeconds": data.get("estimatedSeconds"),
            "estimatedLabel": data.get("estimatedLabel"),
            "advisoryOnly": True, "passiveOnly": True,
        }

    def cabinet_analyze(self, row, payload: dict) -> dict:
        campaign_id = self.campaign_id(row)
        kinds = (payload or {}).get("kinds")
        if not isinstance(kinds, list) or not kinds:
            kinds = ["cabinet_analysis", "collection"]
        kinds = [str(kind) for kind in kinds][:8]
        status = self.analysis_service.request(campaign_id, kinds)
        return {"accepted": True, "analysis": status}

    def cabinet_analysis(self, row) -> dict:
        return {"analysis": self.analysis_service.status(self.campaign_id(row))}

    # ------------------------------------------------------------------ events

    def events_view(self, since: int = 0, uid: str | None = None,
                    wait: float = 0.0) -> dict:
        cid = None
        row = None
        if uid:
            row = db.campaign_by_uid(str(uid), path=self.db_path)
            if row is None:
                raise ApiError(404, "Campaign not found.")
            cid = int(row["id"])
        timeout = _number(wait, 0.0, 0.0, 25.0)
        changes = self.hub.wait_since(int(since), campaign_id=cid, timeout=timeout)
        out_events = []
        for event in changes.get("events") or []:
            item = {"revision": event["revision"], "kind": event["kind"],
                    "at": event["time"]}
            if event.get("detail") is not None:
                item["detail"] = event["detail"]
            if cid is None:
                campaign_row = db.get_campaign(int(event["campaign_id"]), path=self.db_path)
                item["campaign"] = (adapter.campaign_uid(int(event["campaign_id"]),
                                                          path=self.db_path)
                                    if campaign_row is not None else None)
            out_events.append(item)
        result = {"revision": changes.get("revision", int(since)),
                  "events": out_events,
                  "briefing": None,
                  "analysisPending": bool(cid is not None and self.hub.is_pending(cid))}
        if cid is not None:
            analysis = self.hub.analysis(cid)
            if analysis and int(analysis.get("revision") or 0) > int(since):
                data = analysis.get("data") if isinstance(analysis.get("data"), dict) else {}
                result["briefing"] = data.get("briefing")
                result["cycle"] = data.get("cycle")
                result["analysisAt"] = analysis.get("analysed_at")
                result["analysisRevision"] = analysis.get("revision")
                result["analysisKinds"] = analysis.get("kinds") or []
                if analysis.get("error"):
                    result["analysisError"] = analysis["error"]
        return result


# -------------------------------------------------------------------- server

class ApiHandler(BaseHTTPRequestHandler):
    server_version = "LWC-API/" + API_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):                 # keep stdout clean (one JSON line)
        return

    # ------------------------------------------------------------- HTTP verbs

    def do_OPTIONS(self):
        self._cors_only = True
        self._send(204, None)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    # --------------------------------------------------------------- helpers

    def _cors_headers(self):
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS:
            return [("Access-Control-Allow-Origin", origin),
                    ("Access-Control-Allow-Headers", "X-LWC-Token, Content-Type"),
                    ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                    ("Access-Control-Max-Age", "600"),
                    ("Vary", "Origin")]
        if getattr(self, "_cors_only", False):
            return [("Access-Control-Allow-Origin", ALLOWED_ORIGINS[0]),
                    ("Access-Control-Allow-Headers", "X-LWC-Token, Content-Type"),
                    ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                    ("Access-Control-Max-Age", "600")]
        return []

    def _send(self, status: int, payload):
        self._last_status = int(status)
        if payload is None:
            body = b""
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in self._cors_headers():
            self.send_header(name, value)
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length.")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ApiError(413, "The request body is too large.")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "The request body is not valid JSON.")
        if not isinstance(value, dict):
            raise ApiError(400, "The request body must be a JSON object.")
        return value

    def _authorised(self) -> bool:
        token = self.headers.get("X-LWC-Token", "")
        expected = str(getattr(self.server, "api_token", ""))
        if not token or not expected:
            return False
        return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))

    def _dispatch(self, method: str):
        started = time.perf_counter()
        self._last_status = 0
        state: ApiState = self.server.api_state
        try:
            if not self._authorised():
                raise ApiError(403, "Missing or invalid X-LWC-Token.")
            payload = self._body() if method == "POST" else {}
            parts = urlsplit(self.path)
            segments = [unquote(part) for part in parts.path.strip("/").split("/") if part]
            query = {}
            for pair in parts.query.split("&"):
                if "=" in pair:
                    key, value = pair.split("=", 1)
                    query[unquote(key.replace("+", " "))] = unquote(value.replace("+", " "))
                elif pair:
                    query[unquote(pair)] = ""
            if segments == ["health"] and method == "GET":
                self._send(200, state.health())
                return
            if not segments or segments[0] != "v1":
                raise ApiError(404, "Not found.")
            tail = segments[1:]
            if tail == ["campaigns"]:
                if method == "GET":
                    self._send(200, state.list_campaigns())
                elif method == "POST":
                    self._send(201, state.create_campaign(payload))
                else:
                    raise ApiError(405, "Method not allowed.")
                return
            if tail and tail[0] == "windows" and len(tail) == 1:
                if method != "GET":
                    raise ApiError(405, "Method not allowed.")
                self._send(200, state.windows())
                return
            if tail and tail[0] == "events" and len(tail) == 1:
                if method != "GET":
                    raise ApiError(405, "Method not allowed.")
                since = query.get("since", "0")
                try:
                    since_value = int(float(since or 0))
                except ValueError:
                    raise ApiError(400, "since must be a number.")
                uid = query.get("campaign") or None
                wait = query.get("wait", "0")
                result = state.events_view(since_value, uid=uid, wait=wait)
                self._send(200, result)
                return
            if tail and tail[0] == "workspace":
                if len(tail) == 2 and method == "GET" and tail[1] == "status":
                    self._send(200, state.workspace_status())
                    return
                if len(tail) == 2 and method == "POST":
                    if tail[1] == "launch":
                        self._send(200, state.workspace_launch(payload))
                        return
                    if tail[1] == "select":
                        self._send(200, state.workspace_select(payload))
                        return
                    if tail[1] == "detect":
                        self._send(200, state.workspace_detect())
                        return
                    if tail[1] == "layout":
                        self._send(200, state.workspace_layout(payload))
                        return
                raise ApiError(404, "Not found.")
            if tail and tail[0] == "liverecon":
                if len(tail) == 2 and method == "GET" and tail[1] == "status":
                    self._send(200, state.liverecon_status())
                    return
                if len(tail) == 2 and method == "POST":
                    if tail[1] == "start":
                        self._send(200, state.liverecon_start(payload))
                        return
                    if tail[1] == "pause":
                        self._send(200, {"live": state.live.pause()})
                        return
                    if tail[1] == "resume":
                        self._send(200, {"live": state.live.resume()})
                        return
                    if tail[1] == "stop":
                        self._send(200, {"live": state.live.stop()})
                        return
                raise ApiError(404, "Not found.")
            if tail and tail[0] == "campaigns" and len(tail) >= 2:
                uid = tail[1]
                rest = tail[2:]
                if not rest and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, {"campaign": adapter.campaign_summary(row,
                                                                           path=state.db_path)})
                    return
                if rest == ["snapshot"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.snapshot(row))
                    return
                if rest == ["briefing"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.briefing(row, query.get("level", "medium")))
                    return
                if rest == ["cycle"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.cycle_report(row))
                    return
                if rest == ["diagnostics"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.diagnostics(row))
                    return
                if rest == ["collection"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.collection_status(row))
                    return
                if rest == ["collection", "missing"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.collection_missing(row))
                    return
                if len(rest) == 2 and rest[0] == "collection" and method == "POST":
                    row = state.campaign_row(uid)
                    if rest[1] == "start":
                        self._send(200, state.collection_start(row, payload))
                        return
                    if rest[1] in ("pause", "resume", "cancel"):
                        self._send(200, state.collection_action(row, rest[1]))
                        return
                    raise ApiError(404, "Not found.")
                if rest == ["cabinet", "analyze"] and method == "POST":
                    row = state.campaign_row(uid)
                    self._send(202, state.cabinet_analyze(row, payload))
                    return
                if rest == ["cabinet", "analysis"] and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.cabinet_analysis(row))
                    return
                if rest == ["clock"]:
                    row = state.campaign_row(uid)
                    if method == "GET":
                        self._send(200, state.clock(row))
                        return
                    if method == "POST":
                        self._send(200, state.set_clock(row, payload))
                        return
                    raise ApiError(405, "Method not allowed.")
                if rest == ["import"] and method == "POST":
                    self._send(200, state.import_campaign(uid, payload))
                    return
                if rest == ["intel"] and method == "GET":
                    row = state.campaign_row(uid)
                    include_stale = str(query.get("stale", "0")) in ("1", "true", "yes")
                    self._send(200, state.intel_list(row, include_stale=include_stale))
                    return
                if rest == ["intel", "text"] and method == "POST":
                    row = state.campaign_row(uid)
                    self._send(200, state.intel_text(row, payload))
                    return
                if len(rest) == 3 and rest[0] == "intel" and rest[2] == "confirm" \
                        and method == "POST":
                    row = state.campaign_row(uid)
                    try:
                        record_id = int(rest[1])
                    except ValueError:
                        raise ApiError(400, "The record id is not a number.")
                    self._send(200, state.intel_review(row, record_id, payload))
                    return
                if len(rest) == 3 and rest[0] == "intel" and rest[2] in (
                        "correct", "edit", "retire", "dispute") and method == "POST":
                    row = state.campaign_row(uid)
                    try:
                        record_id = int(rest[1])
                    except ValueError:
                        raise ApiError(400, "The record id is not a number.")
                    body = dict(payload)
                    if rest[2] == "correct":
                        body.setdefault("action", "correct")
                    elif rest[2] == "retire":
                        body.setdefault("action", "retire")
                    elif rest[2] == "dispute":
                        body.setdefault("action", "dispute")
                    else:
                        body.setdefault("action", "correct")
                    self._send(200, state.intel_review(row, record_id, body))
                    return
                if len(rest) == 3 and rest[0] == "conflicts" and rest[2] == "resolve" \
                        and method == "POST":
                    row = state.campaign_row(uid)
                    try:
                        conflict_id = int(rest[1])
                    except ValueError:
                        raise ApiError(400, "The conflict id is not a number.")
                    self._send(200, state.conflict_resolve(row, conflict_id, payload))
                    return
                if rest == ["advisor", "chat"] and method == "POST":
                    row = state.campaign_row(uid)
                    self._send(200, state.chat(row, payload))
                    return
                if rest == ["orders"]:
                    row = state.campaign_row(uid)
                    if method == "GET":
                        self._send(200, state.orders_list(row))
                        return
                    if method == "POST":
                        self._send(201, state.order_create(row, payload))
                        return
                    raise ApiError(405, "Method not allowed.")
                if len(rest) == 3 and rest[0] == "orders" and rest[2] == "decision" \
                        and method == "POST":
                    row = state.campaign_row(uid)
                    self._send(200, state.order_decision(row, rest[1], payload))
                    return
                if len(rest) == 2 and rest[0] == "records" and rest[1] == "player" \
                        and method == "GET":
                    row = state.campaign_row(uid)
                    self._send(200, state.dossier(row, "player",
                                                  str(row["nation"] or row["name"] or "player")))
                    return
                if len(rest) == 3 and rest[0] == "records" and method == "GET":
                    row = state.campaign_row(uid)
                    kind = rest[1].strip().lower()
                    if kind not in ("province", "army", "player"):
                        raise ApiError(400, "Unknown record kind. Use province, army or player.")
                    self._send(200, state.dossier(row, kind, rest[2]))
                    return
            raise ApiError(404, "Not found.")
        except ApiError as exc:
            self._send(exc.status, {"ok": False, "error": exc.message})
        except Exception as exc:                       # noqa: BLE001 - report, never leak token
            traceback.print_exc(file=sys.stderr)
            self._send(500, {"ok": False, "error": f"Internal error: {type(exc).__name__}: {exc}"})
        finally:
            try:
                path = urlsplit(self.path).path if getattr(self, "path", None) else ""
            except Exception:                          # noqa: BLE001
                path = ""
            try:
                state.record_api(method, path, getattr(self, "_last_status", 0),
                                 time.perf_counter() - started)
            except Exception:                          # noqa: BLE001 - timing never breaks replies
                pass


class ApiServer:
    """The loopback HTTP server. The token is generated per launch."""

    def __init__(self, state: ApiState, token: str | None = None, port: int = 0,
                 host: str = "127.0.0.1"):
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("The API binds to loopback only.")
        self.state = state
        self.token = token or secrets.token_urlsafe(32)
        state.prepare()
        self.httpd = ThreadingHTTPServer((host, int(port)), ApiHandler)
        self.httpd.daemon_threads = True
        self.httpd.api_state = state
        self.httpd.api_token = self.token
        self.host = host
        self.port = int(self.httpd.server_address[1])
        self._thread: threading.Thread | None = None
        self._serving = False

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def announcement(self) -> dict:
        return {"port": self.port, "token": self.token, "host": self.host,
                "pid": os.getpid(), "version": __version__, "apiVersion": API_VERSION}

    def serve_forever(self) -> None:
        self._serving = True
        try:
            self.httpd.serve_forever(poll_interval=0.2)
        finally:
            self._serving = False

    def start_background(self) -> "ApiServer":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._thread = threading.Thread(target=self.serve_forever, name="lwc-api", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:                              # noqa: BLE001
            pass
        try:
            self.httpd.server_close()
        except Exception:                              # noqa: BLE001
            pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.state.close()


# ------------------------------------------------------------------ entrypoint

def build_state(args, settings: Settings, data_dir: str | None) -> ApiState:
    state = ApiState(
        db_path=(Path(data_dir) / "cabinet.db") if data_dir else None,
        settings=settings,
        watch_windows=bool(args.watch_windows),
        watch_interval=float(args.watch_interval),
        auto_start_live=not bool(args.no_auto_live),
    )
    if not args.no_model:
        def make_client():
            from .ollama import Ollama
            return Ollama(settings.ollama_url, timeout=90)
        state.client_factory = make_client
    return state


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="lwc.api",
        description="Local loopback API for the War Cabinet Python backend.")
    parser.add_argument("--data-dir", default=os.environ.get("LWC_DATA_DIR") or "",
                        help="Folder holding cabinet.db (default: the LocalWarCabinet data folder).")
    parser.add_argument("--port", type=int, default=0, help="Loopback port (0 chooses a free one).")
    parser.add_argument("--campaign", type=int, default=None,
                        help="Campaign id to observe automatically when the game window appears.")
    parser.add_argument("--watch-windows", dest="watch_windows", action="store_true",
                        default=True, help="Detect the Call of War window in the background.")
    parser.add_argument("--no-watch-windows", dest="watch_windows", action="store_false")
    parser.add_argument("--watch-interval", type=float, default=5.0)
    parser.add_argument("--no-auto-live", action="store_true",
                        help="Do not start LiveRecon automatically when the window is selected.")
    parser.add_argument("--no-model", action="store_true",
                        help="Never call the local text model from advisor chat.")
    args = parser.parse_args(argv)
    data_dir = args.data_dir.strip()
    if data_dir:
        os.environ["LWC_DATA_DIR"] = data_dir
    settings = Settings.load()
    if args.campaign is not None:
        settings.active_campaign_id = int(args.campaign)
    state = build_state(args, settings, data_dir or None)
    try:
        server = ApiServer(state, port=args.port)
    except OSError as exc:
        state.close()
        print(json.dumps({"error": f"The loopback port could not be opened: {exc}"}),
              flush=True)
        return 1
    print(json.dumps(server.announcement()), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
