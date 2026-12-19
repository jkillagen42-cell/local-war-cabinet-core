"""Phase 2/3 checks: headless workspace detection, docking and the event hub."""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import events, workspace  # noqa: E402
from lwc.config import Settings  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def wait_until(predicate, timeout: float = 4.0, step: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception:                                  # noqa: BLE001
            pass
        time.sleep(step)
    try:
        return bool(predicate())
    except Exception:                                      # noqa: BLE001
        return False


class FakeWindow:
    def __init__(self, handle: int, title: str, process: str,
                 rect=(20, 30, 820, 530)):
        self.handle = handle
        self.title = title
        self.process = process
        self.rect = rect

    def label(self) -> str:
        left, top, right, bottom = self.rect
        return f"{self.title[:60]}  [{self.process}]  {right - left}x{bottom - top}"


def test_workspace_controller_detection_and_layout():
    windows = [
        FakeWindow(100, "New Tab - Google Chrome", "chrome.exe"),
        FakeWindow(101, "Call of War - Google Chrome", "chrome.exe",
                   (10, 20, 1010, 820)),
        FakeWindow(102, "Call of War", "CallOfWar.exe", (0, 0, 1280, 720)),
        FakeWindow(103, "Notes", "notepad.exe"),
    ]
    launched = []
    moved = []

    def launcher(name):
        launched.append(name)
        windows.append(FakeWindow(200, "Call of War - Microsoft Edge", "msedge.exe"))
        return object()

    settings = Settings()
    controller = workspace.WorkspaceController(
        settings=settings, lister=lambda: list(windows), launcher=launcher,
        work_area_fn=lambda: (0, 0, 1600, 900),
        move_window_fn=lambda handle, rect: moved.append((handle, rect)) or True)
    entries = controller.list_windows()
    check("the window list puts Call of War candidates first",
          entries[0]["handle"] in (101, 102) and entries[0]["game"] is True
          and entries[0]["score"] >= 100, str(entries[0]))
    check("browser windows without the game title are not game windows",
          next(item for item in entries if item["handle"] == 100)["game"] is False)
    check("game windows are detected by title or process",
          sorted(item["handle"] for item in controller.detect_game_windows())
          == [101, 102], str([item["handle"] for item in controller.detect_game_windows()]))

    selection = controller.auto_detect()
    check("automatic detection picks the best visible game window",
          selection is not None and selection["window"]["handle"] == 102
          and selection["state"] == "attached", str(selection)[:300])
    check("the game's own executable window is classified as the Steam game",
          controller.browser == "steam", controller.browser)
    check("choosing the browser window by hand recognises Chrome",
          controller.select(handle=101)["window"]["handle"] == 101
          and controller.browser == "chrome", controller.browser)
    picked = controller.window.handle

    layout = controller.layout(sidebar_width=500, apply=True)
    check("the dock layout keeps the game left and the sidebar right",
          layout["available"] is True and layout["game"] == [0, 0, 1100, 900]
          and layout["sidebar"] == [1100, 0, 1600, 900]
          and layout["window"] == picked, str(layout)[:300])
    check("applying the layout moves the selected game window",
          layout["applied"] is True and moved == [(picked, (0, 0, 1100, 900))],
          str(moved))
    check("the layout request never touches the game window's content",
          len(moved) == 1)

    manual = controller.select(handle=103)
    check("a window can still be chosen by hand",
          manual["window"]["handle"] == 103 and manual["state"] == "attached",
          str(manual)[:200])

    # Launching a browser detects the new Call of War window without input.
    windows[:] = [FakeWindow(103, "Notes", "notepad.exe")]
    controller.detach()
    result = controller.launch("edge")
    check("launching the browser uses the existing launcher",
          result.get("launched") is True and launched == ["edge"],
          str(result)[:200])
    check("the opened Call of War window is found and attached",
          wait_until(lambda: controller.window is not None
                     and controller.window.handle == 200, 4.0),
          str(controller.status())[:300])
    check("the attached browser is recognised as Edge",
          controller.browser == "edge" and controller.state == "attached",
          controller.browser)
    check("detaching returns the workspace to idle",
          controller.detach()["state"] == "idle" and controller.window is None)

    windows[:] = [FakeWindow(103, "Notes", "notepad.exe")]
    before = controller.message
    check("automatic detection reports when no game window is visible",
          controller.auto_detect() is None and controller.window is None
          and "No Call of War window" in controller.status()["message"],
          controller.status()["message"])
    try:
        controller.select(handle=999)
        raised = False
    except ValueError as exc:
        raised = "not found" in str(exc).lower()
    check("selecting a closed window reports it plainly", raised)


def test_event_hub_coalesces_and_publishes():
    calls = []

    def analyse(campaign_id, kinds):
        calls.append((campaign_id, list(kinds)))
        return {"briefing": {"campaignID": str(campaign_id), "source": "python"}}

    hub = events.EventHub(analyse=analyse, delay=0.08, max_wait=0.6)
    check("the event hub starts", hub.start() is True)
    try:
        base = hub.revision()
        hub.publish(7, "intel_text")
        hub.publish(7, "liverecon_observation")
        hub.publish(7, "intel_text")
        hub.publish(8, "orders")
        check("the hub coalesces bursts into one analysis per campaign",
              wait_until(lambda: len(calls) >= 2, 3.0)
              and sum(1 for campaign_id, _kinds in calls if campaign_id == 7) == 1
              and sum(1 for campaign_id, _kinds in calls if campaign_id == 8) == 1,
              str(calls))
        kinds_for_7 = [kinds for campaign_id, kinds in calls if campaign_id == 7]
        check("the coalesced analysis receives every kind that changed",
              kinds_for_7 and kinds_for_7[0] == ["intel_text", "liverecon_observation"],
              str(kinds_for_7))
        check("the analysis result is stored with its revision",
              wait_until(lambda: hub.analysis(7) is not None, 2.0)
              and hub.analysis(7)["data"]["briefing"]["campaignID"] == "7"
              and hub.analysis(7)["revision"] >= base + 1,
              str(hub.analysis(7)))
        changes = hub.changes_since(base, campaign_id=7)
        check("changes_since filters by campaign and keeps the revision",
              changes["revision"] == base + 4 and len(changes["events"]) == 3
              and all(event["campaign_id"] == 7 for event in changes["events"]),
              str(changes)[:300])
        waited = hub.wait_since(hub.revision(), campaign_id=7, timeout=0.05)
        check("wait_since returns at once when nothing new happened",
              waited["events"] == [] and waited["revision"] == hub.revision(),
              str(waited)[:200])

        events.attach(hub)
        before = hub.revision()
        revision = events.publish(9, "intel_live")
        check("module-level writes publish to the attached hub",
              revision == before + 1 and hub.revision() == before + 1)
        events.detach(hub)
        check("publishing without an attached hub is a harmless no-op",
              events.publish(9, "intel_live") == 0)
        hub.stop()
        check("stopping the hub ends its worker thread", hub.running is False)
    finally:
        events.detach(hub)
        hub.stop()


def main() -> int:
    for test in (test_workspace_controller_detection_and_layout,
                 test_event_hub_coalesces_and_publishes):
        try:
            test()
        except Exception as exc:                          # noqa: BLE001 - report, keep going
            import traceback
            traceback.print_exc()
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:30]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
