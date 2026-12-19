"""Checks for the game workspace (Chrome default, Edge and Steam) and CaptureSource."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import capture, db, intel  # noqa: E402
from lwc.live import LiveRecon  # noqa: E402
from lwc.ui import workspace as ws  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def pump(app, seconds: float = 0.3):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


def test_capture_source_delegates_and_client_area():
    window = capture.WindowInfo(101, "Call of War", "msedge.exe", (0, 0, 800, 600))
    source = capture.WindowCaptureSource(window, client_area=False)
    check("source exposes the window label", source.label() == window.label())
    check("source exposes the window size", source.size == (800, 600))
    check("source exposes the window handle", source.handle == 101)

    original_print = capture._capture_printwindow
    original_rect = capture.client_rect
    original_screen = capture._capture_screen_crop
    original_window_rect = capture.window_rect
    try:
        capture.window_rect = lambda item: (0, 0, 1000, 800)
        check("source reads the current window size after a move", source.size == (1000, 800),
              str(source.size))
        check("source label uses the current window size", "1000x800" in source.label(),
              source.label())
        capture.window_rect = original_window_rect
        capture._capture_printwindow = lambda hwnd, width, height: Image.new(
            "RGB", (width, height), (40, 50, 60))
        image, method = capture.capture_window(source)
        check("capture_window accepts a CaptureSource", image.size == (800, 600))
        check("window source uses PrintWindow", method == "PrintWindow", method)

        client = capture.WindowCaptureSource(window, client_area=True)
        capture.client_rect = lambda item: (0, 100, 800, 600)
        image, method = client.grab()
        check("client-area capture crops the title bar", image.size == (800, 500),
              str(image.size))
        check("client-area capture reports its method", method == "PrintWindow client", method)

        capture._capture_printwindow = lambda *args: None
        capture._capture_screen_crop = lambda rect: Image.new(
            "RGB", (rect[2] - rect[0], rect[3] - rect[1]), (40, 50, 60))
        image, method = client.grab()
        check("client-area capture falls back to a screen crop", image.size == (800, 500),
              str(image.size))
        check("fallback client capture reports its method", method == "screen crop client",
              method)

        client.is_minimized = lambda: True
        check("is_minimized delegates to a CaptureSource", capture.is_minimized(client) is True)
        capture._capture_screen_crop = original_screen
        try:
            screen_shot = capture._capture_screen_crop((0, 0, 64, 64))
            check("screen crop fallback returns an image", screen_shot.size == (64, 64),
                  str(screen_shot.size))
        except Exception as exc:             # noqa: BLE001
            check("screen crop fallback returns an image", False,
                  f"{type(exc).__name__}: {exc}")
    finally:
        capture._capture_printwindow = original_print
        capture.client_rect = original_rect
        capture._capture_screen_crop = original_screen
        capture.window_rect = original_window_rect


def test_edge_launch_and_detection():
    calls = []

    class FakeProc:
        pass

    original_popen = ws.subprocess.Popen
    ws.subprocess.Popen = lambda args, **kwargs: calls.append((args, kwargs)) or FakeProc()
    try:
        ws.launch_edge(executable="C:/Edge/msedge.exe")
    finally:
        ws.subprocess.Popen = original_popen
    check("Edge launch starts one process", len(calls) == 1, str(calls))
    args = calls[0][0] if calls else []
    check("Edge launch opens the official Call of War URL",
          args == ["C:/Edge/msedge.exe", "--app=https://www.callofwar.com/"], str(args))
    joined = " ".join(args).lower()
    check("Edge launch adds no login or automation flags",
          not any(flag in joined for flag in ("remote-debugging", "user-data-dir", "password",
                                              "login", "automation")), joined)

    temp_edge = Path(tempfile.mkdtemp(prefix="lwc_edge_")) / "msedge.exe"
    temp_edge.write_bytes(b"")
    original_env = os.environ.get("LWC_EDGE_PATH")
    os.environ["LWC_EDGE_PATH"] = str(temp_edge)
    try:
        check("Edge executable override is honoured",
              ws.find_edge_executable() == str(temp_edge), str(ws.find_edge_executable()))
    finally:
        if original_env is None:
            os.environ.pop("LWC_EDGE_PATH", None)
        else:
            os.environ["LWC_EDGE_PATH"] = original_env

    windows = [
        capture.WindowInfo(1, "Steam", "steam.exe", (0, 0, 800, 600)),
        capture.WindowInfo(2, "Call of War", "msedge.exe", (0, 0, 800, 600)),
    ]
    original_list = capture.list_windows
    capture.list_windows = lambda: list(windows)
    try:
        found = ws.find_edge_window_once(require_title=True)
        check("Edge Call of War window is detected", found is not None and found.handle == 2,
              str(found))
        check("old Edge windows are ignored when a new one is expected",
              ws.find_edge_window_once(before_handles={2}, require_title=False) is None)
        windows.append(capture.WindowInfo(3, "Call of War - Edge", "msedge.exe",
                                          (0, 0, 900, 600)))
        found = ws.find_edge_window_once(before_handles={2}, require_title=False)
        check("new Edge window is preferred", found is not None and found.handle == 3, str(found))
    finally:
        capture.list_windows = original_list


def _hidden_flag(kwargs: dict) -> bool:
    flags = int(kwargs.get("creationflags", 0) or 0)
    return bool(flags & getattr(ws.subprocess, "CREATE_NO_WINDOW", 0))


def test_browser_selection_and_chrome_launch():
    from lwc.config import Settings
    settings = Settings()
    check("Chrome is the default workspace browser", settings.workspace_browser == "chrome",
          settings.workspace_browser)
    check("Chrome, Edge and Steam stay available",
          ws.BROWSER_IDS == ("chrome", "edge", "steam"), str(ws.BROWSER_IDS))
    check("unknown browser names fall back to Chrome",
          ws.normalize_browser("firefox") == "chrome" and ws.normalize_browser("edge") == "edge",
          f"{ws.normalize_browser('firefox')} {ws.normalize_browser('edge')}")

    calls = []

    class FakeProc:
        pass

    original_popen = ws.subprocess.Popen
    ws.subprocess.Popen = lambda args, **kwargs: calls.append((args, kwargs)) or FakeProc()
    try:
        ws.launch_chrome(executable="C:/Chrome/chrome.exe")
        ws.launch_browser("edge", executable="C:/Edge/msedge.exe")
        ws.launch_browser("steam", executable="C:/Steam/steam.exe")
    finally:
        ws.subprocess.Popen = original_popen
    check("Chrome, Edge and Steam each start one process", len(calls) == 3, str(calls))
    if len(calls) == 3:
        chrome_args, chrome_kwargs = calls[0]
        edge_args, edge_kwargs = calls[1]
        steam_args, steam_kwargs = calls[2]
        check("Chrome launch opens the Call of War app window",
              chrome_args == ["C:/Chrome/chrome.exe", "--app=https://www.callofwar.com/"],
              str(chrome_args))
        check("Edge alternative still opens the Call of War app window",
              edge_args == ["C:/Edge/msedge.exe", "--app=https://www.callofwar.com/"],
              str(edge_args))
        check("Steam alternative launches Call of War through Steam",
              steam_args == ["C:/Steam/steam.exe", "-applaunch", "672680"], str(steam_args))
        for label, args, kwargs in (("Chrome", chrome_args, chrome_kwargs),
                                    ("Edge", edge_args, edge_kwargs),
                                    ("Steam", steam_args, steam_kwargs)):
            joined = " ".join(args).lower()
            check(f"{label} launch adds no login, profile or automation flags",
                  not any(flag in joined for flag in ("remote-debugging", "user-data-dir",
                                                      "profile-directory", "incognito", "password",
                                                      "login", "automation")), joined)
            check(f"{label} launch keeps the helper process hidden",
                  (os.name != "nt") or _hidden_flag(kwargs), str(kwargs))

    temp_dir = Path(tempfile.mkdtemp(prefix="lwc_browsers_"))
    fake_chrome = temp_dir / "chrome.exe"
    fake_edge = temp_dir / "msedge.exe"
    fake_steam = temp_dir / "steam.exe"
    for path in (fake_chrome, fake_edge, fake_steam):
        path.write_bytes(b"")
    keys = {"LWC_CHROME_PATH": str(fake_chrome), "LWC_EDGE_PATH": str(fake_edge),
            "LWC_STEAM_PATH": str(fake_steam)}
    original = {key: os.environ.get(key) for key in keys}
    os.environ.update(keys)
    try:
        detected = ws.detect_installed_browsers()
        check("installed browsers are detected automatically",
              detected.get("chrome") == str(fake_chrome)
              and detected.get("edge") == str(fake_edge)
              and detected.get("steam") == str(fake_steam), str(detected))
    finally:
        for key, value in original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    original_finder = ws.find_browser_executable
    ws.find_browser_executable = lambda browser: None
    try:
        ws.launch_browser("chrome")
        missing_raised = False
    except FileNotFoundError:
        missing_raised = True
    finally:
        ws.find_browser_executable = original_finder
    check("missing browser gives a clear error", missing_raised)


def test_chrome_and_steam_window_detection():
    windows = [
        capture.WindowInfo(11, "YouTube", "chrome.exe", (0, 0, 800, 600)),
        capture.WindowInfo(12, "Call of War", "msedge.exe", (0, 0, 800, 600)),
        capture.WindowInfo(13, "Call of War", "chrome.exe", (0, 0, 900, 600)),
        capture.WindowInfo(14, "Call of War", "ww2.exe", (0, 0, 900, 600)),
        capture.WindowInfo(15, "Steam", "steam.exe", (0, 0, 900, 600)),
    ]
    original_list = capture.list_windows
    capture.list_windows = lambda: list(windows)
    try:
        found = ws.find_chrome_window_once(require_title=True)
        check("Chrome Call of War window is detected",
              found is not None and found.handle == 13, str(found))
        check("Chrome detection ignores other Chrome windows and Edge",
              ws.find_chrome_window_once(before_handles={11, 13}, require_title=False) is None)
        windows.append(capture.WindowInfo(16, "Call of War", "chrome.exe", (0, 0, 900, 600)))
        found = ws.find_chrome_window_once(before_handles={11, 13}, require_title=False)
        check("new Chrome window is preferred", found is not None and found.handle == 16, str(found))
        found = ws.find_browser_window_once("steam", require_title=True)
        check("Steam Call of War window is detected",
              found is not None and found.handle == 14, str(found))
        found = ws.find_browser_window_once("edge", require_title=True)
        check("Edge alternative is still detected", found is not None and found.handle == 12, str(found))
    finally:
        capture.list_windows = original_list


def test_dock_rects_and_work_area():
    edge, side = ws.dock_rects((0, 0, 1920, 1040), 460)
    check("1920 workspace gives the game most of the screen",
          edge == (0, 0, 1460, 1040) and side == (1460, 0, 1920, 1040),
          f"{edge} {side}")
    edge, side = ws.dock_rects((0, 0, 1024, 768), 460)
    check("small workspace keeps both panes usable",
          edge[2] - edge[0] >= 640 and side[2] - side[0] >= 320
          and edge[2] == side[0] and side[2] == 1024, f"{edge} {side}")
    area = ws.work_area()
    check("work area is a valid rectangle", area[2] > area[0] and area[3] > area[1], str(area))


def test_live_engine_accepts_capture_source():
    path = Path(tempfile.mkdtemp(prefix="lwc_ws_db_")) / "cabinet.db"
    db.init_db(path=path)
    cid = db.create_campaign("Workspace source", "call_of_war", path=path)
    window = capture.WindowInfo(202, "Call of War", "msedge.exe", (0, 0, 800, 600))
    source = capture.WindowCaptureSource(window, client_area=True)
    source.is_minimized = lambda: False
    source.grab = lambda: (Image.new("RGB", (320, 200), (30, 40, 50)), "fake client")
    rec_root = Path(tempfile.mkdtemp(prefix="lwc_ws_rec_"))

    def reader(path_value, tesseract_cmd="tesseract"):
        return {"path": str(path_value), "screen": "unknown", "label": "Unknown",
                "confidence": 0.0, "text": "", "reader": "fake", "seconds": 0.01}

    engine = LiveRecon(cid, window=source, root=rec_root, interval=0.4, settle_seconds=0.05,
                       db_path=path, reader=reader, auto_pause_minimized=True)
    check("LiveRecon accepts a CaptureSource", engine.window is source)
    check("LiveRecon reads the source label", engine._window_label_text() == source.label(),
          engine._window_label_text())
    check("LiveRecon asks the source about minimised state", engine._is_minimized() is False)
    try:
        check("LiveRecon starts with a CaptureSource", engine.start() is True)
        deadline = time.time() + 6.0
        while time.time() < deadline and engine.snapshot().get("analyzed", 0) < 1:
            time.sleep(0.05)
        check("LiveRecon analyses a frame from the CaptureSource",
              engine.snapshot().get("analyzed", 0) >= 1, str(engine.snapshot()))
    finally:
        engine.stop()


def test_workspace_sidebar_ui_and_attach():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_ws_ui_")
    db.init_db()
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    pump(app, 0.4)
    sidebar = app.workspace_sidebar
    try:
        check("sidebar has live controls",
              sidebar.start_button.cget("text") == "Start live"
              and sidebar.pause_button.cget("text") == "Pause"
              and sidebar.resume_button.cget("text") == "Resume"
              and sidebar.stop_button.cget("text") == "Stop live")
        nav_texts = [child.cget("text") for child in app.workspace_nav.winfo_children()
                     if child.winfo_class() in ("TButton", "Button")]
        check("workspace navigation has collapse, fullscreen and restore controls",
              {"Collapse", "Fullscreen", "Restore"} <= set(nav_texts), str(nav_texts))
        sidebar.sync_live({"state": "observing", "session": "s1", "provisional": 2,
                           "conflicts": 1, "review_count": 3, "last_read_seconds": 0.4})
        status = sidebar.live_status.cget("text")
        check("sidebar shows live state and AI vision off",
              "observing" in status and "AI vision: off" in status, status)
        check("sidebar shows provisional, conflicts and review counts",
              "Provisional: 2" in sidebar.live_counts.cget("text")
              and "Conflicts: 1" in sidebar.live_counts.cget("text")
              and "Review: 3" in sidebar.live_counts.cget("text"),
              sidebar.live_counts.cget("text"))
        check("sidebar live buttons follow state",
              str(sidebar.start_button.cget("state")) == "disabled"
              and str(sidebar.pause_button.cget("state")) == "normal"
              and str(sidebar.resume_button.cget("state")) == "disabled"
              and str(sidebar.stop_button.cget("state")) == "normal")
        sidebar.question_var.set("What should I produce next?")
        sidebar.ask()
        check("sidebar advisor chat reports missing intelligence",
              "Collect intelligence first" in sidebar.answer_label.cget("text"),
              sidebar.answer_label.cget("text"))
        check("Settings has a browser selector with Chrome as default",
              hasattr(app, "workspace_browser_box")
              and str(app.workspace_browser_box.cget("state")) == "readonly"
              and app.workspace_browser_var.get() == "Google Chrome",
              app.workspace_browser_var.get())
        values = [str(value) for value in app.workspace_browser_box.cget("values")]
        check("browser selector offers Chrome, Edge and Steam",
              {"Google Chrome", "Microsoft Edge", "Steam"} <= set(values), str(values))
        for label in ("Microsoft Edge", "Steam", "Google Chrome"):
            if label in values:
                app.workspace_browser_var.set(label)
                app._save_workspace_browser()
                expected = next((browser for browser, name in ws.BROWSER_LABELS.items()
                                 if name == label), "chrome")
                check(f"browser selector saves {label}",
                      app.settings.workspace_browser == expected,
                      app.settings.workspace_browser)
        app.workspace_browser_var.set("Google Chrome")
        app._save_workspace_browser()

        app.settings.workspace_auto_start_live = False
        original_move = ws.move_window
        original_work = ws.work_area
        original_max = ws.maximize_window
        ws.move_window = lambda hwnd, rect: True
        ws.work_area = lambda: (0, 0, 1600, 900)
        ws.maximize_window = lambda hwnd: True
        app.workspace._start_hotkey = lambda: None
        fake = capture.WindowInfo(9999, "Call of War", "chrome.exe", (0, 0, 1000, 800))
        try:
            app.workspace._attach(fake)
            check("workspace attaches the Chrome window", app.workspace.edge_window is not None
                  and app.workspace.edge_window.handle == 9999)
            check("workspace detects the attached browser", app.workspace.browser == "chrome",
                  app.workspace.browser)
            check("workspace uses client-area capture for Chrome",
                  isinstance(app.capture_source, capture.WindowCaptureSource)
                  and app.capture_source.client_area is True)
            check("workspace selects the Chrome window in the cabinet",
                  app.selected_window is not None and app.selected_window.handle == 9999)
            check("workspace opens the Game Sidebar tab",
                  app.notebook.select() == str(app.workspace_sidebar_tab),
                  app.notebook.select())
            check("workspace hides nonessential tabs in the narrow sidebar",
                  str(app.notebook.tab(0, "state")) == "hidden"
                  and str(app.notebook.tab(9, "state")) == "normal")
            check("workspace navigation bar is packed",
                  app.workspace_nav.winfo_manager() == "pack")
            engine = app._ensure_recon_engine()
            check("shared LiveRecon receives the CaptureSource", engine.window is app.capture_source)
            app.workspace.collapse_sidebar()
            pump(app, 0.1)
            check("sidebar collapses", app.workspace.sidebar_visible is False)
            app.workspace.restore_sidebar()
            pump(app, 0.1)
            check("sidebar restores", app.workspace.sidebar_visible is True)
        finally:
            ws.move_window = original_move
            ws.work_area = original_work
            ws.maximize_window = original_max
            app.workspace.shutdown()
    finally:
        app._on_close()


def main() -> int:
    for test in (test_capture_source_delegates_and_client_area, test_edge_launch_and_detection,
                 test_browser_selection_and_chrome_launch, test_chrome_and_steam_window_detection,
                 test_dock_rects_and_work_area, test_live_engine_accepts_capture_source,
                 test_workspace_sidebar_ui_and_attach):
        try:
            test()
        except Exception as exc:             # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:12]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
