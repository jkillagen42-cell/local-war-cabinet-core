"""Drive the real application against a real window, without touching a game.

It starts the app, selects a window by title, presses Analyze, waits for the result,
presses Analyze again (to prove the cache works) and prints timings.

Usage:
    python scripts/live_check.py                 # uses its own window
    python scripts/live_check.py "Call of War"   # uses the first window with that title

This is an end-to-end check of capture -> OCR -> vision -> rules. It does not prove
accuracy on a game screen; it proves the workflow runs on a real Windows window.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import analysis, capture  # noqa: E402
from lwc.ui.app import CabinetApp  # noqa: E402


def main() -> int:
    needle = sys.argv[1] if len(sys.argv) > 1 else "Local War Cabinet"
    app = CabinetApp()
    state = {"phase": "select", "started": 0.0, "first": None, "second": None}

    def select():
        app._refresh_windows()
        match = next((w for w in app.windows if needle.lower() in w.title.lower()), None)
        if not match:
            print(f"no window found with '{needle}' in the title")
            app.destroy()
            return
        for index, window in enumerate(app.windows):
            if window.handle == match.handle:
                app.window_box.current(index)
                app._on_window_selected()
        print(f"selected window: {match.process} - {match.title[:60]} ({match.size[0]}x{match.size[1]})")
        state["phase"] = "first"
        state["started"] = time.time()
        app.analyze_screen(force=True)
        app.after(400, poll)

    last_stage = {"text": ""}

    def poll():
        if app.busy:
            status = app.status_label.cget("text")
            if status != last_stage["text"]:
                last_stage["text"] = status
                print(f"  {time.time() - state['started']:6.1f}s  {status[:110]}", flush=True)
            app.after(400, poll)
            return
        if state["phase"] == "first":
            elapsed = time.time() - state["started"]
            result = app.last_result
            state["first"] = elapsed
            print(f"first analysis: {elapsed:.1f}s, "
                  f"{len(result.get('armies', []))} armies, {len(result.get('provinces', []))} provinces, "
                  f"{len(app.recommendations)} recommendations")
            print(f"model stats: {app.client.last_stats}")
            for rec in app.recommendations[:3]:
                print(f"  [{rec['priority']}] {rec['title']}")
            state["phase"] = "second"
            state["started"] = time.time()
            app.analyze_screen(force=False)          # cache should answer this one
            app.after(300, poll)
            return
        elapsed = time.time() - state["started"]
        state["second"] = elapsed
        print(f"second analysis (same picture): {elapsed:.1f}s")
        print(f"status: {app.status_label.cget('text')[:160]}")
        print(f"campaign: #{app.campaign_id}, changes: {app.changes[:2]}")
        print(f"units loaded: {len(app.units)}, recommendations: {len(app.recommendations)}")
        print("answer:", analysis.resolve_answer("What is my best strategic move right now?",
                                                 app.state, app.recommendations)[:200])
        app._on_close()

    app.after(900, select)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
