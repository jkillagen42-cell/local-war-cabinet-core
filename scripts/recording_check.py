"""Live test of the Intelligence Recording workflow.

Records the real Call of War window for a few seconds (screen capture only, no
clicks), stops, reads the frames, approves the findings and prints measurements.

Usage: python -u scripts/recording_check.py [seconds] [window-title-fragment]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import capture, intel  # noqa: E402
from lwc.recorder import human_bytes  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402

SECONDS = float(sys.argv[1]) if len(sys.argv) > 1 else 8.0
TITLE = sys.argv[2] if len(sys.argv) > 2 else "Call of War"
SHOT = Path("C:/Users/<user>/AppData/Local/Temp/lwc_intel_center.png")


def main() -> int:
    app = CabinetApp()
    center = app.intel_center
    app.update()

    windows = capture.list_windows()
    hits = [w for w in windows if TITLE.lower() in w.title.lower()]
    hits.sort(key=lambda w: ("webview" not in w.process.lower(), -len(w.title)))
    if not hits:
        print(f"no window matching {TITLE!r}; pass a title fragment")
        app.destroy()
        return 1
    window = hits[0]
    print(f"window: {window.label()}", flush=True)
    app.windows = windows
    app.window_box.configure(values=[w.label() for w in windows])
    index = next(i for i, w in enumerate(windows) if w.handle == window.handle)
    app.window_box.current(index)
    center.window_box.configure(values=[w.label() for w in windows])
    center.window_box.current(index)
    center.interval_var.set("0.8")

    center.toggle_recording()
    print("recording...", flush=True)
    started = time.time()
    while time.time() - started < SECONDS:
        app.update()
        time.sleep(0.05)
    status = center.recorder.status() if center.recorder else {}
    print(f"during: frames={status.get('frames')} duplicates={status.get('duplicates')} "
          f"bytes={human_bytes(status.get('bytes', 0))}", flush=True)

    started = time.time()
    center.stop_and_analyze()
    deadline = time.time() + 240
    while time.time() < deadline and (center.processing or center.pending == []):
        app.update()
        time.sleep(0.1)
    elapsed = time.time() - started
    print(f"processing: {elapsed:.1f}s for {len(center.pending)} pending item(s)", flush=True)
    for item in center.pending:
        label = item.get("label")
        records = item.get("records", [])
        print(f"  {label}: {len(records)} record(s)")
        for record in records[:4]:
            print(f"     {record['kind']} | {record['subject']} | {record['attribute']} | "
                  f"{record['value']}")
    before = len(intel.records(app.campaign_id, limit=1000))
    center.approve_all()
    app.update()
    after = intel.records(app.campaign_id, include_stale=False, limit=1000)
    print(f"stored: {before} -> {len(after)} live record(s)", flush=True)
    summary = intel.completeness(app.campaign_id)
    print(f"coverage: {summary['percent']}% ({summary['basis']})", flush=True)
    print(f"recommendations now: {len(app.recommendations)}", flush=True)
    for rec in app.recommendations[:5]:
        print(f"  [{rec['priority']}] {rec['title']}: {rec['action'][:90]}")

    app.notebook.select(1)
    app.update()
    app.after(400, lambda: None)
    for _ in range(20):
        app.update()
        time.sleep(0.05)
    try:
        image, method = capture.capture_window(
            next(w for w in capture.list_windows() if w.title == app.title()))
        image.save(SHOT)
        print(f"screenshot: {SHOT} ({method})", flush=True)
    except StopIteration:
        print("could not find the app window for the screenshot")
    app._on_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
