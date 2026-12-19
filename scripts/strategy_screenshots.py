"""Open the unified Strategic Briefing UI with representative data and save screenshots.

Usage: python scripts/strategy_screenshots.py
Saves docs/strategy_*.png and docs/workspace_sidebar_unified.png. Uses a temporary
local database; no game, network or cloud service is touched.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_strategy_shots_")
os.environ["LWC_EVIDENCE_DIR"] = tempfile.mkdtemp(prefix="lwc_strategy_shots_ev_")

from PIL import ImageGrab  # noqa: E402

from lwc import command, db, economy, intel  # noqa: E402


def _pump(app, seconds: float = 0.4):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                    # noqa: BLE001
            break
        time.sleep(0.02)


def _shot(app, target: Path) -> bool:
    app.lift()
    app.attributes("-topmost", True)
    app.update_idletasks()
    _pump(app, 0.5)
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    try:
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        image.save(target)
        print(f"saved {target} ({image.size[0]}x{image.size[1]})")
        return True
    except Exception as exc:                 # noqa: BLE001
        print(f"could not capture {target}: {exc}")
        return False
    finally:
        app.attributes("-topmost", False)


def _seed(cid: int) -> None:
    command.save_profile(cid, {
        "desired_finish": "Secure 2nd place behind our ally",
        "short_term_objectives": "Secure Topeka and hold the food supply",
        "long_term_objectives": "Hold the eastern border and avoid war with West Texas",
        "economic_priorities": "Build a food stockpile, money and war bonds",
        "military_priorities": "Defend Holton and keep one mobile reserve",
        "instructions": ("Our coalition agreed with West Texas: they finish first, we finish second. "
                         "Avoid attacking West Texas unless the agreement is violated."),
    })
    command.add_agreement(
        cid, "non_aggression", "West Texas",
        terms="No attacks on either side; they finish first, we finish second.",
        agreed_position="They finish first, we finish second",
        conditions_invalidate="Any attack on our border")
    command.save_instructions(
        cid, "Avoid attacking West Texas unless the agreement is violated.")

    intel.add(cid, [
        {"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
         "value": "peace", "confidence": 0.9, "screen": "diplomacy"},
        {"kind": "diplomacy", "subject": "Redland", "attribute": "relation",
         "value": "war", "confidence": 0.9, "screen": "diplomacy"},
        {"kind": "province", "subject": "Topeka", "attribute": "morale",
         "value": "80%", "numeric": 80, "confidence": 0.9, "screen": "province_admin"},
        {"kind": "province", "subject": "Topeka", "attribute": "relation",
         "value": "enemy", "confidence": 0.9, "screen": "strategic_map"},
        {"kind": "province", "subject": "Holton", "attribute": "morale",
         "value": "72%", "numeric": 72, "confidence": 0.9, "screen": "province_admin"},
        {"kind": "province", "subject": "Topeka", "attribute": "terrain",
         "value": "forest", "confidence": 0.45, "screen": "province_admin"},
        {"kind": "army", "subject": "Redland 3rd Army", "attribute": "position",
         "value": "Topeka", "confidence": 0.85, "screen": "armies_list"},
    ])

    now = datetime.now(timezone.utc)
    observations = []
    for hours_ago, food, goods, metal, oil, rare, manpower, money in (
            (6, 7200, 4200, 3300, 520, 1700, 1750, 5200),
            (3, 6200, 3900, 3100, 470, 1600, 1680, 4800),
            (1, 5200, 3600, 2850, 420, 1500, 1600, 4300)):
        stamp = now - timedelta(hours=hours_ago)
        for resource, value in (("food", food), ("goods", goods), ("metal", metal),
                                ("oil", oil), ("rare", rare)):
            observations.append({"kind": "resource_stockpile", "subject": resource,
                                 "attribute": "stockpile", "value": str(value),
                                 "numeric": value, "confidence": 0.9})
        observations += [
            {"kind": "resource_stockpile", "subject": "manpower", "attribute": "stockpile",
             "value": str(manpower), "numeric": manpower, "confidence": 0.9},
            {"kind": "resource_stockpile", "subject": "money", "attribute": "stockpile",
             "value": str(money), "numeric": money, "confidence": 0.9},
            {"kind": "resource_stockpile", "subject": "war_bonds", "attribute": "stockpile",
             "value": "750", "numeric": 750, "confidence": 0.9},
            {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
             "value": "450", "numeric": 450, "confidence": 0.88},
            {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
             "value": "620", "numeric": 620, "confidence": 0.88},
            {"kind": "resource_production", "subject": "metal", "attribute": "per_hour",
             "value": "656", "numeric": 656, "confidence": 0.88},
            {"kind": "resource_consumption", "subject": "metal", "attribute": "per_hour",
             "value": "420", "numeric": 420, "confidence": 0.88},
        ]
        economy.observe(cid, observations, observed_at=stamp.isoformat(),
                        source="sample capture")
        observations = []
    economy.observe(cid, [
        {"kind": "province_production", "subject": "Topeka", "attribute": "production",
         "value": "100, 50", "numeric": 150, "confidence": 0.8},
        {"kind": "industrial_building", "subject": "Topeka", "attribute": "Barracks",
         "value": "Barracks", "numeric": 1, "confidence": 0.8},
        {"kind": "construction_queue", "subject": "Local Industry", "attribute": "progress",
         "value": "45", "numeric": 45, "unit": "%", "confidence": 0.8},
        {"kind": "research", "subject": "Infantry upgrade", "attribute": "progress",
         "value": "60", "numeric": 60, "unit": "%", "confidence": 0.78},
        {"kind": "unit_production_queue", "subject": "Infantry", "attribute": "count",
         "value": "3", "numeric": 3, "unit": "x", "confidence": 0.8},
    ], source="sample capture")


def main() -> int:
    db.init_db()
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.geometry("1320x900+40+20")
    cid = app.campaign_id
    _seed(cid)
    app.deiconify()
    _pump(app, 0.6)
    try:
        app._refresh_command_center(evaluate=True)
    except Exception as exc:                 # noqa: BLE001
        print(f"command refresh note: {exc}")
    app.open_briefing(0)
    _pump(app, 0.5)
    bc = app.briefing_center
    docs = ROOT / "docs"
    print("alerts:", len(bc._alerts), "requests:", len(bc._requests.get("requests") or []),
          "priorities:", len(bc._advice.get("recommendations") or []))
    print("integrity:", bc._integrity.get("status"), bc._integrity.get("total_issues"))

    bc.set_level("medium")
    _pump(app, 0.2)
    _shot(app, docs / "strategy_briefing.png")
    bc.set_level("detailed")
    _pump(app, 0.2)
    _shot(app, docs / "strategy_briefing_detailed.png")

    app.open_briefing(1)
    _pump(app, 0.3)
    rows = bc.priorities_tree.get_children()
    if rows:
        bc.priorities_tree.selection_set(rows[0])
        _pump(app, 0.15)
    _shot(app, docs / "strategy_priorities.png")

    app.open_briefing(2)
    _pump(app, 0.3)
    alert_rows = bc.alerts_tree.get_children()
    if alert_rows:
        bc.alerts_tree.selection_set(alert_rows[0])
        _pump(app, 0.15)
    _shot(app, docs / "strategy_alerts.png")

    app.open_briefing(3)
    _pump(app, 0.3)
    request_rows = bc.requests_tree.get_children()
    if request_rows:
        bc.requests_tree.selection_set(request_rows[0])
        _pump(app, 0.15)
    _shot(app, docs / "strategy_requests.png")

    app.open_briefing(4)
    _pump(app, 0.3)
    _shot(app, docs / "strategy_details.png")

    app.open_briefing(5)
    _pump(app, 0.3)
    integrity_rows = bc.integrity_tree.get_children()
    if integrity_rows:
        bc.integrity_tree.selection_set(integrity_rows[4])
        _pump(app, 0.15)
    _shot(app, docs / "strategy_integrity.png")

    app.open_briefing(6)
    _pump(app, 0.3)
    _shot(app, docs / "strategy_validation.png")
    bc.show_validation(show_audit=True)
    _pump(app, 0.2)
    _shot(app, docs / "strategy_real_evidence.png")

    app.open_briefing(7)
    _pump(app, 0.3)
    _shot(app, docs / "strategy_knowledge.png")

    # Workspace sidebar view with the new direct shortcuts.
    app._set_workspace_mode(True)
    app.notebook.select(app.workspace_sidebar_tab)
    _pump(app, 0.5)
    _shot(app, docs / "workspace_sidebar_unified.png")
    app._set_workspace_mode(False)
    _pump(app, 0.2)
    try:
        app._on_close()
    except Exception:                        # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
