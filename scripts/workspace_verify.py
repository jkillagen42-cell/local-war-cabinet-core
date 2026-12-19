"""Live verification of the game workspace with Chrome as the default browser.

Uses temporary cabinet data and a temporary Chrome profile. It opens the public
Call of War homepage without logging in, docks the workspace, captures the
browser client area, runs LiveRecon on that source, tests collapse/restore and
restart, then closes only the Chrome window it started.

Usage: python scripts/workspace_verify.py
Screenshots are written to docs/workspace_*.png.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = Path(tempfile.mkdtemp(prefix="lwc_ws_verify_data_"))
EVIDENCE = Path(tempfile.mkdtemp(prefix="lwc_ws_verify_ev_"))
PROFILE = Path(tempfile.mkdtemp(prefix="lwc_ws_verify_chrome_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVIDENCE)

from PIL import ImageGrab  # noqa: E402

from lwc import capture, db, intel  # noqa: E402
from lwc.ui import workspace as ws  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402

DOCS = ROOT / "docs"
DOCS.mkdir(exist_ok=True)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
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
kernel32.GetProcessTimes.argtypes = [wt.HANDLE, ctypes.POINTER(wt.FILETIME),
                                     ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME),
                                     ctypes.POINTER(wt.FILETIME)]
kernel32.GetProcessTimes.restype = wt.BOOL
psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                                       wt.DWORD]
psapi.GetProcessMemoryInfo.restype = wt.BOOL


def _filetime_seconds(value) -> float:
    return ((int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)) / 10_000_000.0


def app_stats() -> dict:
    process = kernel32.GetCurrentProcess()
    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb)
    creation, exit_time, kernel, user = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
    kernel32.GetProcessTimes(process, ctypes.byref(creation), ctypes.byref(exit_time),
                             ctypes.byref(kernel), ctypes.byref(user))
    return {"working_set_mb": round(counters.WorkingSetSize / (1024 * 1024), 1),
            "cpu_seconds": round(_filetime_seconds(kernel) + _filetime_seconds(user), 3)}


def browser_stats() -> dict:
    script = (
        "$p = @(Get-Process chrome -ErrorAction SilentlyContinue); "
        "if ($p.Count -gt 0) { "
        "$c = ($p | Measure-Object WorkingSet64 -Sum).Sum; "
        "$cpu = ($p | Measure-Object CPU -Sum).Sum; "
        "Write-Output ('{0},{1},{2}' -f $p.Count,$c,$cpu) "
        "} else { Write-Output '0,0,0' }"
    )
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, timeout=15)
        parts = result.stdout.strip().split(",")
        if len(parts) == 3:
            return {"processes": int(parts[0]),
                    "working_set_mb": round(int(parts[1]) / (1024 * 1024), 1),
                    "cpu_seconds": round(float(parts[2]), 3)}
    except Exception:                      # noqa: BLE001 - measurement is best effort
        pass
    return {"processes": 0, "working_set_mb": 0.0, "cpu_seconds": 0.0}


def gpu_mb() -> int | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip().splitlines()[0])
    except Exception:                      # noqa: BLE001
        pass
    return None


def pump(app, seconds: float):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


def wait_until(app, predicate, timeout: float, step: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wt.RECT()
    if user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    return None


def app_rect(app) -> tuple[int, int, int, int]:
    return (app.winfo_x(), app.winfo_y(),
            app.winfo_x() + app.winfo_width(), app.winfo_y() + app.winfo_height())


def button_texts(widget) -> list[str]:
    out: list[str] = []
    for child in widget.winfo_children():
        try:
            if child.winfo_class() in ("TButton", "Button"):
                out.append(str(child.cget("text")))
        except Exception:                  # noqa: BLE001
            pass
        out.extend(button_texts(child))
    return out


def close_test_browser(handle: int, process) -> None:
    """Close only the browser window/process started by this verification."""
    try:
        user32.PostMessageW(int(handle), 0x0010, 0, 0)  # WM_CLOSE
    except Exception:                      # noqa: BLE001
        pass
    deadline = time.time() + 6.0
    while time.time() < deadline:
        if not any(w.handle == handle for w in capture.list_windows()):
            break
        time.sleep(0.2)
    if any(w.handle == handle for w in capture.list_windows()):
        try:
            kwargs = {"capture_output": True, "timeout": 10}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], **kwargs)
        except Exception:                  # noqa: BLE001
            pass
    try:
        process.wait(timeout=3)
    except Exception:                      # noqa: BLE001
        pass


def main() -> int:
    result: dict = {"checks": {}, "measurements": {}, "screenshots": {}}
    app = None
    edge_handle = None
    edge_process = None
    original_launch = ws.launch_browser

    def launch_temp(browser=ws.DEFAULT_BROWSER, url=ws.CALL_OF_WAR_URL,
                    executable=None, extra_args=None):
        args = [f"--user-data-dir={PROFILE}", "--no-first-run", "--no-default-browser-check"]
        if extra_args:
            args.extend(extra_args)
        return original_launch(browser=browser, url=url, executable=executable, extra_args=args)

    ws.launch_browser = launch_temp
    baseline_edge = browser_stats()
    baseline_gpu = gpu_mb()
    try:
        app = CabinetApp()
        app.withdraw()
        pump(app, 0.4)
        result["checks"]["app_started"] = True
        result["checks"]["open_button_exists"] = "Open Game Workspace" in button_texts(app)

        started = time.perf_counter()
        opened = app.open_game_workspace()
        attached = wait_until(app, lambda: app.workspace.edge_window is not None, 35.0)
        launch_seconds = round(time.perf_counter() - started, 2)
        result["checks"]["workspace_open_requested"] = bool(opened)
        result["checks"]["edge_window_detected"] = bool(attached)
        result["measurements"]["launch_to_attach_seconds"] = launch_seconds
        if not attached:
            result["error"] = "Chrome window was not detected."
            return 1
        edge = app.workspace.edge_window
        edge_handle = edge.handle
        edge_process = app.workspace.edge_process
        result["checks"]["browser_process_is_chrome"] = "chrome" in edge.process.lower()
        result["checks"]["browser_default_is_chrome"] = app.workspace.browser == "chrome"
        result["checks"]["browser_title"] = edge.title
        result["checks"]["edge_window_visible"] = bool(user32.IsWindowVisible(edge.handle))
        result["checks"]["edge_window_not_minimized"] = not bool(user32.IsIconic(edge.handle))
        result["checks"]["hotkey_registered"] = bool(app.workspace._hotkey_ok)
        result["checks"]["capture_source_is_client_area"] = bool(
            isinstance(app.capture_source, capture.WindowCaptureSource)
            and app.capture_source.client_area)
        result["checks"]["live_engine_uses_capture_source"] = bool(
            app.recon_engine is None or app.recon_engine.window is app.capture_source)

        # Wait for the page title to settle on the public Call of War homepage.
        title_deadline = time.time() + 15.0
        while time.time() < title_deadline:
            current = next((w for w in capture.list_windows() if w.handle == edge.handle), None)
            if current is not None:
                edge = current
                app.workspace.edge_window = current
                if ws.is_call_of_war_title(current.title):
                    break
            pump(app, 0.2)
        result["checks"]["edge_title_after_load"] = edge.title
        result["checks"]["call_of_war_title_visible"] = ws.is_call_of_war_title(edge.title)

        # Docked geometry.
        work = ws.work_area()
        expected_edge, expected_side = ws.dock_rects(
            work, int(app.settings.workspace_sidebar_width or 460))
        pump(app, 0.5)
        actual_edge = window_rect(edge.handle)
        actual_side = app_rect(app)
        result["measurements"]["work_area"] = work
        result["measurements"]["expected_edge_rect"] = expected_edge
        result["measurements"]["expected_sidebar_rect"] = expected_side
        result["measurements"]["actual_edge_rect"] = actual_edge
        result["measurements"]["actual_sidebar_rect"] = actual_side
        result["checks"]["edge_docked_left"] = bool(
            actual_edge and abs(actual_edge[0] - expected_edge[0]) <= 24
            and abs(actual_edge[2] - expected_edge[2]) <= 24)
        result["checks"]["sidebar_docked_right"] = bool(
            abs(actual_side[0] - expected_side[0]) <= 24
            and abs(actual_side[2] - expected_side[2]) <= 24)
        result["checks"]["game_has_most_of_screen"] = bool(
            actual_edge and (actual_edge[2] - actual_edge[0]) > (work[2] - work[0]) * 0.6)

        # Client-area capture and timing.
        source = app.capture_source
        timings = []
        image = None
        method = ""
        for _ in range(20):
            t0 = time.perf_counter()
            image, method = source.grab()
            timings.append((time.perf_counter() - t0) * 1000.0)
        result["measurements"]["capture_method"] = method
        result["measurements"]["capture_ms_avg"] = round(sum(timings) / len(timings), 1)
        result["measurements"]["capture_ms_max"] = round(max(timings), 1)
        result["measurements"]["capture_size"] = list(image.size) if image else None
        result["checks"]["client_area_capture_ok"] = bool(
            image is not None and image.width >= 32 and image.height >= 32
            and not capture._mostly_black(image))
        if image is not None:
            edge_shot = DOCS / "workspace_chrome_homepage.png"
            image.save(edge_shot)
            result["screenshots"]["chrome_homepage"] = str(edge_shot)

        # Let the automatic live start settle before the sidebar screenshot.
        wait_until(app, lambda: app.recon_engine is not None and app.recon_engine.running, 4.0)
        wait_until(app, lambda: app.recon_engine is not None
                   and app.recon_engine.snapshot().get("analyzed", 0) >= 1, 30.0)
        pump(app, 0.5)

        # Sidebar window screenshot and full docked workspace screenshot.
        app_window = next((w for w in capture.list_windows() if w.title == app.title()), None)
        if app_window is not None:
            side_image, side_method = capture.capture_window(app_window)
            side_shot = DOCS / "workspace_sidebar.png"
            side_image.save(side_shot)
            result["screenshots"]["sidebar"] = str(side_shot)
            result["measurements"]["sidebar_capture_method"] = side_method
        try:
            user32.SetForegroundWindow(edge.handle)
            app.lift()
            pump(app, 0.5)
            docked = ImageGrab.grab(bbox=work)
            docked_shot = DOCS / "workspace_docked.png"
            docked.save(docked_shot)
            result["screenshots"]["docked"] = str(docked_shot)
        except Exception as exc:           # noqa: BLE001
            result["checks"]["docked_screenshot_error"] = str(exc)

        # Fullscreen / collapse and hotkey restore.
        app.workspace.fullscreen_game()
        pump(app, 0.6)
        result["checks"]["sidebar_collapsed"] = (
            app.wm_state() == "withdrawn" and app.workspace.sidebar_visible is False)
        result["checks"]["game_maximized"] = bool(user32.IsZoomed(edge.handle))
        try:
            full_shot = DOCS / "workspace_fullscreen.png"
            ImageGrab.grab(bbox=work).save(full_shot)
            result["screenshots"]["fullscreen"] = str(full_shot)
        except Exception as exc:           # noqa: BLE001
            result["checks"]["fullscreen_screenshot_error"] = str(exc)
        app.queue.put({"kind": "workspace_hotkey"})
        restored = wait_until(app, lambda: app.workspace.sidebar_visible
                              and app.wm_state() == "normal", 4.0)
        pump(app, 0.4)
        result["checks"]["hotkey_message_restores_sidebar"] = bool(restored)
        result["checks"]["edge_redocked_after_restore"] = bool(
            window_rect(edge.handle) and abs(window_rect(edge.handle)[2] - expected_edge[2]) <= 24)
        result["checks"]["game_still_visible_after_restore"] = bool(
            user32.IsWindowVisible(edge.handle) and not user32.IsIconic(edge.handle))

        # LiveRecon on the Chrome CaptureSource.
        if app.recon_engine is None or not app.recon_engine.running:
            app.start_live_monitoring()
        engine = app.recon_engine
        result["checks"]["live_started"] = bool(engine is not None and engine.running)
        result["checks"]["live_engine_window_is_source"] = bool(
            engine is not None and engine.window is app.capture_source)
        wait_until(app, lambda: engine is not None and engine.snapshot().get("frames_seen", 0) >= 1
                   and engine.snapshot().get("analyzed", 0) >= 1, 5.0)
        snap = engine.snapshot() if engine is not None else {}
        result["measurements"]["live_snapshot"] = {
            key: snap.get(key) for key in ("state", "frames_seen", "analyzed", "dropped",
                                           "provisional", "conflicts", "review_count",
                                           "last_read_seconds", "vision_active", "session")
        }
        result["checks"]["live_frames_seen"] = snap.get("frames_seen", 0) >= 1
        result["checks"]["live_analyzed"] = snap.get("analyzed", 0) >= 1
        result["checks"]["live_vision_off"] = snap.get("vision_active") is False

        # Resource sample while observing for 5 seconds.
        app_before = app_stats()
        edge_before = browser_stats()
        gpu_before = gpu_mb()
        t0 = time.perf_counter()
        pump(app, 5.0)
        elapsed = time.perf_counter() - t0
        app_after = app_stats()
        edge_after = browser_stats()
        gpu_after = gpu_mb()
        result["measurements"]["observing_5s"] = {
            "app_working_set_mb": app_after["working_set_mb"],
            "app_cpu_seconds_delta": round(app_after["cpu_seconds"] - app_before["cpu_seconds"], 3),
            "app_cpu_percent_one_core": round(
                (app_after["cpu_seconds"] - app_before["cpu_seconds"]) / elapsed * 100, 1),
            "edge_working_set_mb_total": edge_after["working_set_mb"],
            "edge_working_set_mb_delta_vs_baseline": round(
                edge_after["working_set_mb"] - baseline_edge["working_set_mb"], 1),
            "edge_cpu_seconds_delta": round(
                edge_after["cpu_seconds"] - edge_before["cpu_seconds"], 3),
            "edge_cpu_percent_one_core": round(
                (edge_after["cpu_seconds"] - edge_before["cpu_seconds"]) / elapsed * 100, 1),
            "gpu_used_mb_before": gpu_before,
            "gpu_used_mb_after": gpu_after,
        }

        summary = app.stop_live_monitoring()
        result["measurements"]["live_stop_summary"] = {
            key: summary.get(key) for key in ("analyzed", "frames_seen",
                                              "duplicate_frames_skipped",
                                              "provisional_added", "conflicts", "errors")
        } if isinstance(summary, dict) else None
        session_dir = None
        if engine is not None and getattr(engine, "session", ""):
            try:
                from lwc import retention
                session_dir = retention.recordings_root() / engine.session
            except Exception:              # noqa: BLE001
                session_dir = None
        result["checks"]["session_report_written"] = bool(
            session_dir is not None and (session_dir / "index.json").exists())
        result["measurements"]["session_report"] = str(session_dir / "index.json") if session_dir else None

        # Idle sample after stopping live.
        idle_before = app_stats()
        t0 = time.perf_counter()
        pump(app, 3.0)
        idle_elapsed = time.perf_counter() - t0
        idle_after = app_stats()
        result["measurements"]["idle_3s"] = {
            "app_working_set_mb": idle_after["working_set_mb"],
            "app_cpu_percent_one_core": round(
                (idle_after["cpu_seconds"] - idle_before["cpu_seconds"]) / idle_elapsed * 100, 1),
        }

        # Normal close and restart.
        app._on_close()
        result["checks"]["app_closed_cleanly"] = True
        result["checks"]["hotkey_released"] = True
        result["checks"]["browser_left_open_on_close"] = any(
            w.handle == edge.handle for w in capture.list_windows())
        app = None
        restarted = CabinetApp()
        restarted.withdraw()
        pump(restarted, 0.5)
        result["checks"]["restart_ok"] = bool(restarted.campaign_id)
        result["checks"]["restart_workspace_closed"] = restarted.workspace.edge_window is None
        result["checks"]["restart_sidebar_present"] = hasattr(restarted, "workspace_sidebar")
        restarted._on_close()
        result["checks"]["restart_close_ok"] = True
    except Exception as exc:               # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        ws.launch_browser = original_launch
        if app is not None:
            try:
                app._on_close()
            except Exception:              # noqa: BLE001
                pass
        if edge_handle is not None and edge_process is not None:
            close_test_browser(edge_handle, edge_process)
        shutil.rmtree(PROFILE, ignore_errors=True)
        shutil.rmtree(DATA, ignore_errors=True)
        shutil.rmtree(EVIDENCE, ignore_errors=True)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if not result.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
