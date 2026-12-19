"""Open the real app window, inspect the Intelligence Center and save a screenshot.

Uses temporary data and evidence folders, so the user's campaign data is not
touched. It never clicks in any game window. The M1 report button is used with
an empty temporary evidence folder, which shows the "no confirmed cases" text.

Usage: python scripts/m1_gui_check.py [screenshot.png]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = Path(tempfile.mkdtemp(prefix="lwc_gui_data_"))
EVIDENCE_DIR = Path(tempfile.mkdtemp(prefix="lwc_gui_evidence_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVIDENCE_DIR)

from lwc import capture  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402


def gpu_used_mb() -> int | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip().splitlines()[0])
    except Exception:                            # noqa: BLE001 - helper only
        pass
    return None


def button_texts(widget) -> list[str]:
    out: list[str] = []
    for child in widget.winfo_children():
        try:
            if child.winfo_class() in ("TButton", "Button"):
                out.append(str(child.cget("text")))
        except tk.TclError:
            pass
        out.extend(button_texts(child))
    return out


def pump(app, seconds: float):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def main() -> int:
    shot = (Path(sys.argv[1]) if len(sys.argv) > 1
            else Path(tempfile.gettempdir()) / "lwc_m1_gui.png")
    before = gpu_used_mb()
    app = CabinetApp()
    try:
        app.geometry("1380x900+30+20")
        pump(app, 1.0)
        app.notebook.select(1)
        pump(app, 0.8)
        center = app.intel_center
        labels = button_texts(center)
        started = time.perf_counter()
        for _ in range(40):
            app.update()
        responsive_ms = round((time.perf_counter() - started) / 40 * 1000, 1)

        # Show a long raw OCR text in the review panel to check the overflow fix.
        long_text = "PROVINCE ADMINISTRATION\n" + "\n".join(
            f"raw OCR line {i} " + "noise " * 8 for i in range(60))
        center.pending.append({
            "path": "", "screen": "province_admin", "label": "Province Administration",
            "confidence": 0.9, "status": "pending", "session": "gui", "frame": 3,
            "records": [{"kind": "province", "subject": "Chicago", "attribute": "morale",
                         "value": "80%", "confidence": 0.75}],
            "table": {"status": "read", "rows": 10, "candidate_rows": 10,
                      "skipped_rows": 0, "reason": ""},
            "text": long_text,
        })
        center._render_pending()
        center.pending_tree.selection_set("0")
        center._select_pending()
        pump(app, 0.4)
        review_text = center.review_status.cget("text")
        right_panel = center.review_status.master
        review_bottom = center.review_status.winfo_y() + center.review_status.winfo_height()
        overflow_free = review_bottom <= right_panel.winfo_height() + 1

        window = next(w for w in capture.list_windows() if w.title == app.title())
        image, method = capture.capture_window(window)
        image.save(shot)

        # Open the cleanup preview (read only, nothing deleted).
        center.cleanup_button.invoke()
        pump(app, 0.4)
        cleanup_dialog = None
        for child in center.winfo_children():
            if isinstance(child, tk.Toplevel):
                cleanup_dialog = child
        cleanup_text = ""
        if cleanup_dialog is not None:
            for child in cleanup_dialog.winfo_children():
                if isinstance(child, tk.Text):
                    cleanup_text = child.get("1.0", "end").strip()
                    break
            cleanup_dialog.destroy()
        pump(app, 0.3)

        # Use the new report button on the empty temporary evidence folder.
        center.m1_button.invoke()
        deadline = time.time() + 8
        dialog = None
        while time.time() < deadline:
            app.update()
            time.sleep(0.05)
            dialogs = [child for child in center.winfo_children()
                       if isinstance(child, tk.Toplevel)]
            if dialogs and not center._m1_busy:
                dialog = dialogs[0]
                break
        report_text = ""
        if dialog is not None:
            for child in dialog.winfo_children():
                if isinstance(child, tk.Text):
                    report_text = child.get("1.0", "end").strip()
                    break
            dialog.destroy()
        pump(app, 0.5)
        after = gpu_used_mb()
        required = ["M1 accuracy report", "Save as test case", "Group selected",
                    "Start Intelligence Recording", "Stop & Analyze", "Cancel",
                    "Upload screenshots", "Paste image", "Capture current screen",
                    "Approve and save", "Approve all", "Read with AI", "Discard",
                    "Clean up recordings", "Start live", "Pause", "Resume", "Stop live"]
        result = {
            "window_title": app.title(),
            "window_size": list(image.size),
            "capture_method": method,
            "screenshot": str(shot),
            "buttons_found": labels,
            "buttons_missing": [name for name in required if name not in labels],
            "responsive_ms_per_update": responsive_ms,
            "gpu_used_mb_before": before,
            "gpu_used_mb_after": after,
            "live_status_text": center.live_status.cget("text"),
            "live_last_text": center.live_last.cget("text"),
            "live_vision_off": "AI vision: off" in center.live_status.cget("text"),
            "review_status_text": review_text,
            "review_status_one_line": "\n" not in review_text and len(review_text) <= 170,
            "review_status_bottom": review_bottom,
            "right_panel_height": right_panel.winfo_height(),
            "review_overflow_free": overflow_free,
            "raw_text_height": center.raw_text.winfo_height(),
            "cleanup_preview_opened": cleanup_dialog is not None,
            "cleanup_preview_text": cleanup_text[:500],
            "m1_report_window_opened": dialog is not None,
            "m1_report_text": report_text[:400],
            "window_alive_after_checks": bool(app.winfo_exists()),
        }
        print(json.dumps(result, indent=2, ensure_ascii=False))
        ok = (not result["buttons_missing"] and result["m1_report_window_opened"]
              and overflow_free and result["review_status_one_line"]
              and result["cleanup_preview_opened"])
        return 0 if ok else 1
    finally:
        try:
            app._on_close()
        except Exception:                        # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
