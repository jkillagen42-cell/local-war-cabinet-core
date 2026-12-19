"""Game workspace: launch a browser, dock it beside the cabinet sidebar.

The browser stays a normal, user-controlled window. This module only starts
the selected browser (Google Chrome by default, Microsoft Edge or Steam as
alternatives) at the public Call of War site, finds that window, moves it
beside the Local War Cabinet window, and registers a restore hotkey. It never
logs in, injects scripts, reads page state, or sends game input.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .. import capture, command, intel
from . import widgets

CALL_OF_WAR_URL = "https://www.callofwar.com/"
STEAM_CALL_OF_WAR_APP_ID = "672680"
DEFAULT_BROWSER = "chrome"
BROWSER_IDS = ("chrome", "edge", "steam")
BROWSER_LABELS = {
    "chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "steam": "Steam",
}
CHROME_PROCESS_HINTS = ("chrome",)
EDGE_PROCESS_HINTS = ("msedge", "microsoft edge")
STEAM_GAME_PROCESS_HINTS = ("call of war", "ww2")
HOTKEY_LABEL = "Ctrl+Alt+S"
HOTKEY_ID = 0x4C57  # "LW"
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
VK_S = 0x53
SW_RESTORE = 9
SW_MAXIMIZE = 3
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SPI_GETWORKAREA = 0x0030

user32 = kernel32 = None
if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


# --------------------------------------------------------------- pure helpers

def normalize_browser(name: str | None) -> str:
    value = (name or "").strip().lower()
    return value if value in BROWSER_IDS else DEFAULT_BROWSER


def browser_label(name: str | None) -> str:
    return BROWSER_LABELS[normalize_browser(name)]


def is_call_of_war_title(title: str) -> bool:
    lower = (title or "").lower()
    return "call of war" in lower or "callofwar" in lower


def is_chrome_window(window: capture.WindowInfo) -> bool:
    process = (getattr(window, "process", "") or "").lower()
    return (any(hint in process for hint in CHROME_PROCESS_HINTS)
            and "msedge" not in process and "webview" not in process)


def is_edge_window(window: capture.WindowInfo) -> bool:
    process = (getattr(window, "process", "") or "").lower()
    return any(hint in process for hint in EDGE_PROCESS_HINTS)


def is_steam_game_window(window: capture.WindowInfo) -> bool:
    if is_chrome_window(window) or is_edge_window(window):
        return False
    process = (getattr(window, "process", "") or "").lower()
    return (any(hint in process for hint in STEAM_GAME_PROCESS_HINTS)
            or is_call_of_war_title(window.title))


def is_browser_window(browser: str, window: capture.WindowInfo) -> bool:
    browser = normalize_browser(browser)
    if browser == "chrome":
        return is_chrome_window(window)
    if browser == "edge":
        return is_edge_window(window)
    return is_steam_game_window(window)


def find_chrome_executable() -> str | None:
    """Return the installed Google Chrome executable, if present."""
    override = os.environ.get("LWC_CHROME_PATH")
    if override and Path(override).exists():
        return override
    for name in ("chrome", "chrome.exe"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for candidate in candidates:
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            continue
    return None


def find_edge_executable() -> str | None:
    """Return the installed Microsoft Edge executable, if present."""
    override = os.environ.get("LWC_EDGE_PATH")
    if override and Path(override).exists():
        return override
    for name in ("msedge", "msedge.exe"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for candidate in candidates:
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            continue
    return None


def _steam_registry_path() -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _kind = winreg.QueryValueEx(key, "SteamPath")
        return str(value) if value else None
    except OSError:
        return None


def find_steam_executable() -> str | None:
    """Return the installed Steam executable, if present."""
    override = os.environ.get("LWC_STEAM_PATH")
    if override and Path(override).exists():
        return override
    for name in ("steam", "steam.exe"):
        found = shutil.which(name)
        if found:
            return found
    candidates = []
    registry_path = _steam_registry_path()
    if registry_path:
        candidates.append(Path(registry_path.replace("/", os.sep)) / "steam.exe")
    candidates.extend([
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Steam" / "steam.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Steam" / "steam.exe",
        Path(r"C:\Steam") / "steam.exe",
        Path(r"D:\Steam") / "steam.exe",
    ])
    for candidate in candidates:
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            continue
    return None


def find_browser_executable(browser: str) -> str | None:
    browser = normalize_browser(browser)
    if browser == "chrome":
        return find_chrome_executable()
    if browser == "edge":
        return find_edge_executable()
    return find_steam_executable()


def detect_installed_browsers() -> dict[str, str | None]:
    """Return the detected executable for each workspace browser option."""
    return {browser: find_browser_executable(browser) for browser in BROWSER_IDS}


def _hidden_popen_kwargs() -> dict:
    """Keep helper processes silent and hidden."""
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kwargs


def browser_args(browser: str, executable: str, url: str = CALL_OF_WAR_URL,
                 extra_args: list[str] | None = None) -> list[str]:
    browser = normalize_browser(browser)
    if browser == "steam":
        args = [executable, "-applaunch", STEAM_CALL_OF_WAR_APP_ID]
    else:
        args = [executable, f"--app={url}"]
    if extra_args:
        args.extend(extra_args)
    return args


def launch_browser(browser: str = DEFAULT_BROWSER, url: str = CALL_OF_WAR_URL,
                   executable: str | None = None,
                   extra_args: list[str] | None = None) -> subprocess.Popen:
    """Start the selected browser or Steam in a normal, user-controlled window.

    No login, automation, debugging or profile flags are added. The normal
    browser profile is used, so manual login and cookies stay under user control.
    """
    browser = normalize_browser(browser)
    exe = executable or find_browser_executable(browser)
    if not exe:
        raise FileNotFoundError(f"{BROWSER_LABELS[browser]} was not found.")
    args = browser_args(browser, exe, url, extra_args)
    return subprocess.Popen(args, **_hidden_popen_kwargs())


def launch_chrome(url: str = CALL_OF_WAR_URL, executable: str | None = None,
                  extra_args: list[str] | None = None) -> subprocess.Popen:
    return launch_browser("chrome", url=url, executable=executable, extra_args=extra_args)


def launch_edge(url: str = CALL_OF_WAR_URL, executable: str | None = None,
                extra_args: list[str] | None = None) -> subprocess.Popen:
    return launch_browser("edge", url=url, executable=executable, extra_args=extra_args)


def launch_steam(url: str = CALL_OF_WAR_URL, executable: str | None = None,
                 extra_args: list[str] | None = None) -> subprocess.Popen:
    return launch_browser("steam", url=url, executable=executable, extra_args=extra_args)


def find_browser_window_once(browser: str = DEFAULT_BROWSER,
                             before_handles: set[int] | None = None,
                             require_title: bool = False) -> capture.WindowInfo | None:
    """Find a window of the selected browser, preferring a new Call of War window."""
    try:
        windows = capture.list_windows()
    except Exception:                      # noqa: BLE001 - enumeration is best effort
        return None
    matches = [window for window in windows if is_browser_window(browser, window)]
    if before_handles is not None:
        new_matches = [window for window in matches if window.handle not in before_handles]
        if new_matches:
            matches = new_matches
        elif require_title:
            matches = [window for window in matches if is_call_of_war_title(window.title)]
        else:
            matches = []
    titled = [window for window in matches if is_call_of_war_title(window.title)]
    if titled:
        return titled[0]
    if require_title:
        return None
    return matches[0] if matches else None


def find_chrome_window_once(before_handles: set[int] | None = None,
                            require_title: bool = False) -> capture.WindowInfo | None:
    return find_browser_window_once("chrome", before_handles=before_handles,
                                    require_title=require_title)


def find_edge_window_once(before_handles: set[int] | None = None,
                          require_title: bool = False) -> capture.WindowInfo | None:
    return find_browser_window_once("edge", before_handles=before_handles,
                                    require_title=require_title)


def find_steam_window_once(before_handles: set[int] | None = None,
                           require_title: bool = False) -> capture.WindowInfo | None:
    return find_browser_window_once("steam", before_handles=before_handles,
                                    require_title=require_title)


def wait_for_browser_window(browser: str = DEFAULT_BROWSER,
                            before_handles: set[int] | None = None, timeout: float = 20.0,
                            poll: float = 0.25, require_title: bool = True) -> capture.WindowInfo | None:
    """Blocking helper used by tests and scripts; the UI polls with after()."""
    deadline = time.time() + max(0.0, timeout)
    while True:
        window = find_browser_window_once(browser, before_handles=before_handles,
                                          require_title=require_title)
        if window is not None:
            return window
        if time.time() >= deadline:
            return None
        time.sleep(max(0.02, poll))


def wait_for_edge_window(before_handles: set[int] | None = None, timeout: float = 20.0,
                         poll: float = 0.25, require_title: bool = True) -> capture.WindowInfo | None:
    return wait_for_browser_window("edge", before_handles=before_handles, timeout=timeout,
                                   poll=poll, require_title=require_title)


def work_area() -> tuple[int, int, int, int]:
    """Primary display work area, excluding the taskbar."""
    rect = wt.RECT()
    try:
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:                      # noqa: BLE001 - fall back to screen metrics
        pass
    return (0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1)))


def dock_rects(work: tuple[int, int, int, int], sidebar_width: int = 460,
               edge_min_width: int = 640) -> tuple[tuple[int, int, int, int],
                                                    tuple[int, int, int, int]]:
    """Return (edge_rect, sidebar_rect) for a side-by-side workspace."""
    left, top, right, bottom = work
    width = max(1, right - left)
    height = max(1, bottom - top)
    wanted = max(320, int(sidebar_width or 460))
    sidebar = min(wanted, max(320, width - edge_min_width))
    if sidebar >= width:
        sidebar = max(240, width // 3)
    edge_width = max(1, width - sidebar)
    edge_rect = (left, top, left + edge_width, bottom)
    sidebar_rect = (left + edge_width, top, right, bottom)
    return edge_rect, sidebar_rect


def move_window(hwnd: int, rect: tuple[int, int, int, int]) -> bool:
    """Restore and move a window to a screen rectangle (no input is sent)."""
    left, top, right, bottom = rect
    try:
        user32.ShowWindow(int(hwnd), SW_RESTORE)
        ok = user32.SetWindowPos(
            int(hwnd), 0, int(left), int(top), int(right - left), int(bottom - top),
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        return bool(ok)
    except Exception:                      # noqa: BLE001 - a closed window is harmless
        return False


def maximize_window(hwnd: int) -> bool:
    try:
        return bool(user32.ShowWindow(int(hwnd), SW_MAXIMIZE))
    except Exception:                      # noqa: BLE001
        return False


# ------------------------------------------------------------------- hotkey

class GlobalHotkey:
    """System-wide restore shortcut using RegisterHotKey (no extra packages)."""

    def __init__(self, callback, modifiers: int = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                 vk: int = VK_S):
        self.callback = callback
        self.modifiers = modifiers
        self.vk = vk
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._ok = False

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._ok
        self._ready = threading.Event()
        self._ok = False
        self._thread = threading.Thread(target=self._run, name="lwc-workspace-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(1.0)
        return self._ok

    def _run(self):
        self._thread_id = int(kernel32.GetCurrentThreadId())
        try:
            self._ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, self.modifiers, self.vk))
        except Exception:                  # noqa: BLE001 - hotkey is optional
            self._ok = False
        self._ready.set()
        if not self._ok:
            return
        msg = wt.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_ID:
                    try:
                        self.callback()
                    except Exception:      # noqa: BLE001 - never kill the hotkey thread
                        pass
        finally:
            try:
                user32.UnregisterHotKey(None, HOTKEY_ID)
            except Exception:              # noqa: BLE001
                pass

    def stop(self):
        thread = self._thread
        thread_id = self._thread_id
        if thread is not None and thread.is_alive() and thread_id:
            try:
                user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
            except Exception:              # noqa: BLE001
                pass
            thread.join(timeout=1.0)
        self._thread = None
        self._thread_id = None
        self._ok = False


# --------------------------------------------------------------- controller

class GameWorkspace:
    """Owns browser launch/detection, docking, collapse/fullscreen and restore."""

    def __init__(self, app):
        self.app = app
        self.browser = DEFAULT_BROWSER
        # Legacy attribute names are kept for existing tests and scripts.
        self.edge_window: capture.WindowInfo | None = None
        self.edge_process: subprocess.Popen | None = None
        self.sidebar_visible = True
        self.fullscreen = False
        self._active = False
        self._launching = False
        self._poll_job = None
        self._poll_deadline = 0.0
        self._before_handles: set[int] = set()
        self._hotkey: GlobalHotkey | None = None
        self._hotkey_ok = False
        self._docked_rects = None

    # -- launch and attach -------------------------------------------------

    def open(self) -> bool:
        """Open a clean app window in the selected browser and dock the sidebar."""
        if self._launching:
            return False
        if self._active and self.edge_window is not None:
            self.restore_sidebar()
            return True
        self.browser = normalize_browser(getattr(self.app.settings, "workspace_browser",
                                                 DEFAULT_BROWSER))
        label = BROWSER_LABELS[self.browser]
        exe = find_browser_executable(self.browser)
        if not exe:
            self._set_status(
                f"{label} was not found. Install it or select another browser in Settings.")
            return False
        try:
            self._before_handles = {
                window.handle for window in capture.list_windows()
                if is_browser_window(self.browser, window)
            }
        except Exception:                  # noqa: BLE001
            self._before_handles = set()
        try:
            self.edge_process = launch_browser(self.browser, executable=exe)
        except Exception as exc:           # noqa: BLE001
            self._set_status(f"Could not open {label}: {exc}")
            return False
        self._launching = True
        self._poll_deadline = time.time() + (45.0 if self.browser == "steam" else 25.0)
        self._set_status(f"Opening Call of War in {label}...")
        self._schedule_poll(300)
        return True

    def _schedule_poll(self, delay: int = 300):
        self._cancel_poll()
        try:
            self._poll_job = self.app.after(delay, self._poll_for_window)
        except tk.TclError:
            self._poll_job = None

    def _cancel_poll(self):
        if self._poll_job is not None:
            try:
                self.app.after_cancel(self._poll_job)
            except (tk.TclError, ValueError):
                pass
            self._poll_job = None

    def _poll_for_window(self):
        self._poll_job = None
        window = find_browser_window_once(self.browser, before_handles=self._before_handles,
                                          require_title=True)
        if window is None and time.time() < self._poll_deadline:
            self._schedule_poll(300)
            return
        self._launching = False
        if window is None:
            window = find_browser_window_once(self.browser, before_handles=self._before_handles,
                                              require_title=False)
        if window is None:
            label = BROWSER_LABELS[self.browser]
            self._set_status(
                f"{label} opened, but no Call of War window was found. Select the game window "
                "in the window list, then press Open Game Workspace again.")
            return
        self._attach(window)

    def _attach(self, window: capture.WindowInfo):
        for candidate in BROWSER_IDS:
            if is_browser_window(candidate, window):
                self.browser = candidate
                break
        self.edge_window = window
        self._active = True
        self.sidebar_visible = True
        self.fullscreen = False
        try:
            self.app._refresh_windows()
        except Exception:                  # noqa: BLE001
            pass
        match = next((item for item in getattr(self.app, "windows", [])
                      if item.handle == window.handle), window)
        self.edge_window = match
        self.app.capture_source = capture.WindowCaptureSource(match, client_area=True)
        try:
            self.app._sync_window_choice(match)
        except Exception:                  # noqa: BLE001
            pass
        engine = getattr(self.app, "recon_engine", None)
        if engine is not None and not engine.running:
            engine.window = self.app.capture_source
        try:
            self.app._set_workspace_mode(True)
        except Exception:                  # noqa: BLE001
            pass
        try:
            self.app.notebook.select(self.app.workspace_sidebar_tab)
        except Exception:                  # noqa: BLE001
            pass
        self.dock_workspace()
        self._start_hotkey()
        self._set_status(
            f"Game workspace ready: {match.title[:48]} (client-area capture). "
            f"{HOTKEY_LABEL} restores the sidebar.")
        if getattr(self.app.settings, "workspace_auto_start_live", True):
            try:
                self.app.after(700, self._auto_start_live)
            except tk.TclError:
                pass

    def _auto_start_live(self):
        if not self._active or self.edge_window is None:
            return
        engine = getattr(self.app, "recon_engine", None)
        if engine is not None and engine.running:
            return
        if getattr(self.app, "selected_window", None) is None:
            return
        if self.app.start_live_monitoring():
            label = BROWSER_LABELS[normalize_browser(self.browser)]
            self._set_status(
                f"Live reconnaissance observing the {label} game window. AI vision is off; "
                f"{HOTKEY_LABEL} restores the sidebar.")

    def _start_hotkey(self):
        if self._hotkey is not None and self._hotkey_ok:
            return
        if self._hotkey is not None:
            self._hotkey.stop()
        self._hotkey = GlobalHotkey(
            lambda: self.app.queue.put({"kind": "workspace_hotkey"}))
        self._hotkey_ok = self._hotkey.start()

    # -- docking and visibility -------------------------------------------

    def dock_workspace(self):
        if self.edge_window is None:
            return
        work = work_area()
        width = int(getattr(self.app.settings, "workspace_sidebar_width", 460) or 460)
        edge_rect, sidebar_rect = dock_rects(work, width)
        self._docked_rects = (edge_rect, sidebar_rect)
        try:
            self.app.minsize(360, 480)
            self.app.deiconify()
            self.app.geometry(
                f"{sidebar_rect[2] - sidebar_rect[0]}x{sidebar_rect[3] - sidebar_rect[1]}"
                f"+{sidebar_rect[0]}+{sidebar_rect[1]}")
        except tk.TclError:
            pass
        move_window(self.edge_window.handle, edge_rect)
        try:
            self.app._refresh_windows()
            current = next((item for item in getattr(self.app, "windows", [])
                            if item.handle == self.edge_window.handle), None)
            if current is not None:
                self.edge_window = current
                if isinstance(self.app.capture_source, capture.WindowCaptureSource):
                    self.app.capture_source.window = current
                self.app.selected_window = current
        except Exception:                  # noqa: BLE001
            pass
        self.sidebar_visible = True
        self.fullscreen = False
        self._set_status(
            f"Workspace docked: game left, sidebar right. {HOTKEY_LABEL} restores the sidebar.")

    def collapse_sidebar(self):
        if self.edge_window is None:
            return
        self.sidebar_visible = False
        try:
            self.app.withdraw()
        except tk.TclError:
            pass
        maximize_window(self.edge_window.handle)
        self.fullscreen = True
        self._set_status(
            f"Sidebar collapsed. Press {HOTKEY_LABEL} to restore the sidebar.")

    def fullscreen_game(self):
        """Maximize the game and hide the sidebar; F11 remains user-controlled."""
        if self.edge_window is None:
            return
        self.collapse_sidebar()
        label = BROWSER_LABELS[normalize_browser(self.browser)]
        key_hint = f"F11 in {label}" if self.browser in ("chrome", "edge") else "F11 in the game"
        self._set_status(
            f"Game maximized. Press {key_hint} for fullscreen; {HOTKEY_LABEL} "
            "restores the sidebar.")

    def restore_sidebar(self):
        if self.edge_window is None:
            try:
                self.app.deiconify()
                self.app.lift()
            except tk.TclError:
                pass
            return
        try:
            self.app.deiconify()
            self.app.lift()
            self.app.focus_force()
        except tk.TclError:
            pass
        self.dock_workspace()
        try:
            self.app.notebook.select(self.app.workspace_sidebar_tab)
        except Exception:                  # noqa: BLE001
            pass

    def shutdown(self):
        """Release the hotkey and timers; the browser stays open and user-controlled."""
        self._cancel_poll()
        self._launching = False
        if self._hotkey is not None:
            self._hotkey.stop()
            self._hotkey = None
        self._hotkey_ok = False
        self._active = False
        try:
            self.app._set_workspace_mode(False)
        except Exception:                  # noqa: BLE001
            pass

    def _set_status(self, text: str):
        for owner, name in ((self.app, "workspace_status_label"),
                            (getattr(self.app, "workspace_sidebar", None), "workspace_status")):
            widget = getattr(owner, name, None) if owner is not None else None
            if widget is not None:
                try:
                    widget.configure(text=text)
                except tk.TclError:
                    pass


# ----------------------------------------------------------------- sidebar UI

class WorkspaceSidebar(tk.Frame):
    """Compact sidebar tab that reuses the existing cabinet backend."""

    def __init__(self, parent, app):
        super().__init__(parent, bg=widgets.BG)
        self.app = app
        self._build()

    def _build(self):
        top = tk.Frame(self, bg=widgets.BG_CARD)
        top.pack(fill="x", pady=(0, 4))
        tk.Label(top, text="GAME WORKSPACE", bg=widgets.BG_CARD, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 10)).pack(side="left", padx=8, pady=6)
        self.workspace_status = tk.Label(
            self,
            text=f"Open Game Workspace to launch {self._browser_label()}. "
                 f"{HOTKEY_LABEL} restores the sidebar.",
            bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=420,
            font=("Segoe UI", 9))
        self.workspace_status.pack(fill="x", pady=(0, 4))

        live_card = widgets.Card(self, "Live reconnaissance")
        live_card.pack(fill="x", pady=(0, 4))
        row = tk.Frame(live_card, bg=widgets.BG_CARD)
        row.pack(fill="x", padx=6, pady=(2, 2))
        self.start_button = ttk.Button(row, text="Start live", command=self.start_live)
        self.start_button.pack(side="left", padx=(0, 4))
        self.pause_button = ttk.Button(row, text="Pause", command=self.pause_live, state="disabled")
        self.pause_button.pack(side="left", padx=4)
        self.resume_button = ttk.Button(row, text="Resume", command=self.resume_live, state="disabled")
        self.resume_button.pack(side="left", padx=4)
        self.stop_button = ttk.Button(row, text="Stop live", command=self.stop_live, state="disabled")
        self.stop_button.pack(side="left", padx=4)
        self.live_status = tk.Label(
            live_card, text="Live recon is off. No screen is captured.", bg=widgets.BG_CARD,
            fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=420, font=("Segoe UI", 9))
        self.live_status.pack(fill="x", padx=8, pady=(2, 2))
        self.live_counts = tk.Label(
            live_card, text="Provisional: 0  |  Conflicts: 0  |  Review: 0  |  AI vision: off",
            bg=widgets.BG_CARD, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=420,
            font=("Segoe UI", 9))
        self.live_counts.pack(fill="x", padx=8, pady=(0, 2))
        review_row = tk.Frame(live_card, bg=widgets.BG_CARD)
        review_row.pack(fill="x", padx=6, pady=(2, 6))
        self.review_button = ttk.Button(review_row, text="Review items", command=self.show_review)
        self.review_button.pack(side="left", padx=(0, 4))
        self.conflicts_button = ttk.Button(review_row, text="Conflicts", command=self.show_conflicts)
        self.conflicts_button.pack(side="left", padx=4)

        command_card = widgets.Card(self, "Campaign Command Center")
        command_card.pack(fill="x", pady=(0, 4))
        self.command_summary_label = tk.Label(
            command_card, text="", bg=widgets.BG_CARD, fg=widgets.FG, anchor="w",
            justify="left", wraplength=420, font=("Segoe UI", 9))
        self.command_summary_label.pack(fill="x", padx=8, pady=(2, 2))
        self.command_alerts_label = tk.Label(
            command_card, text="Alerts: 0  |  No verified or suspected violations.",
            bg=widgets.BG_CARD, fg=widgets.FG_DIM, anchor="w", justify="left",
            wraplength=420, font=("Segoe UI", 9))
        self.command_alerts_label.pack(fill="x", padx=8, pady=(0, 2))
        command_row = tk.Frame(command_card, bg=widgets.BG_CARD)
        command_row.pack(fill="x", padx=6, pady=(2, 2))
        ttk.Button(command_row, text="Open Command Center", style="Accent.TButton",
                   command=lambda: self.app.open_command_center(0)).pack(side="left", padx=(0, 4))
        ttk.Button(command_row, text="Briefing",
                   command=lambda: self.app.open_military(0)).pack(side="left", padx=4)
        ttk.Button(command_row, text="Military",
                   command=lambda: self.app.open_military(1)).pack(side="left", padx=4)
        command_row2 = tk.Frame(command_card, bg=widgets.BG_CARD)
        command_row2.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Button(command_row2, text="Agreements",
                   command=lambda: self.app.open_command_center(1)).pack(side="left", padx=(0, 4))
        ttk.Button(command_row2, text="Corrections",
                   command=lambda: self.app.open_command_center(2)).pack(side="left", padx=4)
        ttk.Button(command_row2, text="Alerts",
                   command=lambda: self.app.open_command_center(3)).pack(side="left", padx=4)
        command_row3 = tk.Frame(command_card, bg=widgets.BG_CARD)
        command_row3.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Button(command_row3, text="Guided panels",
                   command=lambda: self.app.open_military(4)).pack(side="left", padx=(0, 4))
        ttk.Button(command_row3, text="Army assessment",
                   command=lambda: self.app.open_military(5)).pack(side="left", padx=4)
        ttk.Button(command_row3, text="Strategic map",
                   command=lambda: self.app.open_strategic_map(0)).pack(side="left", padx=4)
        ttk.Button(command_row3, text="Economic intel", style="Accent.TButton",
                   command=lambda: self.app.open_economic_intelligence(0)).pack(side="left", padx=4)
        command_row4 = tk.Frame(command_card, bg=widgets.BG_CARD)
        command_row4.pack(fill="x", padx=6, pady=(0, 2))
        ttk.Button(command_row4, text="Ask advisor",
                   command=lambda: self.app.open_advisor()).pack(side="left", padx=(0, 4))
        ttk.Button(command_row4, text="Campaign briefing", style="Accent.TButton",
                   command=lambda: self.app.open_briefing(0)).pack(side="left", padx=4)
        ttk.Button(command_row4, text="Strategic priorities",
                   command=lambda: self.app.open_briefing(1)).pack(side="left", padx=4)
        command_row5 = tk.Frame(command_card, bg=widgets.BG_CARD)
        command_row5.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Button(command_row5, text="Important alerts",
                   command=lambda: self.app.open_briefing(2)).pack(side="left", padx=(0, 4))
        ttk.Button(command_row5, text="Intelligence requests",
                   command=lambda: self.app.open_briefing(3)).pack(side="left", padx=4)
        ttk.Button(command_row5, text="Detailed info",
                   command=lambda: self.app.open_briefing(4)).pack(side="left", padx=4)
        command_row6 = tk.Frame(command_card, bg=widgets.BG_CARD)
        command_row6.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Button(command_row6, text="Training Academy", style="Accent.TButton",
                   command=lambda: self.app.open_training(0)).pack(side="left", padx=(0, 4))
        ttk.Button(command_row6, text="Training worker",
                   command=lambda: self.app.open_training(10)).pack(side="left", padx=4)

        chat_card = widgets.Card(self, "Strategic advisor chat")
        chat_card.pack(fill="x", pady=(0, 4))
        self.question_var = tk.StringVar(value="What is my best strategic move right now?")
        entry = ttk.Combobox(chat_card, textvariable=self.question_var, width=44, values=[
            "What is my best strategic move right now?",
            "Can this army win?",
            "Where is my weakest border?",
            "What should I produce next?",
            "Which enemy formation is the biggest threat?",
            "What changed since my last analysis?",
        ])
        entry.pack(fill="x", padx=6, pady=(2, 4))
        self.question_entry = entry
        ttk.Button(chat_card, text="Ask", style="Accent.TButton", command=self.ask).pack(
            anchor="w", padx=6, pady=(0, 4))
        self.answer_label = tk.Label(
            chat_card, text="", bg=widgets.BG_CARD, fg=widgets.BLUE, anchor="w", justify="left",
            wraplength=420, font=("Segoe UI", 9))
        self.answer_label.pack(fill="x", padx=6, pady=(0, 6))

        intel_card = widgets.Card(self, "Campaign intelligence")
        intel_card.pack(fill="both", expand=True, pady=(0, 4))
        self.intel_text = widgets.text_block(intel_card, height=7)
        widgets.set_text(self.intel_text, "No confirmed campaign intelligence yet.")
        self.intel_text.configure(state="disabled")

        nav = tk.Frame(self, bg=widgets.BG)
        nav.pack(fill="x", pady=(0, 2))
        for label, index in (("Campaign intel", 1), ("Advisor & military", 3),
                             ("Combat calculator", 4), ("Economy", 5)):
            ttk.Button(nav, text=label, command=lambda i=index: self.open_tab(i)).pack(
                side="left", padx=(0, 4))

    def _browser_label(self) -> str:
        browser = normalize_browser(getattr(self.app.settings, "workspace_browser",
                                            DEFAULT_BROWSER))
        return BROWSER_LABELS[browser]

    def set_browser(self, label: str):
        """Update the idle hint after the Settings browser selector changes."""
        try:
            self.workspace_status.configure(
                text=f"Open Game Workspace to launch {label}. {HOTKEY_LABEL} restores the sidebar.")
        except tk.TclError:
            pass

    # -- actions -----------------------------------------------------------

    def open_tab(self, index: int):
        try:
            self.app.notebook.select(index)
        except tk.TclError:
            pass

    def ask(self):
        question = self.question_var.get().strip()
        if not question:
            return
        self.app.question_var.set(question)
        self.app.ask_question()
        try:
            self.answer_label.configure(text=self.app.answer_label.cget("text"))
        except tk.TclError:
            pass

    def set_answer(self, text: str):
        try:
            self.answer_label.configure(text=text)
        except tk.TclError:
            pass

    def start_live(self):
        if self.app.start_live_monitoring():
            self.live_status.configure(
                text="Live reconnaissance observing. It reads screens and saves provisional "
                     "records. No clicks are sent.")
        self.sync_live()

    def pause_live(self):
        self.app.pause_live_monitoring()
        self.sync_live()

    def resume_live(self):
        self.app.resume_live_monitoring()
        self.sync_live()

    def stop_live(self):
        self.app.stop_live_monitoring()
        self.sync_live()

    def show_review(self):
        self.app.intel_center.show_live_review()

    def show_conflicts(self):
        self.app.intel_center.show_conflicts()

    def sync_live(self, snapshot: dict | None = None):
        snap = snapshot or self.app.live_snapshot()
        state = snap.get("state", "off")
        running = state in ("observing", "game minimized", "paused")
        try:
            self.start_button.configure(state="disabled" if running else "normal")
            self.pause_button.configure(
                state="normal" if state in ("observing", "game minimized") else "disabled")
            self.resume_button.configure(state="normal" if state == "paused" else "disabled")
            self.stop_button.configure(state="normal" if running else "disabled")
            self.live_status.configure(
                text=f"Live: {state}  |  Session: {snap.get('session') or '-'}  |  "
                     f"Last read: {snap.get('last_read_seconds') or '-'}s  |  AI vision: off")
            self.live_counts.configure(
                text=f"Provisional: {snap.get('provisional', 0)}  |  "
                     f"Conflicts: {snap.get('conflicts', 0)}  |  "
                     f"Review: {snap.get('review_count', 0)}  |  AI vision: off")
        except tk.TclError:
            pass

    def refresh_command(self):
        """Update the compact Command Center card from the active campaign."""
        try:
            data = command.summary_for_campaign(self.app.campaign_id)
        except Exception:                  # noqa: BLE001
            return
        profile = data.get("profile") or {}
        agreements_list = data.get("agreements") or []
        active = [item for item in agreements_list if item.get("status") == "active"]
        alerts_list = data.get("alerts") or []
        verified = [item for item in alerts_list if item.get("kind") == "violation"
                    and item.get("verification") == command.VERIFIED]
        suspected = [item for item in alerts_list if item.get("kind") == "violation"
                     and item.get("verification") == command.SUSPECTED]
        finish = (profile.get("desired_finish") or "not set").strip()
        instructions = " ".join((profile.get("instructions") or "").split())
        lines = [f"Finish: {finish}  |  Active agreements: {len(active)}"]
        if instructions:
            snippet = instructions if len(instructions) <= 110 else instructions[:107] + "..."
            lines.append(f"Instructions: {snippet}")
        else:
            lines.append("Instructions: not set")
        if alerts_list:
            lines.append(f"Open alerts: {len(alerts_list)}")
        try:
            self.command_summary_label.configure(text="\n".join(lines))
            if verified:
                colour, note = widgets.RED, f"VERIFIED VIOLATION(S): {len(verified)}"
            elif suspected:
                colour, note = widgets.ORANGE, f"Suspected violation(s): {len(suspected)}"
            elif alerts_list:
                colour = widgets.ACCENT
                note = f"Alerts: {len(alerts_list)} (0 verified, 0 suspected violations)"
            else:
                colour, note = widgets.FG_DIM, "Alerts: 0  |  No verified or suspected violations."
            if verified and suspected:
                note += f"  |  Suspected: {len(suspected)}"
            self.command_alerts_label.configure(text=note, fg=colour)
        except tk.TclError:
            pass

    def refresh(self):
        self.refresh_command()
        try:
            rows = intel.records(self.app.campaign_id, include_stale=False, limit=200)
        except Exception:                  # noqa: BLE001
            rows = []
        lines = []
        if not rows:
            lines.append("No confirmed campaign intelligence yet. Live recon saves provisional "
                         "readings for review.")
        else:
            for row in rows[:10]:
                lines.append(
                    f"{row['kind']:<8} {row['subject']} {row.get('attribute') or ''} "
                    f"{row.get('value') or ''} [{intel.display_status(row)}]")
            if len(rows) > 10:
                lines.append(f"... and {len(rows) - 10} more confirmed record(s).")
        widgets.set_text(self.intel_text, "\n".join(lines))
        self.intel_text.configure(state="disabled")
        self.sync_live()
