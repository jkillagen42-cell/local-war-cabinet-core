"""Measure persistent economic intelligence on real captures and synthetic plans.

Run: python scripts/eval_economy.py
No game window, network or vision model is used. All work is local CPU OCR and
SQLite. The script measures top-bar recognition accuracy against visible values,
Stock Market offer/transaction recognition, province-row ingestion, forecasting
correctness, planner cost correctness, processing timings and memory use.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import collect, db, economy, mapvis  # noqa: E402

FRAMES = ROOT / "tests" / "fixtures" / "real_20261216"

# Visible top-bar stockpiles / capacity from the real frames. Slot identities come
# from the verified top-bar layout (slot 1 food, 2 goods, 3 metal, 4 oil, 5 rare,
# 6 manpower with capacity, gold premium currency).
MAP_EXPECTED = {
    "frame-0001.jpg": {"slot_1": 9600, "slot_2": 2800, "slot_3": 5900, "slot_4": 622,
                       "slot_5": 4900, "slot_6": 1600, "slot_6_capacity": 36000,
                       "gold": 973},
    "frame-0004.jpg": {"slot_1": 9600, "slot_2": 2800, "slot_3": 5900, "slot_4": 638,
                       "slot_5": 4900, "slot_6": 1600, "slot_6_capacity": 36000,
                       "gold": 973},
    "frame-0008.jpg": {"slot_1": 9600, "slot_2": 2800, "slot_3": 5900, "slot_4": 646,
                       "slot_5": 4900, "slot_6": 1700, "slot_6_capacity": 36000,
                       "gold": 973},
    "frame-0011.jpg": {"slot_1": 9700, "slot_2": 2800, "slot_3": 5900, "slot_4": 652,
                       "slot_5": 4900, "slot_6": 1700, "slot_6_capacity": 36000,
                       "gold": 973},
}
SLOT_IDENTITY = {"slot_1": "food", "slot_2": "goods", "slot_3": "metal", "slot_4": "oil",
                 "slot_5": "rare", "slot_6": "manpower", "gold": "gold"}


def evaluate() -> dict:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_econ_eval_")
    db.init_db()
    cid = db.create_campaign("Economy evaluation", "call_of_war", nation="Evaluation",
                             doctrine="Allies")
    report: dict = {"map_accuracy": {}, "province_rows": {}, "stock_market": {},
                    "forecasting": {}, "planner": {}, "performance": {}, "memory": {}}

    # 1. Real map top-bar captures with verified resource identities.
    total_expected = total_correct = 0
    for name, expected in MAP_EXPECTED.items():
        path = FRAMES / name
        started = time.perf_counter()
        visual = mapvis.read_map(path)
        read_seconds = time.perf_counter() - started
        result = economy.observe_map(cid, visual, source=str(path))
        rows = {(row["kind"], row["subject"], row["attribute"]): row
                for row in economy.metrics(cid) if row.get("source") == str(path)}
        checks = []
        for slot, value in expected.items():
            if slot.endswith("_capacity"):
                subject = SLOT_IDENTITY[slot.replace("_capacity", "")]
                row = rows.get(("resource_stockpile", subject, "capacity"))
            else:
                subject = SLOT_IDENTITY[slot]
                row = rows.get(("resource_stockpile", subject, "stockpile"))
            ok = bool(row and row.get("numeric") == float(value))
            checks.append({"slot": slot, "expected": value,
                           "observed": row.get("numeric") if row else None, "ok": ok})
        total_expected += len(checks)
        total_correct += sum(1 for item in checks if item["ok"])
        productions = {key[1]: row.get("numeric") for key, row in rows.items()
                       if key[0] == "resource_production"}
        report["map_accuracy"][name] = {
            "screen": "strategic_map",
            "visible_values_checked": len(checks),
            "correct": sum(1 for item in checks if item["ok"]),
            "stockpiles_observed": result.get("accepted"),
            "rejected": result.get("rejected_count", len(result.get("rejected") or [])),
            "productions_observed": productions,
            "map_read_seconds": round(read_seconds, 2),
            "checks": checks,
        }
    report["map_accuracy"]["total"] = {
        "values_checked": total_expected, "correct": total_correct,
        "accuracy_percent": round(100.0 * total_correct / total_expected, 1)
        if total_expected else 0.0,
        "note": ("Identities use the verified fixed top-bar layout. The visible "
                 "stockpile/capacity values are the ground truth."),
    }

    # 2. Real Province Administration frame (frame 3).
    province_item = collect.read_screen(FRAMES / "frame-0003.jpg")
    province_result = economy.observe_item(cid, province_item, source="frame-0003.jpg")
    report["province_rows"] = {
        "screen": province_item.get("screen"),
        "province_rows": len(province_item.get("province_rows") or []),
        "observations_accepted": province_result.get("accepted"),
        "rejected": province_result.get("rejected_count"),
        "note": "Resource identities behind province production numbers stay unidentified.",
    }

    # 3. Real Stock Market frames (All Offers and My Trades).
    market_report = {}
    for name in ("frame-0009.jpg", "frame-0010.jpg"):
        item = collect.read_screen(FRAMES / name)
        result = economy.observe_item(cid, item, source=name)
        # Re-parse to inspect the accepted values for this frame.
        parsed = economy.parse_stock_market(
            item.get("text") or "", item.get("panel_words") or None,
            title=(item.get("panel") or {}).get("title") or "")
        offers = {(o["subject"], o["attribute"]): o["numeric"] for o in parsed["observations"]
                  if o.get("kind") == "market_price"}
        stats = {
            "screen": item.get("screen"),
            "offers_parsed": len([o for o in parsed["observations"]
                                  if o.get("kind") == "market_price"]),
            "transactions_parsed": len([o for o in parsed["observations"]
                                        if o.get("kind") == "market_transaction"]),
            "spending_rows": len([o for o in parsed["observations"]
                                  if o.get("kind") == "spending"]),
            "rejected": len(parsed["rejected"]),
            "accepted_into_memory": result.get("accepted"),
        }
        if name == "frame-0009.jpg":
            expected = {("food", "buy_offer"): 0.5, ("metal", "buy_offer"): 0.5,
                        ("oil", "buy_offer"): 0.5}
            stats["expected_buy_offers"] = 3
            stats["correct_buy_offers"] = sum(
                1 for key, value in expected.items() if offers.get(key) == value)
            stats["sell_offers_parsed"] = sum(
                1 for key in offers if key[1] == "sell_offer")
        else:
            spending = sorted(o["numeric"] for o in parsed["observations"]
                              if o.get("kind") == "spending")
            stats["expected_spending_totals"] = [178.0, 85.0, 10.0, 3949.0]
            stats["observed_spending_totals"] = spending
            stats["spending_totals_correct"] = sum(
                1 for value in (178.0, 85.0, 10.0, 3949.0) if value in spending)
            stats["resource_identity_not_guessed"] = all(
                o["subject"] == "stock market" for o in parsed["observations"]
                if o.get("kind") in ("market_transaction", "spending"))
        market_report[name] = stats
    report["stock_market"] = market_report

    # 4. Forecasting correctness against a known linear scenario.
    forecast_cid = db.create_campaign("Forecast check", "call_of_war", nation="Eval",
                                      doctrine="Allies")
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    economy.observe(forecast_cid, [
        {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
         "value": "1000", "numeric": 1000, "confidence": 0.9},
        {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
         "value": "100", "numeric": 100, "confidence": 0.9},
        {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
         "value": "200", "numeric": 200, "confidence": 0.9},
    ], observed_at=t0.isoformat())
    fc = economy.forecast(forecast_cid, now=t0 + timedelta(hours=2))
    food = fc["projections"]["food"]
    actual_shortage_hours = 1000.0 / 100.0
    actual_6h = 1000.0 + (100.0 - 200.0) * 6.0
    report["forecasting"] = {
        "scenario": "stockpile 1000, production 100/h, consumption 200/h, net -100/h",
        "expected_shortage_hours": actual_shortage_hours,
        "predicted_shortage_hours": food["time_to_shortage_hours"],
        "shortage_error_hours": round(abs(food["time_to_shortage_hours"]
                                          - actual_shortage_hours), 4),
        "expected_6h_availability": actual_6h,
        "predicted_6h_availability": food["available_at"]["6"]["value"],
        "availability_6h_error": round(abs(food["available_at"]["6"]["value"]
                                           - actual_6h), 4),
        "reserve_needed_24h": food["reserve_needed_24h"],
        "projection_label_separate": fc["basis"] == "projection"
        and "projections, not confirmed observations" in fc["text"],
    }

    # 5. Planner correctness: costs come from the local ruleset and are not guessed.
    plan_cid = db.create_campaign("Planner check", "call_of_war", nation="Eval",
                                  doctrine="Allies")
    economy.observe(plan_cid, [
        {"kind": "resource_stockpile", "subject": subject, "attribute": "stockpile",
         "value": "50000", "numeric": 50000, "confidence": 0.9}
        for subject in ("food", "manpower", "metal", "money")
    ])
    plan = economy.evaluate_plan(plan_cid, [
        {"type": "unit", "name": "Infantry", "level": 1, "quantity": 1},
        {"type": "building", "name": "Barracks", "province": "Topeka"},
    ])
    unit, building = plan["items"]
    report["planner"] = {
        "unit": "Infantry",
        "unit_costs": unit["costs"],
        "unit_time_seconds": unit["total_time_seconds"],
        "unit_costs_from_ruleset": unit.get("cost_source") == "local ruleset unit costs",
        "unit_affordable_now": unit["affordability"]["affordable_now"],
        "building_without_ruleset_cost_flagged": building["costs_known"] is False,
        "action_taken": plan["action_taken"],
        "advisory_only": plan["advisory_only"],
        "note": ("Unit costs and minimum time come from the local cow_rules.json; "
                 "building costs are empty there, so the planner flags missing costs "
                 "instead of guessing. Nothing is started."),
    }

    # 6. Performance and memory of the dashboard/forecast/planner paths.
    timings = {"forecast": [], "recommendations": [], "planning_text": [],
               "dashboard_state": [], "quick_summary": []}
    for _ in range(5):
        for name, function in (
                ("forecast", lambda: economy.forecast(cid)),
                ("recommendations", lambda: economy.recommendations(cid)),
                ("planning_text", lambda: economy.planning_text(cid)),
                ("dashboard_state", lambda: economy.dashboard_state(cid)),
                ("quick_summary", lambda: economy.quick_summary(cid))):
            started = time.perf_counter()
            function()
            timings[name].append(time.perf_counter() - started)
    report["performance"] = {
        name: {"average_seconds": round(sum(values) / len(values), 4),
               "max_seconds": round(max(values), 4)}
        for name, values in timings.items()
    }
    tracemalloc.start()
    economy.dashboard_state(cid)
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report["memory"] = {
        "dashboard_state_peak_kb": round(peak / 1024.0, 1),
        "metrics": len(economy.metrics(cid)),
        "history_rows": len(economy.history(cid, limit=2000)),
        "disruptions": len(economy.disruptions(cid)),
        "market_offers": len(economy.market_summary(cid)["market_rows"]),
        "note": "Local SQLite memory and processing only; no model or network is used.",
    }
    return report


def main() -> int:
    report = evaluate()
    print("ADVANCED ECONOMIC INTELLIGENCE EVALUATION (local CPU OCR, SQLite, no model)")
    print("\nREAL MAP TOP-BAR RECOGNITION")
    for name, stats in report["map_accuracy"].items():
        if name == "total":
            print(f"  TOTAL: {stats['correct']}/{stats['values_checked']} visible values correct "
                  f"({stats['accuracy_percent']}%)")
            print(f"  note: {stats['note']}")
            continue
        print(f"  {name}: {stats['correct']}/{stats['visible_values_checked']} values correct, "
              f"{stats['productions_observed'].__len__()} productions observed, "
              f"read {stats['map_read_seconds']} s")
        wrong = [item for item in stats["checks"] if not item["ok"]]
        if wrong:
            print(f"    mismatches: {wrong}")
    print("\nREAL PROVINCE ADMINISTRATION ROWS")
    for key, value in report["province_rows"].items():
        print(f"  {key}: {value}")
    print("\nREAL STOCK MARKET PANELS")
    for name, stats in report["stock_market"].items():
        print(f"  {name}: {json.dumps(stats, ensure_ascii=False)}")
    print("\nFORECASTING CORRECTNESS")
    for key, value in report["forecasting"].items():
        print(f"  {key}: {value}")
    print("\nPRODUCTION PLANNER CORRECTNESS")
    for key, value in report["planner"].items():
        print(f"  {key}: {value}")
    print("\nPROCESSING PERFORMANCE (5 runs)")
    for key, value in report["performance"].items():
        print(f"  {key}: average {value['average_seconds']} s, max {value['max_seconds']} s")
    print("\nMEMORY AND STORED KNOWLEDGE")
    for key, value in report["memory"].items():
        print(f"  {key}: {value}")
    out = Path(tempfile.gettempdir()) / "lwc_econ_eval.json"
    try:
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nJSON report: {out}")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
