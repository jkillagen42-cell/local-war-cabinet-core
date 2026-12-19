"""Application-level checks for the Intelligence Center workflow.

The OCR and model calls are replaced with fixed results, so the test shows the
plumbing: pending review, approval, database update, campaign isolation and the
guided collection list. It opens the real Tk window off screen.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
DATA = Path(tempfile.mkdtemp(prefix="lwc_app_intel_"))
os.environ["LWC_DATA_DIR"] = str(DATA)

from PIL import Image  # noqa: E402

from lwc import collect, db, intel  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def make_image(path: Path, colour=(40, 60, 80)):
    Image.new("RGB", (400, 260), colour).save(path)
    return str(path)


def pump(window, seconds: float = 0.6):
    end = time.time() + seconds
    while time.time() < end:
        window.update()
        time.sleep(0.02)


def test_intel_center_flow():
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    pump(app, 0.8)
    center = app.intel_center
    check("Intelligence Center tab exists", center is not None)
    labels = [center.tabs.tab(index, "text").strip() for index in range(center.tabs.index("end"))]
    check("four review areas are present",
          labels == ["Pending review (0)", "Campaign intelligence", "Collection history",
                     "Missing intelligence"], str(labels))

    image = make_image(DATA / "province_admin.png")
    original = collect.read_screen
    calls = {"n": 0}

    def fake_read_screen(path, tesseract_cmd="tesseract"):
        calls["n"] += 1
        return {
            "path": str(path), "screen": "province_admin", "label": "Province Administration",
            "confidence": 0.9, "text": "Springfield 63%", "records": [
                {"category": "domestic", "kind": "province", "subject": "Springfield",
                 "attribute": "morale", "value": "63%", "numeric": 63.0, "confidence": 0.8,
                 "evidence_class": "observed", "source": str(path), "screen": "province_admin"},
                {"category": "domestic", "kind": "production", "subject": "Springfield",
                 "attribute": "per hour", "value": "4,308", "numeric": 4308.0,
                 "confidence": 0.8, "evidence_class": "observed", "source": str(path)},
            ], "seconds": 0.1,
        }

    collect.read_screen = fake_read_screen
    try:
        center._start_processing([{"path": image, "index": 1, "hash": 1}], "test-session", {})
        deadline = time.time() + 6
        while time.time() < deadline and (center.processing or not center.pending):
            pump(app, 0.1)
        check("processing produced a pending item", len(center.pending) == 1,
              str(len(center.pending)))
        check("pending item kept outside the database",
              not intel.records(app.campaign_id, limit=10),
              "records were written before approval")
        center.pending_tree.selection_set("0")
        center._select_pending()
        pump(app, 0.2)
        check("preview shows the screenshot", center.preview_photo is not None)
        check("records listed for review", len(center.record_tree.get_children()) == 2,
              str(len(center.record_tree.get_children())))

        center.approve_selected()
        pump(app, 0.3)
        stored = intel.records(app.campaign_id, include_stale=False)
        check("approval writes the records", len(stored) == 2, str(len(stored)))
        check("approval clears the pending list", center.pending == [], str(center.pending))
        campaign_rows = center.campaign_tree.get_children()
        check("campaign view refreshed", len(campaign_rows) == 2, str(len(campaign_rows)))
        missing = center.missing_tree.get_children()
        check("guided collection lists groups", len(missing) >= 5, str(len(missing)))
        summary = intel.completeness(app.campaign_id)
        check("dashboard coverage reflects the new data", summary["covered"] >= 2,
              summary["basis"])

        # A second campaign must not see this campaign's records.
        other = db.create_campaign("Other war", "call_of_war")
        check("new campaign starts empty", intel.records(other["id"] if isinstance(other, dict)
                                                         else other) == [],
              "records leaked between campaigns")
        app.settings.active_campaign_id = app.campaign_id
    finally:
        collect.read_screen = original

    app._on_close()


def test_question_needs_intelligence():
    from lwc.ui.app import CabinetApp

    os.environ["LWC_DATA_DIR"] = str(Path(tempfile.mkdtemp(prefix="lwc_app_q_")))
    db.init_db()
    app = CabinetApp()
    app.withdraw()
    pump(app, 0.6)
    app.question_var.set("What should I produce next?")
    app.ask_question()
    text = app.answer_label.cget("text")
    check("chat asks for intelligence when the store is empty",
          "Collect intelligence first" in text, text)
    app._on_close()


def main() -> int:
    for test in (test_intel_center_flow, test_question_needs_intelligence):
        try:
            test()
        except Exception as exc:                 # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:12]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
