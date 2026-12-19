"""Headless game workspace control: automatic game-window detection and layout.

The capture and browser-launch code in `lwc.capture` and `lwc.ui.workspace` is
reused; this module only holds the selection state that the local API serves to
the Windows shell and the web app. Nothing here sends input to the game, and
browser launch uses the normal user profile (existing logins stay untouched).
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone

from . import capture
from .config import Settings

CALL_OF_WAR_URL = "https://www.callofwar.com/"
BROWSER_IDS = ("chrome", "edge", "steam")
BROWSER_LABELS = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "steam": "Steam"}
GAME_TITLE_HINTS = ("call of war", "callofwar", "supremacy 1914", "supremacy1914")
GAME_PROCESS_HINTS = ("call of war", "callofwar", "supremacy")
BROWSER_PROCESS_HINTS = ("chrome", "msedge", "microsoft edge", "firefox", "opera", "brave")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_browser(name) -> str:
    value = str(name or "").strip().lower()
    return value if value in BROWSER_IDS else "chrome"


def is_call_of_war_title(title) -> bool:
    lower = str(title or "").lower()
    return any(hint in lower for hint in GAME_TITLE_HINTS)


def _ui_workspace():
    """The existing Tk workspace helpers, imported lazily so no Tk root is made."""
    try:
        from .ui import workspace as ui_workspace
        return ui_workspace
    except Exception:                                  # noqa: BLE001 - headless fallback
        return None


def score_window(title, process) -> tuple[int, list[str]]:
    title_low = str(title or "").lower()
    process_low = str(process or "").lower()
    score = 0
    reasons: list[str] = []
    if is_call_of_war_title(title_low):
        score += 100
        reasons.append("the window title names Call of War")
    if any(hint in process_low for hint in GAME_PROCESS_HINTS):
        score += 80
        reasons.append("the process name names the game")
    elif any(hint in process_low for hint in BROWSER_PROCESS_HINTS):
        score += 5
        reasons.append("a browser window")
    elif "steam" in process_low:
        score += 10
        reasons.append("a Steam window")
    return score, reasons


def is_game_window(window) -> bool:
    score, _reasons = score_window(getattr(window, "title", ""), getattr(window, "process", ""))
    return score >= 80


def window_entry(window) -> dict:
    title = str(getattr(window, "title", "") or "")
    process = str(getattr(window, "process", "") or "")
    rect = tuple(getattr(window, "rect", (0, 0, 0, 0)) or (0, 0, 0, 0))
    if len(rect) != 4:
        rect = (0, 0, 0, 0)
    width = max(0, int(rect[2]) - int(rect[0]))
    height = max(0, int(rect[3]) - int(rect[1]))
    score, reasons = score_window(title, process)
    return {
        "handle": int(getattr(window, "handle", 0) or 0),
        "title": title,
        "process": process,
        "rect": [int(value) for value in rect],
        "width": width,
        "height": height,
        "label": f"{title[:60]}  [{process}]  {width}x{height}",
        "game": is_game_window(window),
        "candidate": score > 0,
        "score": score,
        "reasons": reasons,
    }


class WorkspaceController:
    """Holds the selected game window and launches/docks it through existing helpers."""

    def __init__(self, settings: Settings | None = None, path=None, lister=None,
                 launcher=None, work_area_fn=None, move_window_fn=None,
                 auto_detect_on_start: bool = True):
        self.settings = settings or Settings.load()
        self.path = path
        self.lister = lister or capture.list_windows
        self.launcher = launcher
        self.work_area_fn = work_area_fn
        self.move_window_fn = move_window_fn
        self.auto_detect_on_start = bool(auto_detect_on_start)
        self._lock = threading.RLock()
        self.window = None                 # raw WindowInfo of the selected window
        self.browser = normalize_browser(getattr(self.settings, "workspace_browser", "chrome"))
        self.state = "idle"                # idle, launching, attached
        self.message = "No game window selected."
        self.last_error = ""
        self.selected_at: str | None = None
        self._launching = False
        self._before_handles: set[int] = set()
        self._launch_process = None
        self._listeners: list = []
        self._launch_thread: threading.Thread | None = None

    # ------------------------------------------------------------- listeners

    def add_listener(self, callback) -> None:
        with self._lock:
            self._listeners.append(callback)

    def _notify(self, event: str) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(event, self.window)
            except Exception:                          # noqa: BLE001 - a listener must not stop us
                pass

    # ---------------------------------------------------------------- windows

    def list_windows(self) -> list[dict]:
        """Visible windows with a title, best Call of War candidates first."""
        try:
            raw = list(self.lister())
        except Exception as exc:                       # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        entries = [window_entry(window) for window in raw]
        entries.sort(key=lambda item: (-item["score"], item["title"].lower()))
        return entries

    def windows(self) -> list[dict]:
        return self.list_windows()

    def detect_game_windows(self, entries: list[dict] | None = None) -> list[dict]:
        items = entries if entries is not None else self.list_windows()
        return [item for item in items if item.get("game")]

    def select(self, handle=None, auto: bool = False):
        """Select a visible window by handle, or the best Call of War window."""
        try:
            raw = list(self.lister())
        except Exception as exc:                       # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise ValueError("The window list is not available: " + self.last_error)
        chosen = None
        if handle is not None:
            try:
                wanted = int(handle)
            except (TypeError, ValueError):
                raise ValueError("A window handle is required.")
            chosen = next((window for window in raw
                           if int(getattr(window, "handle", 0) or 0) == wanted), None)
            if chosen is None:
                raise ValueError("That window was not found. It may have closed.")
        elif auto:
            candidates = [window for window in raw if is_game_window(window)]
            candidates.sort(key=lambda window: (
                -score_window(getattr(window, "title", ""), getattr(window, "process", ""))[0],
                str(getattr(window, "title", "")).lower()))
            chosen = candidates[0] if candidates else None
            if chosen is None:
                with self._lock:
                    self.message = ("No Call of War window was found. Open Call of War in "
                                    "the game workspace, or choose the window from the list.")
                return None
        else:
            raise ValueError("Choose a window handle or ask for automatic detection.")
        with self._lock:
            self.window = chosen
            self.browser = self._browser_for(chosen)
            self.state = "attached"
            self.selected_at = _now_iso()
            self.last_error = ""
            self.message = ("Observing the selected window (client-area capture, passive only). "
                            if handle is not None else
                            "Call of War window detected automatically (client-area capture, "
                            "passive only).")
        self._notify("selected")
        return self.selection()

    def _browser_for(self, window) -> str:
        process = str(getattr(window, "process", "") or "").lower()
        ui = _ui_workspace()
        if ui is not None:
            try:
                for candidate in BROWSER_IDS:
                    if ui.is_browser_window(candidate, window):
                        return candidate
            except Exception:                          # noqa: BLE001
                pass
        if "msedge" in process or "edge" in process:
            return "edge"
        if "chrome" in process:
            return "chrome"
        return self.browser

    def auto_detect(self):
        """Select the best Call of War window when one is visible."""
        with self._lock:
            current = self.window
        if current is not None:
            try:
                raw = list(self.lister())
            except Exception:                          # noqa: BLE001
                raw = []
            same = next((window for window in raw
                         if int(getattr(window, "handle", 0) or 0)
                         == int(getattr(current, "handle", 0) or 0)), None)
            if same is not None and is_game_window(same):
                with self._lock:
                    self.window = same
                return self.selection()
        return self.select(auto=True)

    def detach(self) -> dict:
        with self._lock:
            self.window = None
            self.state = "idle"
            self.selected_at = None
            self.message = "No game window selected."
        self._notify("detached")
        return self.selection()

    # ----------------------------------------------------------------- launch

    def launch(self, browser=None) -> dict:
        """Launch the selected browser at Call of War in its normal profile."""
        with self._lock:
            if self._launching:
                return {"launched": False, "alreadyLaunching": True,
                        "browser": self.browser, "message": self.message}
            name = normalize_browser(browser or getattr(self.settings, "workspace_browser",
                                                         self.browser))
            self.browser = name
            before = set()
            try:
                before = {int(getattr(window, "handle", 0) or 0)
                          for window in self.lister()}
            except Exception:                          # noqa: BLE001 - best effort
                before = set()
            self._before_handles = before
            self._launching = True
            self.state = "launching"
            self.last_error = ""
            self.message = f"Opening Call of War in {BROWSER_LABELS[name]}..."
        try:
            launcher = self.launcher
            if launcher is None:
                ui = _ui_workspace()
                if ui is None:
                    raise RuntimeError("The browser launcher is not available on this system.")
                launcher = ui.launch_browser
            process = launcher(name)
            with self._lock:
                self._launch_process = process
        except Exception as exc:                       # noqa: BLE001
            with self._lock:
                self._launching = False
                self.state = "idle"
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.message = f"Could not open {BROWSER_LABELS[name]}: {exc}"
            return {"launched": False, "browser": name, "message": self.message,
                    "error": self.last_error}
        timeout = 45.0 if name == "steam" else 25.0
        self._launch_thread = threading.Thread(
            target=self._wait_for_launched_window, args=(name, timeout),
            name="lwc-workspace-launch", daemon=True)
        self._launch_thread.start()
        return {"launched": True, "browser": name, "message": self.message}

    def _can_list_safely(self) -> bool:
        try:
            list(self.lister())
            return True
        except Exception:                              # noqa: BLE001
            return False

    def _wait_for_launched_window(self, browser: str, timeout: float) -> None:
        deadline = time.time() + max(1.0, timeout)
        while time.time() < deadline:
            try:
                raw = list(self.lister())
            except Exception:                          # noqa: BLE001
                raw = []
            fresh = [window for window in raw
                     if int(getattr(window, "handle", 0) or 0) not in self._before_handles]
            titled = [window for window in fresh if is_call_of_war_title(
                getattr(window, "title", ""))]
            chosen = (titled or [window for window in fresh if is_game_window(window)]
                      or [window for window in fresh if window_entry(window)["candidate"]])
            if chosen:
                chosen.sort(key=lambda window: -window_entry(window)["score"])
                try:
                    self.select(handle=getattr(chosen[0], "handle", None))
                except ValueError:
                    pass
                with self._lock:
                    self._launching = False
                return
            time.sleep(0.4)
        with self._lock:
            self._launching = False
            self.state = "idle"
            self.message = (f"{BROWSER_LABELS[browser]} opened, but no Call of War window was "
                            "found. Select the game window from the list.")
        self._notify("launch_timeout")

    # ----------------------------------------------------------------- layout

    def layout(self, sidebar_width=None, apply: bool = False) -> dict:
        """Suggest or apply the side-by-side dock rectangles (game left, sidebar right)."""
        width = int(sidebar_width if sidebar_width is not None
                    else getattr(self.settings, "workspace_sidebar_width", 460) or 460)
        width = max(320, min(1200, width))
        work = None
        if self.work_area_fn is not None:
            work = self.work_area_fn()
        elif os.name == "nt":
            ui = _ui_workspace()
            if ui is not None:
                try:
                    work = ui.work_area()
                except Exception:                      # noqa: BLE001
                    work = None
        if work is None:
            return {"available": False, "sidebarWidth": width,
                    "message": "The docking rectangles are computed on the Windows desktop."}
        ui = _ui_workspace()
        if ui is not None:
            edge_rect, sidebar_rect = ui.dock_rects(tuple(work), width)
        else:
            left, top, right, bottom = work
            total = max(1, right - left)
            sidebar = min(max(320, width), max(320, total - 640))
            sidebar = max(240, min(sidebar, total // 3)) if sidebar >= total else sidebar
            edge_rect = (left, top, left + max(1, total - sidebar), bottom)
            sidebar_rect = (left + max(1, total - sidebar), top, right, bottom)
        result = {"available": True, "sidebarWidth": width,
                  "workArea": [int(value) for value in work],
                  "game": [int(value) for value in edge_rect],
                  "sidebar": [int(value) for value in sidebar_rect],
                  "applied": False, "window": None,
                  "message": "Suggested rectangles: game on the left, sidebar on the right."}
        window = self.window
        result["window"] = window_entry(window)["handle"] if window is not None else None
        if apply and window is not None:
            mover = self.move_window_fn
            if mover is None and os.name == "nt":
                ui = _ui_workspace()
                mover = ui.move_window if ui is not None else None
            if mover is not None:
                try:
                    result["applied"] = bool(mover(int(getattr(window, "handle", 0)), edge_rect))
                    if result["applied"]:
                        result["message"] = ("Docked: the game window was moved to the left and "
                                             "the sidebar stays on the right.")
                except Exception as exc:               # noqa: BLE001
                    result["message"] = f"Could not move the game window: {exc}"
        return result

    # ---------------------------------------------------------------- status

    def selection(self) -> dict:
        with self._lock:
            window = self.window
        entry = window_entry(window) if window is not None else None
        return {"state": self.state, "window": entry,
                "browser": self.browser,
                "label": BROWSER_LABELS.get(self.browser, self.browser),
                "message": self.message, "lastError": self.last_error,
                "selectedAt": self.selected_at}

    def status(self) -> dict:
        data = self.selection()
        data["autoStartLive"] = bool(getattr(self.settings, "workspace_auto_start_live", True))
        data["launching"] = bool(self._launching)
        return data
