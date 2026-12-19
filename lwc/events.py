"""Small event hub for automatic analysis after intelligence changes.

Every accepted write publishes a `records_changed` event. One background worker
coalesces events per campaign and runs the analysis callback after a short quiet
period, or at the latest after `max_wait` seconds. Nothing is polled per
department and no model is started here: the callback is supplied by the local
API (the strategic briefing and the advisory summaries).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

MAX_EVENTS = 400


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class EventHub:
    """Revisioned event log with a coalescing analysis worker."""

    def __init__(self, analyse=None, delay: float = 2.0, max_wait: float = 10.0):
        self.analyse = analyse
        self.delay = max(0.0, float(delay))
        self.max_wait = max(self.delay, float(max_wait))
        self._cond = threading.Condition()
        self._events: list[dict] = []
        self._pending: dict[int, dict] = {}
        self._analysis: dict[int, dict] = {}
        self._revision = 0
        self._closed = False
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------- lifecycle

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> bool:
        with self._cond:
            if self.running:
                return False
            self._closed = False
            self._thread = threading.Thread(target=self._worker, name="lwc-events", daemon=True)
            self._thread.start()
        return True

    def stop(self, timeout: float = 3.0) -> None:
        with self._cond:
            self._closed = True
            self._pending.clear()
            self._cond.notify_all()
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    # -------------------------------------------------------------- publishing

    def publish(self, campaign_id: int, kind: str = "records", detail=None) -> int:
        """Record a change and schedule a coalesced analysis for the campaign."""
        cid = int(campaign_id)
        now = time.monotonic()
        with self._cond:
            self._revision += 1
            revision = self._revision
            event = {"revision": revision, "campaign_id": cid, "kind": str(kind),
                     "at": time.time(), "time": _iso_now()}
            if detail is not None:
                event["detail"] = detail
            self._events.append(event)
            if len(self._events) > MAX_EVENTS:
                del self._events[:-MAX_EVENTS]
            pending = self._pending.get(cid)
            if pending is None:
                self._pending[cid] = {"kinds": {str(kind)}, "first": now, "last": now,
                                      "revision": revision}
            else:
                pending["kinds"].add(str(kind))
                pending["last"] = now
                pending["revision"] = revision
            self._cond.notify_all()
        return revision

    # ------------------------------------------------------------------ reading

    def revision(self) -> int:
        with self._cond:
            return self._revision

    def changes_since(self, since: int = 0, campaign_id: int | None = None,
                      limit: int = 100) -> dict:
        with self._cond:
            events = [dict(event) for event in self._events
                      if event["revision"] > int(since)
                      and (campaign_id is None or event["campaign_id"] == int(campaign_id))]
            analysis = {str(cid): dict(item) for cid, item in self._analysis.items()
                        if campaign_id is None or cid == int(campaign_id)}
            return {"revision": self._revision, "events": events[-max(1, int(limit)):],
                    "analysis": analysis}

    def analysis(self, campaign_id: int) -> dict | None:
        with self._cond:
            item = self._analysis.get(int(campaign_id))
            return dict(item) if item is not None else None

    def set_analysis(self, campaign_id: int, payload: dict) -> None:
        with self._cond:
            self._analysis[int(campaign_id)] = dict(payload)
            self._cond.notify_all()

    def pending(self) -> list[int]:
        with self._cond:
            return sorted(self._pending)

    def is_pending(self, campaign_id: int) -> bool:
        with self._cond:
            return int(campaign_id) in self._pending

    def wait_since(self, since: int, campaign_id: int | None = None,
                   timeout: float = 0.0) -> dict:
        """Long-poll: wait for a newer event or finished analysis, then reply."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while True:
                has_event = any(
                    event["revision"] > int(since)
                    and (campaign_id is None or event["campaign_id"] == int(campaign_id))
                    for event in self._events)
                has_analysis = False
                if campaign_id is not None:
                    item = self._analysis.get(int(campaign_id))
                    has_analysis = bool(item is not None
                                        and int(item.get("revision") or 0) > int(since))
                if has_event or has_analysis or self._closed:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(min(0.25, max(0.01, remaining)))
        return self.changes_since(since, campaign_id=campaign_id)

    # ------------------------------------------------------------------- worker

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._closed and not self._pending:
                    self._cond.wait(0.2)
                if self._closed:
                    return
                now = time.monotonic()
                jobs: list[tuple[int, list[str], int]] = []
                wait_for: float | None = None
                for cid, item in list(self._pending.items()):
                    target = min(item["first"] + self.max_wait, item["last"] + self.delay)
                    if target <= now:
                        jobs.append((cid, sorted(item["kinds"]), item["revision"]))
                    else:
                        remaining = target - now
                        wait_for = remaining if wait_for is None else min(wait_for, remaining)
                if jobs:
                    for cid, _kinds, _revision in jobs:
                        self._pending.pop(cid, None)
                else:
                    self._cond.wait(max(0.01, wait_for or 0.05))
                    continue
            for cid, kinds, revision in jobs:
                data = None
                error = None
                started = time.perf_counter()
                try:
                    if self.analyse is not None:
                        data = self.analyse(cid, kinds)
                except Exception as exc:              # noqa: BLE001 - analysis must not stop the hub
                    error = f"{type(exc).__name__}: {exc}"
                duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
                entry = {"campaign_id": cid, "revision": revision, "kinds": kinds,
                         "analysed_at": _iso_now(), "duration_ms": duration_ms,
                         "error": error}
                if data is not None:
                    entry["data"] = data
                with self._cond:
                    self._analysis[cid] = entry
                    self._cond.notify_all()


_active: EventHub | None = None
_attach_lock = threading.Lock()


def attach(hub: EventHub | None) -> None:
    """Make one hub the receiver for module-level publish() calls."""
    global _active
    with _attach_lock:
        _active = hub


def detach(hub: EventHub | None = None) -> None:
    global _active
    with _attach_lock:
        if hub is None or _active is hub:
            _active = None


def active() -> EventHub | None:
    return _active


def publish(campaign_id: int, kind: str = "records", detail=None) -> int:
    """Publish to the attached hub. A no-op when no hub is attached."""
    hub = _active
    if hub is None:
        return 0
    try:
        return hub.publish(campaign_id, kind, detail=detail)
    except Exception:                                  # noqa: BLE001 - writes must never fail
        return 0
