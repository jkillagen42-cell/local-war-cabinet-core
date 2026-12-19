"""Live strategic reconnaissance: passive capture, one worker, provisional facts.

The live loop extends the existing Recorder:

    Recorder (capture thread, cheap)
        -> dHash duplicate reject (existing)
        -> changed frame saved to recordings/<session>/
        -> LatestQueue (size 1: a newer frame replaces an older waiting frame)
    LiveRecon worker (one thread, CPU only)
        -> settle wait: read only after the view is quiet
        -> collect.read_screen (panel-first OCR, no model call)
        -> collect.records_from (supported screens only)
        -> intel.add_live (provisional records, conflicts, provenance)
        -> intel.log_screen (every screen, including unsupported ones)

No model is loaded or called here. The vision model stays manual.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from . import (capture, classify, collect, db, economy, geography, intel, mapvis, military,
               ocr, panel, paths, retention)
from .recorder import Recorder


class LatestQueue:
    """Bounded latest-only queue. A new frame replaces a waiting frame."""

    def __init__(self):
        self._cond = threading.Condition()
        self._item = None
        self._closed = False
        self.put_count = 0
        self.dropped = 0

    @property
    def depth(self) -> int:
        with self._cond:
            return 1 if self._item is not None else 0

    def put(self, item) -> None:
        with self._cond:
            if self._closed:
                return
            if self._item is not None:
                self.dropped += 1
            self._item = item
            self.put_count += 1
            self._cond.notify_all()

    def clear(self) -> None:
        with self._cond:
            if self._item is not None:
                self.dropped += 1
            self._item = None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def take_settled(self, settle_seconds: float, stop_event: threading.Event | None = None):
        """Wait for a frame, then wait until no newer frame arrives for settle_seconds.

        If a newer frame arrives during the wait, the older frame is dropped and
        the wait restarts with the newer frame. Returns None when closed or stopped.
        """
        with self._cond:
            while self._item is None:
                if self._closed or (stop_event is not None and stop_event.is_set()):
                    return None
                self._cond.wait(0.05)
            while True:
                item = self._item
                self._item = None
                deadline = time.monotonic() + max(0.0, float(settle_seconds))
                superseded = False
                while True:
                    if self._closed or (stop_event is not None and stop_event.is_set()):
                        return None
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(min(remaining, 0.05))
                    if self._item is not None:
                        superseded = True
                        self.dropped += 1
                        break
                if not superseded:
                    return item


class LiveRecon:
    """One capture thread plus one analysis worker for live observation."""

    def __init__(self, campaign_id: int, window=None, root: Path | str | None = None,
                 interval: float = 1.0, settle_seconds: float = 1.2,
                 min_confidence: float = 0.65, auto_pause_minimized: bool = True,
                 tesseract_cmd: str = "tesseract", db_path=None, reader=None,
                 recorder_factory=None, is_minimized=None, on_event=None,
                 max_review: int = 50, campaign_owner: str = "",
                 map_recognition: bool = False, roster=None, clock_reader=None):
        self.campaign_id = campaign_id
        self.window = window
        self.root = Path(root) if root else retention.recordings_root()
        self.interval = max(0.4, float(interval))
        self.settle_seconds = max(0.0, float(settle_seconds))
        self.min_confidence = float(min_confidence)
        self.auto_pause_minimized = bool(auto_pause_minimized)
        self.tesseract_cmd = tesseract_cmd
        self.db_path = db_path
        self.reader = reader or collect.read_screen
        self.recorder_factory = recorder_factory or Recorder
        self.is_minimized = is_minimized or capture.is_minimized
        self.on_event = on_event
        self.campaign_owner = campaign_owner
        self.clock_reader = clock_reader
        self._last_clock_check = 0.0
        # Map visual recognition is opt-in so recordings/tests that use the old
        # text-only map rules keep their exact behaviour. The app turns it on for
        # the shared live engine.
        self.map_recognition = bool(map_recognition)
        self.roster = roster
        self._active_roster = None
        # One small bounded cache per engine: unchanged map views and unchanged
        # OCR crops are reused across frames. It is never shared between campaigns.
        self.map_cache = mapvis.MapReadCache() if self.map_recognition else None
        self.queue = LatestQueue()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self.recorder = None
        self.session = ""
        self.user_paused = False
        self._state = "off"
        self._review: deque = deque(maxlen=max(1, int(max_review)))
        self._updates: deque = deque(maxlen=5)
        self._started_at = 0.0
        self._started_iso = ""
        self._window_label = ""
        self._processing = False
        self.stats = self._fresh_stats()
        self.last_screen = "unknown"
        self.last_label = ""
        self.last_observation = ""
        self.last_success = ""
        self.last_success_at: str | None = None
        self.last_read_seconds: float | None = None
        self.last_error = ""
        self.last_summary: dict = {}

    @staticmethod
    def _fresh_stats() -> dict:
        return {"frames_seen": 0, "analyzed": 0, "errors": 0,
                "reader_errors": 0, "unreadable": 0,
                "provisional_added": 0, "matched": 0, "conflicts": 0,
                "skipped_paused": 0, "skipped_minimized": 0,
                "adaptive_backoffs": 0, "map_cache_view_hits": 0,
                "evidence_saved": 0, "evidence_duplicates": 0, "evidence_errors": 0,
                "processing_seconds": 0.0, "processing_max_seconds": 0.0,
                "processing_count": 0,
                "ocr_total_seconds": 0.0, "ocr_max_seconds": 0.0, "ocr_count": 0,
                "queue_wait_total_seconds": 0.0, "queue_wait_max_seconds": 0.0,
                "queue_wait_count": 0,
                "store_total_seconds": 0.0, "store_max_seconds": 0.0, "store_count": 0}

    def _window_label_text(self) -> str:
        window = self.window
        if window is None:
            return ""
        try:
            label = window.label()
            if callable(label):
                label = label()
            return str(label or "")
        except Exception:                        # noqa: BLE001
            return ""

    def _record_processing(self, seconds: float) -> None:
        value = max(0.0, float(seconds))
        with self._lock:
            self.stats["processing_seconds"] = round(
                self.stats.get("processing_seconds", 0.0) + value, 6)
            self.stats["processing_max_seconds"] = round(
                max(self.stats.get("processing_max_seconds", 0.0), value), 6)
            self.stats["processing_count"] = int(self.stats.get("processing_count", 0)) + 1

    def _record_timing(self, prefix: str, seconds: float) -> None:
        value = max(0.0, float(seconds))
        with self._lock:
            self.stats[f"{prefix}_total_seconds"] = round(
                float(self.stats.get(f"{prefix}_total_seconds", 0.0)) + value, 6)
            self.stats[f"{prefix}_max_seconds"] = round(
                max(float(self.stats.get(f"{prefix}_max_seconds", 0.0)), value), 6)
            self.stats[f"{prefix}_count"] = int(self.stats.get(f"{prefix}_count", 0)) + 1

    def _record_ocr(self, seconds: float) -> None:
        self._record_timing("ocr", seconds)

    def _record_queue_wait(self, seconds: float) -> None:
        self._record_timing("queue_wait", seconds)

    def _record_store(self, seconds: float) -> None:
        self._record_timing("store", seconds)

    def _map_fast_path_safe(self, path: str) -> bool:
        """True when no large bright game panel covers the map."""
        try:
            with Image.open(path) as image:
                found = panel.find_panel(image)
            if not found:
                return True
            return float(found.get("fraction", 0.0)) < 0.10
        except Exception:                        # noqa: BLE001
            return False

    # ------------------------------------------------------------------ control

    @property
    def running(self) -> bool:
        worker = self._worker
        return bool(worker is not None and worker.is_alive())

    def start(self, window=None) -> bool:
        with self._lock:
            if self.running:
                return False
            if window is not None:
                self.window = window
            if self.window is None:
                raise ValueError("Select a game window first.")
            self._stop.clear()
            self.queue = LatestQueue()
            self.user_paused = False
            self.stats = self._fresh_stats()
            self._updates.clear()
            self._review.clear()
            self._processing = False
            self._active_roster = None
            self._last_clock_check = 0.0
            self.last_screen = "unknown"
            self.last_label = ""
            self.last_observation = ""
            self.last_success = ""
            self.last_success_at = None
            self.last_read_seconds = None
            self.last_error = ""
            self.last_summary = {}
            self.recorder = self.recorder_factory(
                self.window, self.root, interval=self.interval, on_change=self._on_frame,
                auto_pause_minimized=self.auto_pause_minimized)
            self.session = getattr(self.recorder, "session", "") or time.strftime("%Y%m%d-%H%M%S")
            self._started_at = time.time()
            self._started_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            self._window_label = self._window_label_text()
            self._state = "observing"
            self._worker = threading.Thread(target=self._worker_loop, name="lwc-live-worker",
                                            daemon=True)
            self._worker.start()
            self.recorder.start()
        self._emit({"kind": "started", "session": self.session})
        return True

    def pause(self) -> bool:
        with self._lock:
            if not self.running or self.user_paused:
                return False
            self.user_paused = True
            self._state = "paused"
            if self.recorder is not None:
                self.recorder.pause()
            self.queue.clear()
        self._emit({"kind": "paused"})
        return True

    def resume(self) -> bool:
        with self._lock:
            if not self.running or not self.user_paused:
                return False
            self.user_paused = False
            self._state = "observing"
            if self.recorder is not None:
                if hasattr(self.recorder, "interval"):
                    try:
                        self.recorder.interval = self.interval
                    except Exception:            # noqa: BLE001
                        pass
                self.recorder.resume()
        self._emit({"kind": "resumed"})
        return True

    def stop(self, timeout: float = 6.0) -> dict:
        with self._lock:
            recorder = self.recorder
            worker = self._worker
            if recorder is None and worker is None:
                return dict(self.last_summary)
            in_progress_at_stop = bool(self._processing)
            self._stop.set()
            self.queue.close()
            self.recorder = None
            self._worker = None
        rec_summary: dict = {}
        if recorder is not None:
            try:
                rec_summary = recorder.stop(timeout=timeout)
            except Exception:                    # noqa: BLE001 - stop must always finish
                rec_summary = {}
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=timeout)
        worker_stopped = not (worker is not None and worker.is_alive())
        self._state = "off"
        self.user_paused = False
        stopped_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        processing_total = round(float(self.stats.get("processing_seconds", 0.0)), 6)
        processing_count = int(self.stats.get("processing_count", 0))
        summary = {
            "session": self.session,
            "window": self._window_label,
            "campaign_id": self.campaign_id,
            "started_at": self._started_iso,
            "stopped_at": stopped_at,
            "elapsed": round(time.time() - self._started_at, 1) if self._started_at else 0.0,
            "frames_seen": self.stats["frames_seen"],
            "frames_captured": int(rec_summary.get("captures", self.stats["frames_seen"]) or 0),
            "captures": int(rec_summary.get("captures", self.stats["frames_seen"]) or 0),
            "frames_kept": int(rec_summary.get("kept", 0) or 0),
            "duplicate_frames_skipped": int(rec_summary.get("duplicates", 0) or 0),
            "duplicates": int(rec_summary.get("duplicates", 0) or 0),
            "queue_replaced": int(self.queue.dropped),
            "frames_dropped": int(self.queue.dropped),
            "capture_errors": int(rec_summary.get("failed_captures",
                                                    rec_summary.get("errors", 0)) or 0),
            "inactive_window_skips": int(rec_summary.get("inactive_skips", 0) or 0),
            "analyzed": self.stats["analyzed"],
            "errors": self.stats["errors"],
            "reader_errors": self.stats["reader_errors"],
            "unreadable": self.stats["unreadable"],
            "provisional_added": self.stats["provisional_added"],
            "provisional_records_created": self.stats["provisional_added"],
            "matched": self.stats["matched"],
            "conflicts": self.stats["conflicts"],
            "conflicts_detected": self.stats["conflicts"],
            "processing_seconds_total": processing_total,
            "processing_seconds_max": round(
                float(self.stats.get("processing_max_seconds", 0.0)), 6),
            "processing_seconds_average": (round(processing_total / processing_count, 6)
                                           if processing_count else 0.0),
            "cache_hits": self.stats["map_cache_view_hits"],
            "map_cache_view_hits": self.stats["map_cache_view_hits"],
            "in_progress_at_stop": in_progress_at_stop,
            "worker_stopped": worker_stopped,
            "skipped_paused": self.stats["skipped_paused"],
            "skipped_minimized": self.stats["skipped_minimized"],
            "adaptive_backoffs": self.stats["adaptive_backoffs"],
            "recorder": rec_summary,
        }
        if in_progress_at_stop and not worker_stopped:
            summary["stop_note"] = "analysis was still running when the stop timeout ended"
        report_path = self._write_session_report(summary)
        if report_path:
            summary["report"] = report_path
        self.last_summary = summary
        self._emit({"kind": "stopped", "summary": summary})
        return summary

    def _write_session_report(self, summary: dict) -> str | None:
        """Write concise local diagnostics without screenshot paths or OCR text."""
        try:
            if self.db_path:
                folder = Path(self.db_path).parent / "sessions"
            else:
                folder = paths.user_dir() / "sessions"
            folder.mkdir(parents=True, exist_ok=True)
            session = str(summary.get("session") or time.strftime("%Y%m%d-%H%M%S"))
            safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session)
            path = folder / f"session-{safe}.json"
            keys = ("session", "window", "campaign_id", "started_at", "stopped_at",
                    "elapsed", "frames_captured", "frames_kept", "analyzed",
                    "duplicate_frames_skipped", "queue_replaced", "capture_errors",
                    "inactive_window_skips", "frames_dropped", "reader_errors",
                    "unreadable", "processing_seconds_total", "processing_seconds_max",
                    "processing_seconds_average", "provisional_records_created",
                    "conflicts_detected", "cache_hits", "in_progress_at_stop",
                    "worker_stopped", "stop_note")
            report = {"report_version": 1}
            for key in keys:
                if key in summary:
                    report[key] = summary[key]
            path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
            return str(path)
        except Exception as exc:                 # noqa: BLE001 - report must not stop live
            summary["report_error"] = f"{type(exc).__name__}: {exc}"
            return None

    # -------------------------------------------------------------------- loop

    def _on_frame(self, frame: dict) -> None:
        if self._stop.is_set() or self.user_paused:
            return
        backlog = self.queue.depth > 0
        self.stats["frames_seen"] += 1
        payload = dict(frame)
        payload["_queued_at"] = time.monotonic()
        self.queue.put(payload)
        # While frames are waiting behind the worker (fast scrolling or zooming),
        # capture less often. This limits duplicate frames and disk work. When the
        # queue is empty again, return to the configured interval.
        recorder = self.recorder
        if recorder is not None and hasattr(recorder, "interval"):
            try:
                target = min(5.0, self.interval * 2.0) if backlog else self.interval
                if abs(float(recorder.interval) - target) > 0.01:
                    if target > float(recorder.interval):
                        self.stats["adaptive_backoffs"] += 1
                    recorder.interval = max(0.4, target)
            except Exception:                    # noqa: BLE001
                pass

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            frame = self.queue.take_settled(self.settle_seconds, self._stop)
            if frame is None:
                break
            if self._stop.is_set():
                break
            queued_at = frame.pop("_queued_at", None) if isinstance(frame, dict) else None
            if queued_at is not None:
                try:
                    self._record_queue_wait(time.monotonic() - float(queued_at))
                except (TypeError, ValueError):
                    pass
            # A frame that already passed the settle wait is an analysis in
            # progress. Pause stops new frames but lets this one finish, so its
            # result is not silently discarded.
            if self.auto_pause_minimized and self._is_minimized():
                self.stats["skipped_minimized"] += 1
                continue
            self._processing = True
            try:
                self.process_frame(frame)
            except Exception as exc:             # noqa: BLE001 - one bad frame must not stop live
                self.stats["errors"] += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._emit({"kind": "error", "text": self.last_error})
            finally:
                self._processing = False

    def _is_minimized(self) -> bool:
        try:
            return bool(self.is_minimized(self.window))
        except Exception:                        # noqa: BLE001
            return False

    # --------------------------------------------------------------- one frame

    def _observe_clock(self, item: dict, path: str) -> None:
        """Read day and speed from recognised text, or the top strip occasionally."""
        now = time.monotonic()
        try:
            stored = db.campaign_clock(self.campaign_id, path=self.db_path)
        except Exception:                         # noqa: BLE001 - clock is optional
            stored = {}
        if stored.get("gameDay") is not None and now - self._last_clock_check < 6.0:
            return
        if now - self._last_clock_check < 6.0:
            return
        self._last_clock_check = now
        text = "\n".join(part for part in (str(item.get("text") or ""),
                                           str(item.get("clock_text") or "")) if part)
        parsed = ocr.parse_clock_text(text)
        if (parsed.get("gameDay") is None and parsed.get("gameSpeed") is None
                and self.clock_reader is not None and path):
            try:
                clock_text = str(self.clock_reader(path) or "")
            except Exception:                     # noqa: BLE001 - clock is optional
                clock_text = ""
            if clock_text:
                parsed = ocr.parse_clock_text(clock_text)
        if parsed.get("gameDay") is None and parsed.get("gameSpeed") is None:
            return
        try:
            db.set_campaign_clock(self.campaign_id, game_day=parsed.get("gameDay"),
                                  game_speed=parsed.get("gameSpeed"), path=self.db_path)
        except Exception:                         # noqa: BLE001 - clock is optional
            pass

    def process_frame(self, frame: dict) -> dict:
        """Read one changed frame, store provisional facts, and log the screen."""
        path = str(frame.get("path") or "")
        frame_index = frame.get("index")
        started = time.perf_counter()
        roster = self.roster
        if self.map_recognition and roster is None:
            if self._active_roster is None:
                try:
                    self._active_roster = intel.province_roster(self.campaign_id,
                                                               path=self.db_path)
                except Exception:                # noqa: BLE001 - roster is optional
                    self._active_roster = []
            roster = self._active_roster
        # On a continuing strategic-map view with no large open panel, try the
        # map reader first. This avoids the extra full-frame screen OCR that the
        # old path ran before every map read. If map evidence is missing, the
        # normal panel-first reader still runs.
        pre_visual = None
        if (self.map_recognition
                and (self.reader is collect.read_screen
                     or getattr(self.reader, "lwc_collect_reader", False))
                and self.last_screen == "strategic_map"
                and self._map_fast_path_safe(path)):
            read_started = time.perf_counter()
            try:
                pre = mapvis.read_map(path, tesseract_cmd=self.tesseract_cmd,
                                      roster=roster, cache=self.map_cache,
                                      association_threshold=self.min_confidence)
                if pre.get("labels") or pre.get("counters"):
                    pre_visual = pre
            except Exception:                    # noqa: BLE001 - fall back to reader
                pre_visual = None
            finally:
                self._record_ocr(time.perf_counter() - read_started)
        if pre_visual is not None:
            item = {
                "path": path, "text": "", "ok": True, "error": None,
                "screen": "strategic_map", "label": classify.label_for("strategic_map"),
                "confidence": 0.7,
                "classification": {"screen": "strategic_map",
                                   "label": classify.label_for("strategic_map"),
                                   "confidence": 0.7,
                                   "reason": "map visual evidence on a continuing map view"},
                "reader": "map visual OCR",
            }
        else:
            read_started = time.perf_counter()
            try:
                try:
                    item = self.reader(path, self.tesseract_cmd)
                except Exception as exc:             # noqa: BLE001 - reader failure is data
                    duration = time.perf_counter() - started
                    elapsed = round(duration, 2)
                    self._record_processing(duration)
                    self.stats["errors"] += 1
                    self.stats["reader_errors"] += 1
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    self.last_screen = "unknown"
                    self.last_label = "Unknown"
                    self.last_read_seconds = elapsed
                    self.last_observation = f"Reader error: {self.last_error}"
                    self._log("unknown", "error", "none", elapsed, path, frame_index,
                              f"reader error: {self.last_error}")
                    self._add_review({"screen": "unknown", "label": "Unknown",
                                      "reason": f"Reader error: {self.last_error}",
                                      "path": path, "frame": frame_index, "at": time.time()})
                    self._emit({"kind": "observation", "screen": "unknown", "status": "error",
                                "text": self.last_observation, "seconds": elapsed})
                    return {"screen": "unknown", "status": "error", "records": 0, "added": 0,
                            "matched": 0, "conflicts": 0, "seconds": elapsed}
            finally:
                self._record_ocr(time.perf_counter() - read_started)

        screen = item.get("screen") or "unknown"
        label = item.get("label") or classify.label_for(screen)
        item["session"] = self.session
        item["frame"] = frame_index
        reader = item.get("reader") or "none"
        self._observe_clock(item, path)
        # A zoomed-in map often has too little text for the classifier. If no
        # panel was found, try the cheap map reader and accept the frame as a
        # strategic map only when it really finds map evidence.
        map_candidate = self.map_recognition and (
            screen in ("strategic_map", "victory_points") or screen == "unknown")
        if map_candidate:
            try:
                visual = pre_visual
                if visual is None:
                    visual_started = time.perf_counter()
                    try:
                        visual = mapvis.read_map(path, tesseract_cmd=self.tesseract_cmd,
                                                 roster=roster, cache=self.map_cache,
                                                 association_threshold=self.min_confidence)
                    finally:
                        self._record_ocr(time.perf_counter() - visual_started)
                if (visual.get("cache") or {}).get("view_hit"):
                    self.stats["map_cache_view_hits"] += 1
                map_evidence = bool(visual.get("labels") or visual.get("counters"))
                if map_evidence and screen not in ("strategic_map", "victory_points"):
                    screen = "strategic_map"
                    label = classify.label_for(screen)
                    item["screen"] = screen
                    item["label"] = label
                    item["classification"] = {"screen": screen, "label": label,
                                              "confidence": 0.7, "reason":
                                              "map visual evidence found in a no-panel frame"}
                if map_evidence or screen in ("strategic_map", "victory_points"):
                    item["map_visual"] = visual
                    records = mapvis.map_records(visual, source=path, screen=screen)
                    reader = "map visual OCR"
                    item["note"] = (f"map visual: {len(visual.get('labels', []))} label(s), "
                                    f"{len(visual.get('counters', []))} counter(s), "
                                    f"{len(visual.get('rejected_counters', []))} uncertain counter(s) rejected")
                else:
                    records = collect.records_from(item, campaign_owner=self.campaign_owner)
            except Exception as exc:             # noqa: BLE001 - map read must not stop live
                reader = item.get("reader") or "none"
                item["map_visual_error"] = f"{type(exc).__name__}: {exc}"
                records = collect.records_from(item, campaign_owner=self.campaign_owner)
        else:
            records = collect.records_from(item, campaign_owner=self.campaign_owner)
        duration = time.perf_counter() - started
        elapsed = round(duration, 2)
        self._record_processing(duration)
        self.last_screen = screen
        self.last_label = label
        self.last_read_seconds = elapsed
        observed_at = db.now_iso()
        visual_info = item.get("map_visual") or {}
        provenance = {
            "session": self.session,
            "frame": frame_index,
            "frame_at": frame.get("at"),
            "observed_at": observed_at,
            "screenshot": path,
            "reader": reader,
            "screen": screen,
            "panel_box": (item.get("panel") or {}).get("box"),
            "panel_title": (item.get("panel") or {}).get("title"),
            "reader_confidence": item.get("confidence"),
            "change_box": frame.get("change_box"),
            "method": "ocr",
            "map_visual": ({"viewport": visual_info.get("viewport", {}).get("box"),
                            "zoom": (visual_info.get("zoom") or {}).get("bucket"),
                            "seconds": visual_info.get("seconds"),
                            "timings": visual_info.get("timings"),
                            "cache": visual_info.get("cache"),
                            "rejected_counters": len(visual_info.get("rejected_counters", [])),
                            "rejected_labels": len(visual_info.get("rejected_labels", [])),
                            "rejected_label_details": [
                                {"raw": item.get("raw"), "box": item.get("box"),
                                 "reason": item.get("reason")}
                                for item in visual_info.get("rejected_labels", [])[:20]]}
                           if visual_info else None),
        }

        high: list[dict] = []
        low: list[dict] = []
        for record in records:
            record = dict(record)
            record.setdefault("source", path)
            record["method"] = reader
            record["provenance"] = provenance
            record["status"] = intel.STATUS_PROVISIONAL
            record["confirmed"] = 0
            confidence = float(record.get("confidence", 0.5) or 0.5)
            (high if confidence >= self.min_confidence else low).append(record)

        store_started = time.perf_counter()
        added = matched = conflicts = 0
        if high:
            result = intel.add_live(self.campaign_id, high, session=self.session, source=path,
                                    method=reader, provenance=provenance, path=self.db_path)
            added = result["added"]
            matched = result["matched"]
            conflicts = result["conflicts"]
            self.stats["provisional_added"] += added
            self.stats["matched"] += matched
            self.stats["conflicts"] += conflicts
            if added:
                try:
                    geography.sync_from_intel(self.campaign_id, path=self.db_path)
                except Exception:             # noqa: BLE001 - geography must not stop live
                    pass

        # Military memory: detailed army list rows and map counters, kept in
        # their own campaign tables. Failures here never stop live observation.
        military_result = None
        try:
            if screen == "army_info" and item.get("army_rows"):
                military_result = military.record_army_rows(
                    self.campaign_id, item["army_rows"], observed_at=observed_at,
                    source=path, screen=screen, path=self.db_path, provenance=provenance,
                    default_side="friendly", side_basis="Own ARMIES panel")
            elif screen == "army_info" and item.get("army_detail"):
                detail = dict(item["army_detail"])
                detail.setdefault("source_kind", "army_detail")
                military_result = military.record_army_observation(
                    self.campaign_id, detail, observed_at=observed_at,
                    source=path, screen=screen, path=self.db_path, provenance=provenance)
            if visual_info:
                counter_result = military.record_map_counters(
                    self.campaign_id, visual_info.get("counters") or [],
                    observed_at=observed_at, source=path, screen=screen,
                    path=self.db_path, provenance=provenance)
                if military_result is None:
                    military_result = counter_result
                else:
                    for key in ("seen", "added", "updated", "unchanged", "conflicts"):
                        military_result[key] = (military_result.get(key, 0)
                                                + counter_result.get(key, 0))
        except Exception as exc:             # noqa: BLE001 - memory must not stop live
            item["military_error"] = f"{type(exc).__name__}: {exc}"

        # Persistent geographic memory: map labels, relative layout, counter
        # sightings and Province Administration rows. Failures never stop live.
        geography_result = None
        try:
            if visual_info:
                geography_result = geography.observe_map(
                    self.campaign_id, visual_info, observed_at=observed_at,
                    source=path, screen=screen, path=self.db_path, provenance=provenance)
            if screen == "province_admin" and item.get("province_rows"):
                geography.record_province_panel(
                    self.campaign_id, item.get("province_rows") or [],
                    owner=self.campaign_owner, source=path, observed_at=observed_at,
                    path=self.db_path)
            if geography_result is not None:
                item["geography"] = geography_result
        except Exception as exc:             # noqa: BLE001 - geography must not stop live
            item["geography_error"] = f"{type(exc).__name__}: {exc}"

        # Persistent economic memory: verified resource identities from the map top
        # bar and explicit labels/queues/market rows from panel screens. Failures
        # never stop live observation. Live screen status semantics are unchanged.
        economy_result = None
        try:
            if visual_info:
                economy_result = economy.observe_map(
                    self.campaign_id, visual_info, screen=screen, observed_at=observed_at,
                    source=path, path=self.db_path, provenance=provenance)
            if screen in ("resource_overview", "construction", "research",
                          "military_production", "stock_market", "province_admin"):
                item_econ = economy.observe_item(
                    self.campaign_id, item, observed_at=observed_at, source=path,
                    screen=screen, path=self.db_path, provenance=provenance)
                if economy_result is None:
                    economy_result = item_econ
                else:
                    for key in ("added", "updated", "unchanged", "conflicts", "rejected_count"):
                        economy_result[key] = (economy_result.get(key, 0)
                                               + item_econ.get(key, 0))
            if economy_result is not None:
                item["economy"] = economy_result
        except Exception as exc:             # noqa: BLE001 - economy must not stop live
            item["economy_error"] = f"{type(exc).__name__}: {exc}"

        self._record_store(time.perf_counter() - store_started)
        table = item.get("table") or {}
        status = "no_records"
        note = ""
        if item.get("error"):
            status = "error"
            note = str(item["error"])
            self.stats["errors"] += 1
            self.last_error = note
        elif item.get("unreadable") or table.get("status") == "unreadable":
            status = "unreadable"
            self.stats["unreadable"] += 1
            note = item.get("note") or "table not readable"
            self._add_review({"screen": screen, "label": label, "reason": note,
                              "path": path, "frame": frame_index, "at": time.time()})
        elif high:
            status = "stored"
            note = f"{added} new, {matched} matched, {conflicts} conflict(s)"
            self.last_success = f"{label}: {len(high)} provisional record(s)"
            self.last_success_at = observed_at
        elif (screen == "army_info" and military_result
              and military_result.get("seen")):
            status = "stored"
            note = (f"{military_result.get('seen', 0)} army record(s): "
                    f"{military_result.get('added', 0)} new, "
                    f"{military_result.get('updated', 0)} updated, "
                    f"{military_result.get('unchanged', 0)} unchanged"
                    + (" (Army Information panel)" if item.get("army_detail") else ""))
            self.last_success = (f"{label}: {military_result.get('seen', 0)} army "
                                 "record(s) recorded")
            self.last_success_at = observed_at
        elif low:
            status = "low_confidence"
            note = (f"{len(low)} reading(s) below confidence "
                    f"{self.min_confidence:.2f}; not saved")
            if screen not in ("strategic_map", "victory_points"):
                self._add_review({"screen": screen, "label": label, "reason": note,
                                  "path": path, "frame": frame_index, "at": time.time(),
                                  "candidates": len(low)})
        else:
            status = "no_records"
            note = item.get("note") or "no supported records on this screen"

        # Automatic evidence library: keep useful manually opened panels with
        # dedupe and provenance. Failure here must never stop live analysis.
        try:
            from . import evidence_library
            evidence_result = evidence_library.collect_from_live(
                self.campaign_id, path, screen, label, self.session, provenance)
            if evidence_result.get("saved"):
                self.stats["evidence_saved"] = int(self.stats.get("evidence_saved", 0)) + 1
            elif evidence_result.get("duplicate"):
                self.stats["evidence_duplicates"] = int(self.stats.get("evidence_duplicates", 0)) + 1
        except Exception:                    # noqa: BLE001 - evidence must not stop live
            self.stats["evidence_errors"] = int(self.stats.get("evidence_errors", 0)) + 1
        self._log(screen, status, reader, elapsed, path, frame_index, note)
        if status == "stored":
            if screen == "army_info" and military_result and not high:
                text = f"{label}: {note}"
            else:
                text = f"{label}: {added} new, {matched} matched, {conflicts} conflict(s)"
        elif status == "unreadable":
            text = f"{label}: table not readable, nothing saved"
        elif status == "low_confidence":
            text = (f"{label}: low confidence, not saved"
                    if screen in ("strategic_map", "victory_points")
                    else f"{label}: low confidence, sent to review")
        elif status == "error":
            text = f"{label}: reader error"
        else:
            text = f"{label}: no records"
        self.last_observation = text
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            self._updates.append(f"{stamp} {text}")
            # Count the frame only after all status fields are updated, so a
            # snapshot can never see analyzed>0 with an empty last_success.
            self.stats["analyzed"] += 1
        self._emit({"kind": "observation", "screen": screen, "status": status,
                    "text": text, "seconds": elapsed, "added": added,
                    "matched": matched, "conflicts": conflicts,
                    "path": path, "frame": frame_index})
        return {"screen": screen, "status": status, "records": len(records),
                "added": added, "matched": matched, "conflicts": conflicts,
                "seconds": elapsed}

    # ------------------------------------------------------------------ helpers

    def _log(self, screen: str, status: str, method: str, seconds: float, source: str,
             frame, note: str) -> None:
        try:
            intel.log_screen(self.campaign_id, self.session, screen, status, method=method,
                             seconds=seconds, source=source, frame=frame, note=note,
                             path=self.db_path)
        except Exception as exc:                 # noqa: BLE001 - logging must not stop live
            self.last_error = f"screen log failed: {exc}"

    def _add_review(self, entry: dict) -> None:
        with self._lock:
            self._review.append(entry)
        self._emit({"kind": "review", "entry": entry})

    def _emit(self, event: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:                        # noqa: BLE001 - UI listener must not stop live
            pass

    def _economic_breakdown(self) -> dict:
        try:
            return economy.quick_summary(self.campaign_id, path=self.db_path)
        except Exception:                    # noqa: BLE001 - status must not crash the UI
            return {}

    def snapshot(self) -> dict:
        """Small status dictionary for the live interface."""
        with self._lock:
            state = self._state
            recorder = self.recorder
            rec_status: dict = {}
            if recorder is not None:
                try:
                    rec_status = dict(recorder.status())
                except Exception:                # noqa: BLE001 - status must not crash the UI
                    rec_status = {}
            if state == "observing" and self.user_paused:
                state = "paused"
            if state == "observing" and recorder is not None:
                if getattr(recorder, "paused", False):
                    state = "paused"
                elif getattr(recorder, "minimized", False):
                    state = "game minimized"
                elif rec_status.get("inactive"):
                    state = "game window inactive"
            try:
                provisional = intel.provisional_count(self.campaign_id, path=self.db_path)
                conflicts = intel.open_conflict_count(self.campaign_id, path=self.db_path)
            except Exception:                    # noqa: BLE001 - status must not crash the UI
                provisional = conflicts = 0
            elapsed = round(time.time() - self._started_at, 1) if self._started_at else 0.0
            captures = int(rec_status.get("captures", self.stats["frames_seen"]) or 0)
            duplicate_count = int(rec_status.get("duplicates", 0) or 0)
            capture_errors = int(rec_status.get("failed_captures",
                                                rec_status.get("errors", 0)) or 0)
            queue_replaced = int(self.queue.dropped)
            inactive_skips = int(rec_status.get("inactive_skips", 0) or 0)

            def average(prefix: str) -> float:
                count = int(self.stats.get(f"{prefix}_count", 0) or 0)
                total = float(self.stats.get(f"{prefix}_total_seconds", 0.0) or 0.0)
                return round((total / count) * 1000.0, 3) if count else 0.0

            processing_total = float(self.stats.get("processing_seconds", 0.0) or 0.0)
            processing_count = int(self.stats.get("processing_count", 0) or 0)
            return {
                "state": state,
                "running": self.running,
                "session": self.session,
                "screen": self.last_screen,
                "screen_label": self.last_label or classify.label_for(self.last_screen),
                "last_observation": self.last_observation,
                "last_success": self.last_success,
                "last_success_at": self.last_success_at,
                "provisional": provisional,
                "conflicts": conflicts,
                "economic_breakdown": self._economic_breakdown(),
                "review_count": len(self._review),
                "last_read_seconds": self.last_read_seconds,
                "vision_active": False,
                "queue_depth": self.queue.depth,
                "queue_replaced": queue_replaced,
                "dropped": queue_replaced,
                "frames_captured": captures,
                "captures": captures,
                "frames_kept": int(rec_status.get("frames", self.stats["frames_seen"]) or 0),
                "duplicates": duplicate_count,
                "duplicate_frames_skipped": duplicate_count,
                "capture_errors": capture_errors,
                "inactive_window_skips": inactive_skips,
                "active_window": not bool(rec_status.get("inactive", False)),
                "window_title": str(rec_status.get("window_title") or ""),
                "capture_rate_per_minute": (round(captures / elapsed * 60.0, 2)
                                             if elapsed > 0 else 0.0),
                "frames_seen": self.stats["frames_seen"],
                "analyzed": self.stats["analyzed"],
                "errors": self.stats["errors"],
                "reader_errors": self.stats["reader_errors"],
                "unreadable": self.stats["unreadable"],
                "adaptive_backoffs": self.stats["adaptive_backoffs"],
                "map_cache_view_hits": self.stats["map_cache_view_hits"],
                "evidence_saved": self.stats.get("evidence_saved", 0),
                "evidence_duplicates": self.stats.get("evidence_duplicates", 0),
                "current_interval": (round(float(getattr(self.recorder, "interval", self.interval)), 2)
                                     if self.recorder is not None else self.interval),
                "timings": {
                    "ocrLastMs": (round(float(self.last_read_seconds) * 1000.0, 3)
                                  if self.last_read_seconds is not None else None),
                    "ocrAverageMs": average("ocr"),
                    "ocrMaxMs": round(float(self.stats.get("ocr_max_seconds", 0.0)) * 1000.0, 3),
                    "queueWaitAverageMs": average("queue_wait"),
                    "queueWaitMaxMs": round(
                        float(self.stats.get("queue_wait_max_seconds", 0.0)) * 1000.0, 3),
                    "storeAverageMs": average("store"),
                    "storeMaxMs": round(float(self.stats.get("store_max_seconds", 0.0)) * 1000.0, 3),
                    "processingAverageMs": (round(processing_total / processing_count * 1000.0, 3)
                                            if processing_count else 0.0),
                    "processingMaxMs": round(
                        float(self.stats.get("processing_max_seconds", 0.0)) * 1000.0, 3),
                },
                "updates": list(self._updates),
                "review_items": list(self._review)[-20:],
                "elapsed": elapsed,
            }


def replay_frames(campaign_id: int, paths: list, session: str = "replay",
                  tesseract_cmd: str = "tesseract", min_confidence: float = 0.65,
                  db_path=None, reader=None, campaign_owner: str = "",
                  root: Path | str | None = None, map_recognition: bool = False,
                  roster=None) -> dict:
    """Run saved frames through the same live path, without capture or waiting.

    Used for tests and for checking a recording against the live rules.
    """
    engine = LiveRecon(campaign_id, root=root, tesseract_cmd=tesseract_cmd,
                       min_confidence=min_confidence, db_path=db_path, reader=reader,
                       campaign_owner=campaign_owner, map_recognition=map_recognition,
                       roster=roster)
    engine.session = session
    results: list[dict] = []
    started = time.perf_counter()
    for index, path in enumerate(paths, start=1):
        results.append(engine.process_frame({"path": str(path), "index": index, "at": None}))
    return {"results": results, "seconds": round(time.perf_counter() - started, 2),
            "engine": engine, "snapshot": engine.snapshot()}
