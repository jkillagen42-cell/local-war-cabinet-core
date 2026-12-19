"""Drive the Intelligence Center with a saved real game screenshot.

Uploads the image, waits for the reader, approves the result, then screenshots the
Intelligence Center tab so the UI can be checked by eye.

Usage: python -u scripts/intel_demo.py [image]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import capture, intel  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "C:/Users/<user>/AppData/Local/Temp/cow_game.png"
SHOT = Path("C:/Users/<user>/AppData/Local/Temp/lwc_intel_center.png")


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.05)


def main() -> int:
    app = CabinetApp()
    app.notebook.select(1)
    pump(app, 0.6)
    center = app.intel_center
    print(f"campaign {app.campaign_id}", flush=True)
    center._add_files([IMAGE])
    deadline = time.time() + 90
    while time.time() < deadline and (center.processing or not center.pending):
        pump(app, 0.1)
    print(f"pending: {len(center.pending)}")
    for item in center.pending:
        print(f"  {item.get('label')} ({item.get('confidence')}): "
              f"{len(item.get('records', []))} record(s)")
        for record in item.get("records", [])[:6]:
            print(f"     {record['kind']} | {record['subject']} | {record['value']}")
    if center.pending:
        center.pending_tree.selection_set("0")
        center._select_pending()
        pump(app, 0.5)
    center.approve_all()
    pump(app, 0.5)
    live = intel.records(app.campaign_id, include_stale=False)
    summary = intel.completeness(app.campaign_id)
    print(f"stored live records: {len(live)}; coverage {summary['percent']}%")
    print(f"recommendations: {len(app.recommendations)}")
    app.notebook.select(1)
    pump(app, 0.7)
    try:
        window = next(w for w in capture.list_windows() if w.title == app.title())
        image, method = capture.capture_window(window)
        image.save(SHOT)
        print(f"screenshot: {SHOT} ({method}) {image.size}")
    except StopIteration:
        print("app window not found for the screenshot")
    app._on_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
