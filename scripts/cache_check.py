"""Prove that a second Analyze on an unchanged screen does no model work.

The window capture is replaced with a fixed picture so the test is repeatable.
Everything else runs through the real application code path (worker, queue,
recommendations, campaign memory).

Usage: python -u scripts/cache_check.py [image]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import capture  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "C:/Users/<user>/AppData/Local/Temp/lwc_fixture.png"


def main() -> int:
    fixed = Image.open(IMAGE)
    saved_path = str(Path(IMAGE))
    capture.capture_window = lambda window: (fixed.copy(), "fixed test image")
    capture.save_capture = lambda image, tag="capture": Path(saved_path)

    app = CabinetApp()
    app.settings.reuse_cached_seconds = 120
    app.settings.keep_model_loaded = True
    app._refresh_windows()
    if not app.windows:
        print("no window to attach to")
        return 1
    app.window_box.current(0)
    app._on_window_selected()

    timings = []

    def first():
        timings.append(("first (full read)", time.time()))
        app.analyze_screen(force=True)
        app.after(400, wait_first)

    def wait_first():
        if app.busy:
            app.after(300, wait_first)
            return
        label, started = timings[-1]
        timings[-1] = (label, time.time() - started)
        print(f"{label}: {timings[-1][1]:.1f}s, model calls so far: "
              f"{len(app.recommendations)} recommendations", flush=True)
        timings.append(("second (same picture)", time.time()))
        app.analyze_screen(force=False)
        app.after(300, wait_second)

    def wait_second():
        if app.busy:
            app.after(200, wait_second)
            return
        label, started = timings[-1]
        elapsed = time.time() - started
        print(f"{label}: {elapsed:.2f}s", flush=True)
        status = app.status_label.cget("text")
        print(f"status: {status[:130]}", flush=True)
        reused = "cached" in status.lower()
        print(f"cache reused: {reused}", flush=True)
        print(f"campaign #{app.campaign_id}: {len(app.recommendations)} recommendations, "
              f"{len(app.last_result.get('armies', []))} armies, "
              f"{len(app.last_result.get('provinces', []))} provinces", flush=True)
        app._on_close()

    app.after(800, first)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
