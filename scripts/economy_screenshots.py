"""Open the Economic Intelligence UI with representative data and save screenshots.

Usage: python scripts/economy_screenshots.py
Saves docs/economic_intelligence.png, docs/economic_planner.png and
docs/economic_coverage.png. Uses a temporary local database; no game or network.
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

from PIL import ImageGrab  # noqa: E402

from lwc import command, db, economy  # noqa: E402


def _pump(app, seconds: float = 0.5):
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


def main() -> int:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_econ_shots_")
    db.init_db()
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.geometry("1240x850+40+20")
    cid = app.campaign_id
    now = datetime.now(timezone.utc)
    history = [
        (now - timedelta(hours=8), {"food": 14000, "goods": 9800, "metal": 6000, "oil": 900,
                                    "rare": 4800, "manpower": 1750, "money": 5200,
                                    "war_bonds": 750}),
        (now - timedelta(hours=5), {"food": 12600, "goods": 9600, "metal": 5900, "oil": 800,
                                    "rare": 4700, "manpower": 1680, "money": 4900,
                                    "war_bonds": 750}),
        (now - timedelta(hours=2), {"food": 10800, "goods": 9400, "metal": 5800, "oil": 690,
                                    "rare": 4600, "manpower": 1620, "money": 4600,
                                    "war_bonds": 750}),
        (now - timedelta(minutes=30), {"food": 9600, "goods": 9200, "metal": 5700, "oil": 622,
                                       "rare": 4500, "manpower": 1600, "money": 4300,
                                       "war_bonds": 750}),
    ]
    for stamp, values in history:
        observations = []
        for resource, value in values.items():
            observations.append({"kind": "resource_stockpile", "subject": resource,
                                 "attribute": "stockpile", "value": str(value),
                                 "numeric": value, "confidence": 0.9})
        observations += [
            {"kind": "resource_stockpile", "subject": "manpower", "attribute": "capacity",
             "value": "36000", "numeric": 36000, "confidence": 0.88},
            {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
             "value": "450", "numeric": 450, "confidence": 0.88},
            {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
             "value": "620", "numeric": 620, "confidence": 0.88},
            {"kind": "resource_production", "subject": "metal", "attribute": "per_hour",
             "value": "656", "numeric": 656, "confidence": 0.88},
            {"kind": "resource_consumption", "subject": "metal", "attribute": "per_hour",
             "value": "420", "numeric": 420, "confidence": 0.88},
        ]
        if stamp == history[0][0]:
            observations += [
                {"kind": "province_production", "subject": "Topeka", "attribute": "production",
                 "value": "100, 50", "numeric": 150, "confidence": 0.8},
                {"kind": "industrial_building", "subject": "Topeka", "attribute": "Barracks",
                 "value": "Barracks", "numeric": 1, "confidence": 0.8},
                {"kind": "construction_queue", "subject": "Local Industry",
                 "attribute": "progress", "value": "45", "numeric": 45, "unit": "%",
                 "confidence": 0.8},
                {"kind": "research", "subject": "Infantry upgrade", "attribute": "progress",
                 "value": "60", "numeric": 60, "unit": "%", "confidence": 0.78},
                {"kind": "unit_production_queue", "subject": "Infantry", "attribute": "count",
                 "value": "3", "numeric": 3, "unit": "x", "confidence": 0.8},
                {"kind": "market_price", "subject": "food", "attribute": "buy_offer",
                 "value": "0.5", "numeric": 0.5, "unit": "money/unit", "confidence": 0.8},
                {"kind": "market_price", "subject": "metal", "attribute": "sell_offer",
                 "value": "10.7", "numeric": 10.7, "unit": "money/unit", "confidence": 0.8},
                {"kind": "spending", "subject": "stock market", "attribute": "purchases",
                 "value": "4222", "numeric": 4222, "unit": "money", "confidence": 0.8},
            ]
        economy.observe(cid, observations, observed_at=stamp.isoformat(), source="demo capture")
    economy.confirm_metric(cid, "resource_stockpile", "manpower", "capacity", "36000",
                           note="player-checked from map top bar")
    economy.observe(cid, [{"kind": "resource_stockpile", "subject": "food",
                           "attribute": "stockpile", "value": "6200", "numeric": 6200,
                           "confidence": 0.9}], source="wrong OCR example")
    command.save_profile(cid, {
        "desired_finish": "Secure second place while maintaining peace with Friendland",
        "economic_priorities": "Keep economic stability and defensive readiness",
    })
    command.add_agreement(cid, "non_aggression", "Friendland", terms="No attacks.")
    app.deiconify()
    app.open_economic_intelligence(0)
    _pump(app, 1.0)
    docs = ROOT / "docs"
    _shot(app, docs / "economic_intelligence.png")
    app.economic_intelligence.tabs.select(2)
    ec = app.economic_intelligence
    ec.plan_name_var.set("Infantry")
    ec.plan_level_var.set("1")
    ec.plan_qty_var.set("2")
    ec.add_plan_item()
    ec.evaluate_plan()
    _pump(app, 0.4)
    _shot(app, docs / "economic_planner.png")
    ec.tabs.select(1)
    _pump(app, 0.3)
    _shot(app, docs / "economic_forecast.png")
    ec.tabs.select(3)
    _pump(app, 0.3)
    _shot(app, docs / "economic_coverage.png")
    ec.tabs.select(4)
    _pump(app, 0.3)
    _shot(app, docs / "economic_corrections.png")
    try:
        app._on_close()
    except Exception:                        # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
