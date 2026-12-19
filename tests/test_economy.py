"""Checks for persistent economic intelligence, forecasting, production planning,
Strategic integration, guided collection and the Economic Intelligence UI."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import army_detail, command, db, economy, geography  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def _fresh(prefix: str = "lwc_econ_") -> int:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix=prefix)
    db.init_db()
    return db.create_campaign("Economic test", "call_of_war", nation="Rust Belt",
                              doctrine="Allies")


def _pump(app, seconds: float = 0.25):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


def _market_words() -> list[dict]:
    """Synthetic Stock Market word boxes: three BUY and three SELL columns."""

    def word(text, x, y, w=30, h=12):
        return {"text": text, "x": x, "y": y, "w": w, "h": h}

    words = [word("BUY", 100, 30), word("FOOD", 135, 30), word("BUY", 420, 30),
             word("METAL", 455, 30), word("BUY", 750, 30), word("OIL", 785, 30)]
    for x, price in ((80, "0.5"), (400, "0.6"), (730, "0.7")):
        words += [word("+5,000", x, 80, 45), word("@", x + 50, 80, 10),
                  word(price, x + 65, 80, 17)]
    words += [word("SELL", 100, 140), word("FOOD", 140, 140),
              word("SELL", 420, 140), word("METAL", 460, 140),
              word("SELL", 750, 140), word("OIL", 790, 140)]
    for x, price in ((80, "16.8"), (400, "10.7"), (730, "11.2")):
        words += [word("-5,000", x, 190, 45), word("@", x + 50, 190, 10),
                  word(price, x + 65, 190, 17)]
    return words


def test_schema_and_integrity():
    cid = _fresh("lwc_econ_schema_")
    with db.connect() as conn:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    check("schema version is 9", version and version["value"] == "9", str(version))
    check("economic tables exist",
          {"econ_metric", "econ_history", "econ_conflict", "econ_disruption"} <= tables,
          str(sorted(tables)))
    check("existing campaign and geography tables are preserved",
          {"campaign", "geo_province", "geo_observation", "geo_relation",
           "command_agreement", "command_profile"} <= tables, str(sorted(tables)))
    ok, integrity_detail = db.integrity_check()
    check("integrity check reports no database problems and counts economic tables",
          ok and "econ_metric" in integrity_detail and "econ_history" in integrity_detail,
          str((ok, integrity_detail)))

    # Campaign isolation: another campaign sees none of these observations.
    economy.observe(cid, [{"kind": "resource_stockpile", "subject": "food",
                           "attribute": "stockpile", "value": "500", "numeric": 500,
                           "confidence": 0.9}])
    other = db.create_campaign("Other campaign", "call_of_war", nation="Other",
                               doctrine="Allies")
    check("economic memory is campaign-specific",
          len(economy.metrics(cid)) == 1 and len(economy.metrics(other)) == 0,
          str((len(economy.metrics(cid)), len(economy.metrics(other)))))


def test_recognition_and_rejection():
    cid = _fresh("lwc_econ_parse_")
    parsed = economy.parse_economics_text(
        "Food stockpile: 12,000\n"
        "Food production per hour: +500/h\n"
        "Food consumption per hour: -200/h\n"
        "Manpower 1.6k/36k\n"
        "Money stockpile: $4,500\n"
        "War bonds stockpile: 750\n"
        "Goods 9.6k\n", screen="resource_overview")
    obs = {(o["kind"], o["subject"], o["attribute"]): o["numeric"] for o in parsed["observations"]}
    check("explicit resource labels are recognised",
          obs.get(("resource_stockpile", "food", "stockpile")) == 12000
          and obs.get(("resource_production", "food", "per_hour")) == 500
          and obs.get(("resource_consumption", "food", "per_hour")) == 200,
          str(obs))
    check("manpower stockpile and capacity are separated",
          obs.get(("resource_stockpile", "manpower", "stockpile")) == 1600
          and obs.get(("resource_stockpile", "manpower", "capacity")) == 36000, str(obs))
    check("money, war bonds and single-value resource overview rows are read",
          obs.get(("resource_stockpile", "money", "stockpile")) == 4500
          and obs.get(("resource_stockpile", "war_bonds", "stockpile")) == 750
          and obs.get(("resource_stockpile", "goods", "stockpile")) == 9600, str(obs))
    check("no valid resource overview line is rejected", not parsed["rejected"],
          str(parsed["rejected"]))

    # Reject uncertain or unrelated values.
    ambiguous = economy.parse_economics_text(
        "Food stockpile: 12,000 9,000\nFood Metal stockpile 500\nFood and goods 900\n",
        screen="resource_overview")
    check("multiple values and multiple resource identities are rejected",
          not ambiguous["observations"] and len(ambiguous["rejected"]) >= 3,
          str(ambiguous))
    unrelated = economy.parse_economics_text(
        "Sign in - password - Privacy Policy - www.example.com", screen="resource_overview")
    check("login and browser content are rejected",
          not unrelated["observations"] and "login" in unrelated["rejected"][0]["reason"].lower(),
          str(unrelated["rejected"]))
    loading = economy.parse_economics_text("Loading... Please wait", screen="resource_overview")
    check("loading screen is rejected",
          not loading["observations"] and "loading" in loading["rejected"][0]["reason"].lower(),
          str(loading["rejected"]))
    nondaily = economy.parse_economics_text(
        "Food production: 12\nFood production: 50/d\n", screen="resource_overview")
    check("production without an explicit hourly period and daily values are rejected",
          not nondaily["observations"] and len(nondaily["rejected"]) == 2,
          str(nondaily))
    res = economy.observe(cid, [
        {"kind": "resource_stockpile", "subject": "uranium", "attribute": "stockpile",
         "value": "100", "numeric": 100, "confidence": 0.9},
        {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
         "value": "100", "numeric": 100, "confidence": 0.2},
    ])
    check("unverified resource identity and low-confidence values are rejected at storage",
          res["rejected"] == 2 and econ_count(cid) == 0, str(res))

    # Construction, research and unit production queues.
    construction = economy.parse_queue_text(
        "Barracks under construction - 45% - 1h 30m", screen="construction",
        known_buildings=["Barracks"])
    c_obs = {(o["kind"], o["subject"], o["attribute"]): o["numeric"]
             for o in construction["observations"]}
    check("construction progress and remaining time are parsed",
          c_obs.get(("construction_queue", "Barracks", "progress")) == 45
          and c_obs.get(("construction_queue", "Barracks", "remaining")) == 5400, str(c_obs))
    research = economy.parse_queue_text(
        "Research Infantry upgrade 60% 2h", screen="research")
    r_obs = {(o["kind"], o["subject"], o["attribute"]): o["numeric"]
             for o in research["observations"]}
    check("research progress and remaining time are parsed",
          r_obs.get(("research", "Infantry upgrade", "progress")) == 60
          and r_obs.get(("research", "Infantry upgrade", "remaining")) == 7200, str(r_obs))
    military = economy.parse_queue_text(
        "Infantry x3 1h 15m", screen="military_production", known_units=["Infantry"])
    m_obs = {(o["kind"], o["subject"], o["attribute"]): o["numeric"]
             for o in military["observations"]}
    check("unit production count and remaining time are parsed",
          m_obs.get(("unit_production_queue", "Infantry", "count")) == 3
          and m_obs.get(("unit_production_queue", "Infantry", "remaining")) == 4500,
          str(m_obs))

    rows = economy.parse_province_rows([{
        "name": "Topeka", "production": [100, 50], "buildings": ["Barracks"],
        "infrastructure": "Road L2",
        "construction": [{"name": "Local Industry", "progress_percent": 40,
                          "remaining_seconds": 3600}], "confidence": 0.8}])
    p_obs = [(o["kind"], o["subject"], o["attribute"], o["numeric"])
             for o in rows["observations"]]
    check("province production, buildings, infrastructure and queue are parsed",
          any(item[:3] == ("province_production", "Topeka", "production") and item[3] == 150
              for item in p_obs)
          and any(item[:3] == ("industrial_building", "Topeka", "Barracks") for item in p_obs)
          and any(item[:3] == ("infrastructure", "Topeka", "Road L2") for item in p_obs)
          and any(item[:3] == ("construction_queue", "Local Industry", "progress")
                  and item[3] == 40 for item in p_obs), str(p_obs))
    check("province production keeps resource identities unidentified instead of guessing",
          "not guessed" in rows["observations"][0]["notes"], rows["observations"][0]["notes"])

    # Verified top-bar identities (never icon-only money/war bonds).
    visual = {"top_bar": {"slots": [
        {"slot": "slot_1", "raw": "9.6k", "stockpile": 9600, "confidence": 0.88,
         "production": 120},
        {"slot": "slot_4", "raw": "652", "stockpile": 652, "confidence": 0.9},
        {"slot": "slot_6", "raw": "1.7k/36k", "stockpile": 1700, "capacity": 36000,
         "confidence": 0.85},
        {"slot": "slot_9", "raw": "99", "stockpile": 99, "confidence": 0.9},
    ]}}
    top = economy.parse_map_top_bar(visual, screen="strategic_map")
    top_obs = {(o["subject"], o["attribute"]): o["numeric"] for o in top["observations"]}
    check("verified top-bar slots map to resource identities",
          top_obs.get(("food", "stockpile")) == 9600
          and top_obs.get(("food", "per_hour")) == 120
          and top_obs.get(("oil", "stockpile")) == 652
          and top_obs.get(("manpower", "stockpile")) == 1700
          and top_obs.get(("manpower", "capacity")) == 36000, str(top_obs))
    check("unknown top-bar slot is rejected, and no money or war bonds are inferred",
          any(item.get("slot") == "slot_9" for item in top["rejected"])
          and not any(o["subject"] in ("money", "war_bonds") for o in top["observations"]),
          str(top))
    wrong_screen = economy.parse_map_top_bar(visual, screen="stock_market")
    check("top bar is ignored on screens where it may show costs instead of resources",
          not wrong_screen["observations"]
          and "ignored" in wrong_screen["rejected"][0]["reason"], str(wrong_screen))


def econ_count(cid: int) -> int:
    return len(economy.metrics(cid))


def test_market_and_live_ingestion():
    cid = _fresh("lwc_econ_market_")
    market = economy.parse_stock_market(
        "BUY FOOD BUY METAL BUY OIL\n-5,000 @ 16.8\n", words=_market_words(),
        title="All offers")
    offers = {(o["subject"], o["attribute"]): o["numeric"] for o in market["observations"]}
    check("word-box market columns read buy and sell offers per resource",
          offers.get(("food", "buy_offer")) == 0.5
          and offers.get(("metal", "buy_offer")) == 0.6
          and offers.get(("oil", "buy_offer")) == 0.7
          and offers.get(("food", "sell_offer")) == 16.8
          and offers.get(("metal", "sell_offer")) == 10.7
          and offers.get(("oil", "sell_offer")) == 11.2, str(offers))
    text_only = economy.parse_stock_market("BUY FOOD\n+5,000 @ 0.5\n", title="All offers")
    check("single-column text fallback reads an offer",
          len(text_only["observations"]) == 1
          and text_only["observations"][0]["subject"] == "food", str(text_only))
    ambiguous = economy.parse_stock_market(
        "BUY FOOD BUY METAL\n+5,000 @ 0.5\n", title="All offers")
    check("multi-column offer text without word boxes is rejected, not guessed",
          not ambiguous["observations"]
          and any("uncertain" in item["reason"] or "several" in item["reason"]
                  for item in ambiguous["rejected"]), str(ambiguous))
    trades = economy.parse_stock_market(
        "Sold 765 @ 10.4 $8,752\nBought 322 @ 0.5 $178\n", title="My Trades")
    actions = [(o["kind"], o["attribute"], o["numeric"]) for o in trades["observations"]]
    check("executed transactions and spending are recorded without guessing the resource",
          ("market_transaction", "sold", 8752.0) in actions
          and ("market_transaction", "bought", 178.0) in actions
          and ("spending", "purchases", 178.0) in actions
          and all(o["subject"] == "stock market" for o in trades["observations"]),
          str(actions))
    check("spending notes do not attribute it to a production decision",
          any("not attributed to a specific production" in o["notes"]
              for o in trades["observations"] if o["kind"] == "spending"),
          str(trades["observations"]))

    parsed = economy.parse_economics_text(
        "Food stockpile: 4000\nFood production per hour: 100/h\n", screen="resource_overview")
    result = economy.observe_item(cid, {
        "screen": "resource_overview", "text": "Food stockpile: 4000\n",
        "panel_words": [], "path": "frame.png"})
    check("observe_item ingests economic panels into persistent memory",
          result["added"] >= 1 and economy.metric(cid, "resource_stockpile", "food",
                                                   "stockpile") is not None, str(result))
    # Live status remains unchanged in semantics but carries the economic breakdown.
    from lwc import live as live_module
    db_path = db.init_db()
    engine = live_module.LiveRecon(cid, db_path=db_path)
    snapshot = engine.snapshot()
    check("live snapshot includes an economic breakdown without changing live state",
          "economic_breakdown" in snapshot and snapshot["state"] == "off"
          and snapshot["economic_breakdown"].get("metrics", 0) >= 1,
          str(snapshot.get("economic_breakdown")))
    check("parsed variable was recognised on test data",
          len(parsed["observations"]) == 2, str(parsed))


def test_memory_protection_and_disruption():
    cid = _fresh("lwc_econ_memory_")
    t0 = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)
    first = economy.observe(cid, [
        {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
         "value": "1000", "numeric": 1000, "confidence": 0.9},
        {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
         "value": "100", "numeric": 100, "confidence": 0.9},
        {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
         "value": "200", "numeric": 200, "confidence": 0.9},
    ], observed_at=t0.isoformat(), source="panel")
    check("initial observations are stored with history and provisional status",
          first["added"] == 3 and len(economy.history(cid)) == 3
          and economy.metric(cid, "resource_stockpile", "food", "stockpile")["display_status"]
          == "provisional", str(first))

    # A change is recorded with delta and a disruption without cause attribution.
    economy.observe(cid, [{"kind": "resource_stockpile", "subject": "goods",
                           "attribute": "stockpile", "value": "1000", "numeric": 1000,
                           "confidence": 0.9}], observed_at=t0.isoformat())
    economy.observe(cid, [{"kind": "resource_stockpile", "subject": "goods",
                           "attribute": "stockpile", "value": "600", "numeric": 600,
                           "confidence": 0.9}],
                    observed_at=(t0 + timedelta(hours=1)).isoformat(), source="ocr")
    goods_history = economy.history(cid, subject="goods", attribute="stockpile")
    disruptions = economy.disruptions(cid)
    check("resource changes keep previous value and delta",
          len(goods_history) == 2 and goods_history[-1]["delta"] == -400, str(goods_history))
    check("economic disruption is recorded without attributing the cause",
          len(disruptions) == 1 and disruptions[0]["kind"] == "stockpile_drop"
          and "Cause not attributed" in disruptions[0]["detail"], str(disruptions))

    # Forecasting with a known shortage.
    now = t0 + timedelta(hours=2)
    fc = economy.forecast(cid, now=now)
    food = fc["projections"]["food"]
    check("projection estimates time to shortage and future availability",
          food["stockpile"] == 1000 and food["net"] == -100
          and abs(food["time_to_shortage_hours"] - 10.0) < 0.01
          and abs(food["available_at"]["6"]["value"] - 400.0) < 0.01,
          str({k: food[k] for k in ("stockpile", "net", "time_to_shortage_hours",
                                    "available_at")}))
    check("projection separates observed inputs and labels itself a projection",
          food["observed_inputs"]["stockpile"] == 1000
          and food["note"].startswith("Projection from observed values")
          and fc["basis"] == "projection", str(food.get("note")))
    check("forecast text clearly separates projections from observations",
          "FORECASTS (projections" in fc["text"] and "status projection" in fc["text"]
          and any("Projected Food shortage" in b["title"] and b["basis"] == "projection"
                  for b in fc["bottlenecks"]), fc["text"][:600])
    check("emergency reserve and sustainable production are estimated",
          food["reserve_needed_24h"] == 4800 and food["reserve_shortfall"] > 0
          and fc["sustainable_production"]["food"]["sustainable_per_hour"] == 0.0,
          str((food.get("reserve_needed_24h"), food.get("reserve_shortfall"))))

    # Confirm and protect from wrong OCR.
    confirmed = economy.confirm_metric(cid, "resource_stockpile", "food", "stockpile", "1500",
                                       observed_at=now.isoformat(), note="player fix")
    check("manual correction stores a player-confirmed value",
          bool(confirmed["confirmed"]) and confirmed["numeric"] == 1500
          and confirmed["evidence_class"] == "manual", str(confirmed))
    wrong = economy.observe(cid, [{"kind": "resource_stockpile", "subject": "food",
                                   "attribute": "stockpile", "value": "900", "numeric": 900,
                                   "confidence": 0.95}], observed_at=now.isoformat(),
                            source="ocr")
    kept = economy.metric(cid, "resource_stockpile", "food", "stockpile")
    conflicts = economy.conflicts(cid)
    check("wrong OCR observation opens a conflict and cannot overwrite confirmed value",
          wrong["conflicts"] == 1 and kept["numeric"] == 1500 and bool(kept["confirmed"])
          and len(conflicts) == 1 and conflicts[0]["new_value"] == "900", str((wrong, kept)))
    same_value = economy.confirm_metric(cid, "resource_production", "food", "per_hour", "100",
                                        observed_at=now.isoformat())
    check("confirming an already matching value marks it player-confirmed",
          bool(same_value["confirmed"]) and same_value["evidence_class"] == "manual",
          str(same_value))
    replaced = economy.confirm_metric(cid, "resource_stockpile", "food", "stockpile", "1600",
                                      observed_at=(now + timedelta(hours=1)).isoformat())
    history = economy.history(cid, kind="resource_stockpile", subject="food",
                              attribute="stockpile")
    check("a later manual correction replaces the value, keeps history and resolves conflict",
          replaced["numeric"] == 1600 and not economy.conflicts(cid)
          and len(economy.conflicts(cid, open_only=False)) == 1
          and len(history) == 3 and history[-1]["delta"] == 100
          and history[-1]["confirmed"] == 1, str(history))

    # Stale observations become outdated.
    old = economy.forecast(cid, now=now + timedelta(hours=48))
    items = economy.metrics(cid, now=now + timedelta(hours=48))
    check("observations older than the freshness window are marked outdated",
          any(item["kind"] == "resource_production" and item["freshness"] == "outdated"
              for item in items), str([(i["subject"], i["freshness"]) for i in items]))
    check("stale forecast still reports data freshness instead of pretending it is current",
          old["projections"]["food"]["observed_inputs"]["freshness"] == "outdated",
          str(old["projections"]["food"]["observed_inputs"]))


def test_planner_and_strategic_integration():
    cid = _fresh("lwc_econ_plan_")
    observations = []
    for resource in ("food", "goods", "metal", "oil", "rare", "manpower", "money"):
        observations += [
            {"kind": "resource_stockpile", "subject": resource, "attribute": "stockpile",
             "value": "50000", "numeric": 50000, "confidence": 0.9},
            {"kind": "resource_production", "subject": resource, "attribute": "per_hour",
             "value": "100", "numeric": 100, "confidence": 0.9},
            {"kind": "resource_consumption", "subject": resource, "attribute": "per_hour",
             "value": "50", "numeric": 50, "confidence": 0.9},
        ]
    economy.observe(cid, observations)

    result = economy.evaluate_plan(cid, [
        {"type": "unit", "name": "Infantry", "level": 1, "quantity": 2},
        {"type": "building", "name": "Barracks", "province": "Topeka"},
        {"type": "research", "name": "Infantry upgrade",
         "costs": {"money": 2000, "food": 1500}, "time_seconds": 7200},
    ])
    unit, building, research = result["items"]
    check("planner uses local ruleset costs and minimum unit time",
          unit["costs"] == {"food": 2200.0, "manpower": 1900.0, "metal": 500.0,
                            "money": 1600.0}
          and unit["total_time_seconds"] == 12600.0 and unit["costs_known"] is True,
          str((unit.get("costs"), unit.get("total_time_seconds"))))
    check("planner evaluates affordability and economic sustainability",
          unit["affordability"]["affordable_now"] is True
          and unit["affordability"]["sustainable"] is True
          and unit["economic_sustainability"] == "Sustainable now", str(unit))
    check("planner reports opportunity costs and capacity uncertainty",
          any(entry["resource"] == "food" and entry["share_of_stockpile_percent"] == 4.4
              for entry in unit["opportunity_cost"])
          and "Production capacity not observed" in unit["capacity_note"],
          str(unit.get("opportunity_cost")) + unit.get("capacity_note", ""))
    check("building without a local cost data is flagged instead of guessed",
          building["costs_known"] is False and building["costs"] == {}
          and any("no observed cost data" in warning for warning in building["warnings"]),
          str((building.get("costs_known"), building.get("warnings"))))
    check("research with explicit costs and time is evaluated",
          research["costs"] == {"money": 2000.0, "food": 1500.0}
          and research["total_time_seconds"] == 7200.0 and research["costs_known"] is True,
          str(research))
    check("planner remains advisory and never takes action",
          result["advisory_only"] is True and result["action_taken"] == "none"
          and "nothing is started" in economy.plan_text(result).lower(),
          str((result.get("advisory_only"), result.get("action_taken"))))
    check("planner explains defensive requirement and strategic usefulness",
          "defensive_requirement" in unit and "needed" in unit["defensive_requirement"]
          and unit["strategic_usefulness"].get("label") in ("Low", "Medium", "High"),
          str(unit.get("defensive_requirement")))

    comparison = economy.compare_plans(cid, [
        {"name": "One", "items": [{"type": "unit", "name": "Infantry", "level": 1,
                                   "quantity": 1}]},
        {"name": "Two", "items": [{"type": "unit", "name": "Infantry", "level": 1,
                                   "quantity": 2}]},
    ])
    check("planner compares saved plans by costs, time and affordability",
          comparison["ranking"] == ["One", "Two"] and comparison["differences"]
          and comparison["differences"][0]["cost_difference_first_minus_second"]
          and comparison["differences"][0]["time_difference_seconds"] == -6300.0,
          str(comparison["differences"]))
    check("plan comparison text is advisory",
          "advisory only" in economy.compare_plans_text(comparison).lower()
          and "no action is taken" in economy.compare_plans_text(comparison).lower(),
          economy.compare_plans_text(comparison)[:200])

    # Strategic integration: objective to finish second and keep peace.
    command.save_profile(cid, {
        "desired_finish": "Secure second place while maintaining peace with Friendland",
        "economic_priorities": "Keep economic stability and defensive readiness",
    })
    command.add_agreement(cid, "non_aggression", "Friendland", terms="No attacks.")
    recommendations = economy.recommendations(cid)
    strategic = recommendations["strategic"]
    check("objective and agreement select stability and defence posture",
          strategic["posture"] == "stability_defense"
          and "economic stability" in strategic["policy"]
          and "defensive readiness" in strategic["policy"]
          and "unnecessary expansion" in strategic["policy"], str(strategic))
    check("strategic posture cites Command Center and agreement evidence",
          any("Friendland" in item or "objective" in item.lower()
              for item in strategic.get("evidence", [])), str(strategic.get("evidence")))
    check("recommendations include a strategic posture entry and stay advisory",
          any(rec["category"] == "Strategy" and "stability" in rec["title"]
              for rec in recommendations["recommendations"])
          and recommendations["action_taken"] == "none", str(recommendations["summary"]))
    check("planning text integrates strategic context and agreement guard",
          "ADVISORY ECONOMIC RECOMMENDATIONS" in economy.planning_text(cid)
          and "Advisory only" in economy.plan_text(result) or
          "advisory" in economy.planning_text(cid).lower(),
          economy.planning_text(cid)[:200])
    plan_after = economy.evaluate_plan(cid, [{"type": "unit", "name": "Infantry",
                                              "level": 1, "quantity": 1}])
    check("plan recommendations use the recorded stability and defence objective",
          plan_after["strategic_context"].get("posture") == "stability_defense"
          and any("Strategic alignment check" in rec["title"]
                  for rec in plan_after.get("recommendations", [])),
          str(plan_after.get("strategic_context", {}).get("posture")))


def test_coverage_guided_and_ui():
    cid = _fresh("lwc_econ_ui_")
    cov = economy.coverage(cid)
    check("coverage starts with all 12 economic groups missing",
          cov["total"] == 12 and cov["covered"] == 0 and cov["percent"] == 0, str(cov["percent"]))
    guide = economy.guided_collection_text(cid)
    check("guided economic collection lists the in-game panels to open",
          all(label in guide for label in ("Resource Overview", "Province Administration",
                                           "Construction", "Military Production", "Research",
                                           "Stock Market"))
          and "never clicks" in guide and "GUIDED ECONOMIC PANEL COLLECTION" in guide,
          guide[:500])
    geography_guide = geography.guided_collection_text(cid) if hasattr(
        geography, "guided_collection_text") else ""
    army_guide = army_detail.guided_collection_text(cid)
    check("Guided Army Collection and economic guide are both preserved",
          "GUIDED ARMY PANEL COLLECTION" in army_guide
          and "GUIDED ECONOMIC PANEL COLLECTION" in army_guide
          and "Army Information panel" in army_guide and "Win+Shift+S" in army_guide,
          army_guide[:200])
    check("geographic planning remains available",
          "STRATEGIC PLANNING" in geography.planning_text(cid),
          geography.planning_text(cid)[:120])
    if geography_guide:
        check("geographic guided collection remains present",
              "never clicks" in geography_guide or "Open" in geography_guide,
              geography_guide[:120])

    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_econ_ui_test_")
    db.init_db()
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.withdraw()
    _pump(app, 0.3)
    try:
        cid = app.campaign_id
        economy.observe(cid, [
            {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
             "value": "10000", "numeric": 10000, "confidence": 0.9},
            {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
             "value": "200", "numeric": 200, "confidence": 0.9},
            {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
             "value": "50", "numeric": 50, "confidence": 0.9},
        ], observed_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
        economy.observe(cid, [{"kind": "resource_stockpile", "subject": "food",
                               "attribute": "stockpile", "value": "9800", "numeric": 9800,
                               "confidence": 0.9}])
        tabs = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        check("Economic Intelligence has its own notebook tab after Strategic Map",
              len(tabs) >= 14 and "Economic Intelligence" in tabs[13], str(tabs))
        app.open_economic_intelligence(0)
        _pump(app, 0.3)
        ec = app.economic_intelligence
        check("open_economic_intelligence selects the tab",
              app.notebook.index("current") == 13, str(app.notebook.index("current")))
        subtabs = [ec.tabs.tab(i, "text") for i in range(ec.tabs.index("end"))]
        check("dashboard has overview, trends, planner, coverage and corrections sections",
              len(subtabs) == 5
              and any("Warnings" in text for text in subtabs)
              and any("Trends" in text for text in subtabs)
              and any("Planner" in text for text in subtabs)
              and any("Coverage" in text for text in subtabs)
              and any("Corrections" in text for text in subtabs), str(subtabs))
        check("resource overview table shows tracked resources and observed values",
              len(ec.resource_tree.get_children()) == len(economy.TRACKED)
              and "Coverage:" in ec.summary_label.cget("text"),
              ec.summary_label.cget("text"))
        check("shortage/projection panel reports observed economy and missing data",
              "SHORTAGE WARNINGS" in ec.warning_text.get("1.0", "end")
              and "No economic disruptions recorded yet" in ec.warning_text.get("1.0", "end"),
              ec.warning_text.get("1.0", "end")[:200])
        check("forecast panel labels projections and observation status",
              "ECONOMIC INTELLIGENCE AND PLANNING" in ec.forecast_text.get("1.0", "end")
              and "FORECASTS (projections" in ec.forecast_text.get("1.0", "end"),
              ec.forecast_text.get("1.0", "end")[:200])
        check("trend canvas draws a sparkline from stored history",
              len(ec.trend_canvas.find_all()) > 0,
              str(len(ec.trend_canvas.find_all())))
        check("coverage and guided collection panels are populated",
              "ECONOMIC INTELLIGENCE COVERAGE" in ec.coverage_text.get("1.0", "end")
              and "GUIDED ECONOMIC PANEL COLLECTION" in ec.guided_text.get("1.0", "end"),
              ec.guided_text.get("1.0", "end")[:120])

        # Planner through the UI.
        ec.plan_name_var.set("Infantry")
        ec.plan_level_var.set("1")
        ec.plan_qty_var.set("1")
        ec.add_plan_item()
        ec.evaluate_plan()
        _pump(app, 0.1)
        planner_text = ec.planner_text.get("1.0", "end")
        check("production planner form evaluates a unit and displays advice",
              "PLAN EVALUATION" in planner_text and "Infantry" in planner_text
              and "Advisory only: nothing is started" in planner_text, planner_text[:300])
        ec.plan_qty_var.set("2")
        ec.add_plan_item()
        ec.evaluate_plan()
        ec.save_plan()
        ec.clear_saved_plans()
        ec._saved_plans = [
            {"name": "A", "items": [{"type": "unit", "name": "Infantry", "level": 1,
                                     "quantity": 1}]},
            {"name": "B", "items": [{"type": "unit", "name": "Infantry", "level": 1,
                                     "quantity": 2}]},
        ]
        ec.compare_plans()
        _pump(app, 0.1)
        compare_shown = ec.planner_text.get("1.0", "end")
        check("planner compares saved plans through the UI",
              "PLAN COMPARISON" in compare_shown
              and "no action is taken" in compare_shown.lower(),
              compare_shown[:200])

        # Manual correction, protection and conflict display in the UI.
        ec.corr_kind_var.set("resource_stockpile")
        ec.corr_subject_var.set("Food")
        ec.corr_attribute_var.set("stockpile")
        ec.corr_value_var.set("12345")
        ec.save_correction()
        _pump(app, 0.2)
        confirmed = economy.metric(cid, "resource_stockpile", "food", "stockpile")
        check("manual correction form saves a protected player-confirmed value",
              bool(confirmed["confirmed"]) and confirmed["numeric"] == 12345
              and "player-confirmed" in ec.correction_status.cget("text"),
              ec.correction_status.cget("text"))
        economy.observe(cid, [{"kind": "resource_stockpile", "subject": "food",
                               "attribute": "stockpile", "value": "100", "numeric": 100,
                               "confidence": 0.95}], source="wrong-ocr")
        ec.refresh()
        _pump(app, 0.1)
        check("UI keeps confirmed value and shows the rejected OCR conflict",
              economy.metric(cid, "resource_stockpile", "food", "stockpile")["numeric"] == 12345
              and "confirmed value kept" in ec.conflict_text.get("1.0", "end")
              and len(ec.metrics_tree.get_children()) >= 1,
              ec.conflict_text.get("1.0", "end")[:200])
        check("correction/records table includes status and freshness columns",
              "confirmed" in ec.metrics_tree.item(
                  ec.metrics_tree.get_children()[0], "values")[4]
              or any("confirmed" in str(ec.metrics_tree.item(row, "values"))
                     for row in ec.metrics_tree.get_children()),
              str([ec.metrics_tree.item(row, "values") for row in ec.metrics_tree.get_children()]))

        # Sidebar shortcut and workspace mode.
        buttons = []

        def walk(widget):
            for child in widget.winfo_children():
                try:
                    if child.winfo_class() == "TButton":
                        buttons.append((child.cget("text"), child))
                except Exception:          # noqa: BLE001
                    pass
                walk(child)

        walk(app.workspace_sidebar)
        econ_button = next((button for text, button in buttons if text == "Economic intel"), None)
        check("compact sidebar exposes an Economic intel shortcut",
              econ_button is not None, str([text for text, _b in buttons]))
        if econ_button is not None:
            app.notebook.select(app.intel_center_tab if hasattr(app, "intel_center_tab") else 1)
            econ_button.invoke()
            _pump(app, 0.2)
            check("sidebar Economic intel button opens the tab",
                  app.notebook.index("current") == 13, str(app.notebook.index("current")))
        app._set_workspace_mode(True)
        _pump(app, 0.1)
        check("workspace mode keeps the Economic Intelligence tab visible and compact",
              str(app.notebook.tab(13, "state")) == "normal"
              and "Econ" in app.notebook.tab(13, "text"),
              str(app.notebook.tab(13, "text")))
        app._set_workspace_mode(False)

        # Command Center and Military Intelligence sections.
        cc = app.command_center
        cc_tabs = [cc.tabs.tab(i, "text") for i in range(cc.tabs.index("end"))]
        check("Command Center has an Economic & Planning section",
              len(cc_tabs) >= 6 and "Economic" in cc_tabs[5], str(cc_tabs))
        cc.refresh()
        _pump(app, 0.1)
        check("Command Center economic section shows integrated planning",
              "ECONOMIC INTELLIGENCE AND PLANNING" in cc.economy_text.get("1.0", "end"),
              cc.economy_text.get("1.0", "end")[:120])
        mc = app.military_center
        mc_tabs = [mc.tabs.tab(i, "text") for i in range(mc.tabs.index("end"))]
        check("Military Intelligence has an Economic & Planning section",
              len(mc_tabs) >= 8 and "Economic" in mc_tabs[7], str(mc_tabs))
        mc.refresh()
        _pump(app, 0.1)
        check("Military Intelligence economic section shows integrated planning",
              "ECONOMIC INTELLIGENCE AND PLANNING" in mc.economy_text.get("1.0", "end"),
              mc.economy_text.get("1.0", "end")[:120])
    finally:
        try:
            app._on_close()
        except Exception:                  # noqa: BLE001
            pass


def main() -> int:
    test_schema_and_integrity()
    test_recognition_and_rejection()
    test_market_and_live_ingestion()
    test_memory_protection_and_disruption()
    test_planner_and_strategic_integration()
    test_coverage_guided_and_ui()
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    for message in CHECKS["messages"]:
        print("FAIL:", message)
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
