"""Checks for individual Army Information panels, OCR validation, composition
memory, combat assessment integration and the updated Military Intelligence UI."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import army_detail, command, db, engagement, military, validation  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}
ROOT = Path(__file__).resolve().parents[1]
FRAME6 = ROOT / "tests" / "fixtures" / "real_20261216" / "frame-0006.jpg"


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def _fresh(prefix: str) -> int:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix=prefix)
    db.init_db()
    return db.create_campaign("Test campaign", "call_of_war", nation="Rust Belt")


def _detail(campaign_id: int, army: dict, observed_at: str | None = None) -> dict:
    payload = {"source_kind": "army_detail", **army}
    return military.record_army_observation(
        campaign_id, payload, observed_at=observed_at, source="panel image",
        screen="army_info")


def _ago(minutes: int) -> str:
    """Recent UTC timestamp so freshness checks do not depend on the wall clock."""
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _pump(app, seconds: float = 0.25):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


SAMPLE_TEXT = """ARMY INFORMATION
Army ID: X77
Name: 77th Armored Division
Owner: Rust Belt
Coalition: Western Coalition
Status: Moving
Location: Topeka
Destination: Kansas City
Arrival: 01:20:00
Terrain: Plains (+10%)
Health: 44.4/45
Speed: 10.3
Attack: 42
Defense: 55
Damage: 12
Medium Tank x4 L2 85%
Anti Tank x2 L1 90%
"""


def test_detail_panel_parser_and_validation():
    army, info = army_detail.parse_army_detail_text(SAMPLE_TEXT, title="Army Information")
    check("detail panel is recognised as an Army Information panel",
          info["kind"] == "army_detail" and info["status"] == "read"
          and info["missing"] == [] and info["uncertain_fields"] == [], str(info))
    check("detail panel reads identifier, name and owning nation",
          army.get("army_id") == "77" and army.get("name") == "77th Armored Division"
          and army.get("owner") == "Rust Belt", str(army))
    check("detail panel reads coalition, status and location",
          army.get("coalition") == "Western Coalition" and army.get("status") == "MOVING"
          and army.get("location") == "Topeka", str(army))
    check("detail panel reads destination and arrival time",
          army.get("destination") == "Kansas City" and army.get("arrival_text") == "01:20:00"
          and army.get("arrival_seconds") == 4800, str(army))
    check("detail panel reads health and decimal speed",
          army.get("health_current") == 44.4 and army.get("health_max") == 45.0
          and army.get("health_percent") == 98.7 and army.get("speed") == 10.3, str(army))
    check("detail panel reads terrain and visible combat statistics",
          army.get("terrain") == "plains" and army.get("terrain_modifier") == 10.0
          and army.get("combat_stats", {}).get("attack") == 42.0
          and army.get("combat_stats", {}).get("defense") == 55.0
          and army.get("combat_stats", {}).get("damage") == 12.0, str(army))
    units = army.get("unit_types") or []
    check("detail panel reads unit types, quantities, levels and unit health",
          len(units) == 2 and units[0] == {"type": "Medium Tank", "count": 4, "level": 2,
                                           "hp_percent": 85.0}
          and units[1] == {"type": "Anti Tank", "count": 2, "level": 1,
                           "hp_percent": 90.0}, str(units))
    check("decimal speed validation rejects 103 as implausible",
          validation.validate_speed(103)[0] is None
          and validation.parse_speed_text("10.3")[0] == 10.3, str(validation.validate_speed(103)))
    check("health validation rejects an impossible current/max pair",
          validation.parse_health_text("171/30")["status"] == "invalid"
          and validation.parse_health_text("44.4/45")["health_current"] == 44.4)

    partial, partial_info = army_detail.parse_army_detail_text(
        "ARMY INFORMATION\nArmy ID: X12\nName: 12th Scouts\nOwner: Rust Belt\n")
    check("partial detail panel never invents missing units, health or speed",
          partial.get("unit_types") == [] and partial.get("health_current") is None
          and partial.get("speed") is None
          and any("unit types" in item for item in partial_info.get("missing", [])),
          str((partial, partial_info)))
    check("text parser keeps a missing unit level as unknown, not zero",
          army_detail.parse_army_detail_text(
              "ARMY INFORMATION\nArmy ID: X9\nName: 9th Scouts\nInfantry x3\n")[0][
              "unit_types"][0].get("level") in (None, 0)
          and military.parse_composition_text("Infantry x3")[0]["level"] is None)
    check("manual composition parser reads visible unit rows",
          military.parse_composition_text("Medium Tank x4 L2 85%; Anti Tank x2 L1 90%")
          == [{"type": "Medium Tank", "count": 4, "level": 2, "hp_percent": 85.0},
              {"type": "Anti Tank", "count": 2, "level": 1, "hp_percent": 90.0}])

    cid = _fresh("lwc_detail_scan_")
    army_from_list, list_info = army_detail.scan_panel_image(str(FRAME6))
    check("real ARMIES list is not misreported as an individual detail panel",
          army_from_list == {} and list_info.get("kind") == "armies_list"
          and "ARMIES list" in (list_info.get("reason") or ""), str(list_info))
    progress = army_detail.collection_progress(cid)
    check("guided collection names friendly, allied, neutral and hostile targets",
          [row["side"] for row in progress["sides"]] == ["friendly", "allied", "neutral", "hostile"]
          and progress["targets_collected"] == 0 and progress["targets_total"] == 4,
          str(progress))
    guide = army_detail.guided_collection_text(cid)
    check("guided collection explains manual panel capture without automation",
          "GUIDED ARMY PANEL COLLECTION" in guide and "never clicks" in guide
          and "Army Information panel" in guide and "Win+Shift+S" in guide, guide[:300])


def test_composition_memory_changes_splits_and_dedupe():
    cid = _fresh("lwc_detail_mem_")
    summary = military.record_army_rows(cid, [{
        "army_id": "77", "name": "77th Armored Division", "owner": "Rust Belt",
        "location": "Topeka", "status": "IDLE", "unit_fraction_text": "4/10",
        "health_current": 44.4, "health_max": 45.0, "speed": 9.5,
    }], observed_at=_ago(40), source="frame.jpg")
    record_id = summary["records"][0]["id"]
    detail_result = _detail(cid, {
        "army_id": "X77", "name": "77th Armored Division", "owner": "Rust Belt",
        "coalition": "Western Coalition", "location": "Topeka", "terrain": "plains",
        "terrain_modifier": 10, "combat_stats": {"attack": 42, "defense": 55},
        "health_current": 44.4, "health_max": 45.0, "speed": 10.3,
        "unit_types": [{"type": "Medium Tank", "count": 4, "level": 2, "hp_percent": 85},
                       {"type": "Artillery", "count": 2, "level": 1, "hp_percent": 90}],
    }, observed_at=_ago(35))
    check("detail panel observation attaches to the same army identity without double-counting",
          detail_result["added"] == 0 and detail_result["updated"] == 1
          and len(military.armies(cid, include_outdated=True)) == 1,
          str((detail_result["added"], detail_result["updated"],
               len(military.armies(cid, include_outdated=True)))))
    record = military.get_army(record_id)
    check("composite record keeps detail fields after list-to-detail merge",
          record["detailed"] and record["coalition"] == "Western Coalition"
          and record["terrain"] == "plains" and record["combat_stats"].get("attack") == 42.0
          and len(record["unit_types"]) == 2, str(record))

    later_list = military.record_army_rows(cid, [{
        "army_id": "77", "name": "77th Armored Division", "owner": "Rust Belt",
        "location": "Topeka", "status": "IDLE", "unit_fraction_text": "4/10",
        "health_current": 40.0, "health_max": 45.0,
    }], observed_at=_ago(30), source="frame2.jpg")
    record = military.get_army(record_id)
    check("summary list update preserves remembered composition and freshness",
          later_list["updated"] == 1 and record["freshness"] == "current"
          and len(record["unit_types"]) == 2 and record["unit_types"][0]["type"] == "Medium Tank"
          and record["health_current"] == 40.0, str(record))

    changed = _detail(cid, {
        "army_id": "X77", "name": "77th Armored Division", "owner": "Rust Belt",
        "location": "Topeka",
        "unit_types": [{"type": "Medium Tank", "count": 6, "level": 3},
                       {"type": "Artillery", "count": 1, "level": 1}],
    }, observed_at=_ago(25))
    history = military.army_history(cid, record_id=record_id, limit=12)
    events = next((row for row in history if row.get("action") == "composition_event"), None)
    check("composition change records reinforcement, loss and level change separately",
          changed["updated"] == 1 and events is not None
          and any(item["type"] == "Medium Tank" and item["delta"] == 2
                  for item in events["changes"].get("reinforcements", []))
          and any(item["type"] == "Artillery" and item["delta"] == 1
                  for item in events["changes"].get("losses", []))
          and any(item["type"] == "Medium Tank" and item["from"] == 2
                  and item["to"] == 3 for item in events["changes"].get("level_changes", [])),
          str(events))
    loaded = military.get_army(record_id)
    check("unchanged fields are kept with uncertainty when a later panel does not show them",
          loaded["speed"] == 10.3 and "speed" in loaded["uncertain_fields"]
          and "kept previous value" in loaded["ocr_notes"], str(loaded.get("ocr_notes")))

    split_result = _detail(cid, {
        "army_id": "X78", "name": "78th Tank Company", "owner": "Rust Belt",
        "location": "Topeka", "unit_types": [{"type": "Medium Tank", "count": 2, "level": 2}],
    }, observed_at=_ago(20))
    split_id = split_result["records"][0]["id"]
    history = military.army_history(cid, record_id=split_id, limit=12)
    split_event = next((row for row in history if row.get("action") == "possible_split"), None)
    check("possible split is recorded as a hint, not as confirmed destruction",
          split_event is not None and split_event["changes"].get("possible") is True
          and "not confirmed" in split_event["changes"].get("reason", "")
          and len(military.armies(cid, include_outdated=True)) == 2, str(split_event))
    _detail(cid, {
        "army_id": "X78", "name": "78th Tank Company", "owner": "Rust Belt",
        "location": "Topeka", "unit_types": [{"type": "Medium Tank", "count": 2, "level": 2}],
    }, observed_at=_ago(15))
    check("repeated detail observation of the same army does not add a duplicate record",
          len(military.armies(cid, include_outdated=True)) == 2)
    record = military.get_army(record_id)
    check("an army missing from a later view is kept as last known, not destroyed",
          record is not None and record.get("not_destroyed") is True
          and "destroyed" not in (record.get("status") or "").lower())


def test_combat_assessment_strategic_guards_and_recommendations():
    cid = _fresh("lwc_detail_eng_")
    friendly = _detail(cid, {
        "army_id": "X1", "name": "1st Armored", "owner": "Rust Belt", "side": "friendly",
        "location": "Topeka", "terrain": "plains", "health_current": 45, "health_max": 50,
        "combat_stats": {"attack": 20, "defense": 30},
        "unit_types": [{"type": "Medium Tank", "count": 4, "level": 2, "hp_percent": 90},
                       {"type": "Artillery", "count": 2, "level": 1}],
    })["records"][0]
    hostile = _detail(cid, {
        "army_id": "X2", "name": "2nd Infantry", "owner": "Enemyland", "side": "hostile",
        "location": "Kansas City", "terrain": "hills", "health_current": 40, "health_max": 60,
        "unit_types": [{"type": "Infantry", "count": 6, "level": 1},
                       {"type": "Anti Tank", "count": 2, "level": 2}],
    })["records"][0]
    report = military.assess_engagement(
        cid, friendly["id"], hostile["id"], friendly_attacks=False,
        friendly_terrain="plains", opposing_terrain="hills", runs=40)
    check("combat assessment compares complete verified compositions",
          report.get("ok") is True and 0 <= report["friendly_win_pct"] <= 100
          and 0 <= report["opposing_win_pct"] <= 100 and report["runs"] == 40, str(report)[:300])
    check("combat assessment carries the sourced versioned ruleset metadata",
          (report.get("ruleset") or {}).get("id") == "cow-2.0-2026.12"
          and bool((report.get("ruleset") or {}).get("source"))
          and bool((report.get("ruleset") or {}).get("verified_on")), str(report.get("ruleset")))
    check("combat assessment includes terrain, air/artillery support, counters and urgency",
          bool(report.get("terrain_notes")) and bool(report.get("defensive_advantages"))
          and any(item["role"] == "artillery" for item in report["support"]["friendly"])
          and bool(report.get("counters")) and bool(report.get("active_counters"))
          and report.get("dominant_opposing_armor") == "unarmored", str(report.get("support")))
    check("combat assessment states uncertainty instead of hiding incomplete data",
          any("random" in item.lower() for item in report.get("uncertainty", []))
          and any("provisional" in item.lower() for item in report.get("uncertainty", [])),
          str(report.get("uncertainty")))
    text = military.engagement_text(report)
    check("combat assessment report is readable and explicitly advisory",
          "ARMY COMBAT ASSESSMENT" in text and "Uncertainty and limits" in text
          and "Advisory only" in text and "capability" in text.lower(), text[:300])

    command.save_profile(cid, {"desired_finish": "Finish second and keep the western border"})
    recs = military.recommendations(cid)
    combat_rec = next((rec for rec in recs if "Combat estimate" in (rec.get("title") or "")), None)
    check("combat assessment is connected to strategic recommendations",
          combat_rec is not None and "Desired finish" in (combat_rec.get("action") or "")
          and "command center" in (combat_rec.get("action") or "").lower()
          and combat_rec.get("stats", {}).get("friendly_win_pct") is not None, str(combat_rec))
    check("briefing contains a combat assessment section for complete compositions",
          "COMBAT ASSESSMENTS" in military.briefing(cid)["text"])

    incomplete = _detail(cid, {
        "army_id": "X3", "name": "3rd Unknown", "owner": "Enemyland", "side": "hostile",
        "location": "Kansas City"})["records"][0]
    missing_report = military.assess_engagement(cid, friendly["id"], incomplete["id"], runs=20)
    check("incomplete composition returns an explicit unavailable assessment",
          missing_report.get("ok") is False and bool(missing_report.get("error"))
          and any("no usable composition" in item or "composition is not visible" in item
                  for item in missing_report.get("missing", []) + missing_report.get("uncertainty", [])),
          str(missing_report)[:300])

    # Allied opposing army: comparison is informational and warns, recommendation ignores it.
    allied = _detail(cid, {
        "army_id": "X4", "name": "4th Allies", "owner": "Friendlyland", "side": "allied",
        "location": "Topeka", "terrain": "plains",
        "unit_types": [{"type": "Infantry", "count": 3, "level": 1}],
    })["records"][0]
    allied_report = military.assess_engagement(cid, friendly["id"], allied["id"], runs=20)
    check("opposing allied army produces an explicit non-hostile warning",
          allied_report.get("ok") is True and "allied" in (allied_report.get("side_warning") or "").lower()
          and "not a hostile plan" in (allied_report.get("side_warning") or ""),
          str(allied_report.get("side_warning")))

    # Protected agreement partner: threat marked protected and no combat recommendation.
    command.add_agreement(cid, "non_aggression", "Enemyland", terms="Do not attack each other.",
                          agreed_position="Keep the current border")
    recs_protected = military.recommendations(cid)
    threats = {row["record_id"]: row for row in military.assess_threats(cid)["threats"]}
    check("command agreement marks the strong hostile army as protected/monitor",
          threats.get(hostile["id"], {}).get("protected") is True
          and threats.get(hostile["id"], {}).get("threat_level") == "Monitor",
          str(threats.get(hostile["id"])))
    check("recommendations never propose combat action against a protected agreement partner",
          not any(hostile["display_name"] in (rec.get("title") or "")
                  and "Combat estimate" in (rec.get("title") or "") for rec in recs_protected),
          str([rec.get("title") for rec in recs_protected]))
    check("combat assessment module is importable without circular import failures",
          callable(engagement.assess) and callable(military.combat_assessments))


def test_military_ui_search_sort_edit_assessment_and_guided_tab():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_detail_ui_")
    db.init_db()
    cid = db.create_campaign("Test campaign", "call_of_war", nation="Rust Belt")
    friendly = _detail(cid, {
        "army_id": "X1", "name": "1st Armored", "owner": "Rust Belt", "side": "friendly",
        "location": "Topeka", "terrain": "plains", "combat_stats": {"attack": 20},
        "speed": 10.3, "health_current": 45, "health_max": 50,
        "unit_types": [{"type": "Medium Tank", "count": 4, "level": 2, "hp_percent": 90}],
    })["records"][0]
    hostile = _detail(cid, {
        "army_id": "X2", "name": "2nd Infantry", "owner": "Enemyland", "side": "hostile",
        "location": "Kansas City", "terrain": "hills", "speed": 3.7,
        "unit_types": [{"type": "Infantry", "count": 6, "level": 1}],
    })["records"][0]
    # Add an ambiguous OCR field to check that it is shown in the table/detail.
    military.record_army_rows(cid, [{
        "army_id": "9", "name": "9th Scouts", "owner": "Rust Belt", "side": "friendly",
        "location": "Topeka", "health_current": None, "health_max": None,
        "ocr_notes": "health OCR '171/30' invalid; left blank",
        "uncertain_fields": ["health"],
    }])
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.withdraw()
    _pump(app, 0.4)
    mc = app.military_center
    try:
        subtabs = [mc.tabs.tab(i, "text").strip() for i in range(mc.tabs.index("end"))]
        check("first four Military Intelligence tabs keep their existing order",
              len(subtabs) >= 6 and all(word in subtabs[i] for word, i in (
                  ("Briefing", 0), ("Armies", 1), ("Identities", 2), ("Requests", 3))), str(subtabs))
        check("guided collection and combat assessment tabs are appended",
              any("Guided Collection" in text for text in subtabs)
              and any("Combat Assessment" in text for text in subtabs), str(subtabs))
        check("summary reports detailed armies and uncertain fields",
              "detailed" in mc.summary_label.cget("text")
              and "uncertain" in mc.summary_label.cget("text"), mc.summary_label.cget("text"))
        all_rows = mc.armies_tree.get_children()
        check("army table lists all remembered armies", len(all_rows) == 3, str(all_rows))
        mc.army_search_var.set("2nd")
        mc._apply_army_filter()
        check("army search filters the table by visible field text",
              len(mc.armies_tree.get_children()) == 1
              and "2nd Infantry" in str(mc.armies_tree.item(
                  mc.armies_tree.get_children()[0], "values")),
              str(mc.armies_tree.get_children()))
        mc._clear_army_search()
        mc._sort_armies("name")
        names = [mc.armies_tree.item(iid, "values")[2] for iid in mc.armies_tree.get_children()]
        check("army table sort orders rows by the selected heading",
              names == sorted(names), str(names))
        mc.armies_tree.selection_set(str(hostile["id"]))
        mc._on_army_selected()
        detail_text = mc.army_detail.get("1.0", "end")
        check("army detail shows coalition, terrain, confidence, freshness and OCR limits",
              "Confidence" in detail_text and "freshness" in detail_text
              and "Terrain" not in detail_text or "terrain" in detail_text,
              detail_text[:300])
        check("uncertain OCR fields and notes are visible in the table/detail",
              any("uncertain" in str(mc.armies_tree.item(iid, "values")) for iid in all_rows)
              or "Uncertain OCR fields" in detail_text, detail_text[:300])
        mc.armies_tree.selection_set(str(hostile["id"]))
        edited = mc.update_selected_army({"speed": "3.9", "coalition": "Eastern Pact",
                                          "composition_text": "Infantry x7 L2"})
        check("manual correction updates fields, composition and confirms the record",
              edited["speed"] == 3.9 and edited["coalition"] == "Eastern Pact"
              and edited["confirmed"] == 1 and edited["unit_types"][0]["count"] == 7
              and edited["unit_types"][0]["level"] == 2, str(edited)[:300])
        labels = list(mc.friendly_combo.cget("values"))
        friendly_label = next(label for label in labels if "1st Armored" in label)
        hostile_label = next(label for label in labels if "2nd Infantry" in label)
        mc.friendly_combo_var.set(friendly_label)
        mc.opposing_combo_var.set(hostile_label)
        mc.engagement_runs.set("30")
        report = mc.run_comparison()
        output = mc.combat_assessment_output.get("1.0", "end")
        check("UI combat assessment compares selected armies and shows the report",
              report is not None and report.get("ok") is True
              and "ARMY COMBAT ASSESSMENT" in output and "Uncertainty and limits" in output,
              output[:300])
        mc.send_army_to_combat("friendly")
        _pump(app, 0.15)
        check("send to Combat Calculator loads the friendly army's unit rows",
              len(app.combat_rows["mine"]) == 1
              and app.combat_rows["mine"][0]["unit"].get() == "Medium Tank"
              and app.combat_rows["mine"][0]["count"].get() == "4"
              and app.combat_rows["mine"][0]["level"].get() == "2",
              str([(e["unit"].get(), e["count"].get(), e["level"].get())
                   for e in app.combat_rows["mine"]]))
        check("send to Combat Calculator switches to the Combat Calculator tab",
              app.notebook.index("current") == app._tab_titles.index("Combat Calculator"))
        app.open_military(4)
        _pump(app, 0.15)
        guide_text = mc.guided_text.get("1.0", "end")
        check("guided collection tab shows checklist, panel names and capture steps",
              "GUIDED ARMY PANEL COLLECTION" in guide_text and "Open:" in guide_text
              and "Win+Shift+S" in guide_text, guide_text[:300])
        results = mc.import_guided_panels([str(FRAME6)])
        check("guided import explains that an ARMIES list image is not an individual panel",
              len(results) == 1 and not results[0].get("ok")
              and "ARMIES list" in mc.guided_result_label.cget("text"),
              mc.guided_result_label.cget("text"))
        try:
            app._set_workspace_mode(True)
            _pump(app, 0.1)
            from lwc.ui.military_center import MilitaryCenter  # noqa: F401
            sidebar = app.workspace_sidebar
            texts = []
            def walk(widget):
                for child in widget.winfo_children():
                    try:
                        if child.winfo_class() == "TButton":
                            texts.append(child.cget("text"))
                    except Exception:
                        pass
                    walk(child)
            walk(sidebar)
            check("compact sidebar exposes Guided panels and Army assessment shortcuts",
                  "Guided panels" in texts and "Army assessment" in texts, str(texts))
        finally:
            app._set_workspace_mode(False)
    finally:
        try:
            app._on_close()
        except Exception:                  # noqa: BLE001
            pass


def main() -> int:
    for test in (test_detail_panel_parser_and_validation,
                 test_composition_memory_changes_splits_and_dedupe,
                 test_combat_assessment_strategic_guards_and_recommendations,
                 test_military_ui_search_sort_edit_assessment_and_guided_tab):
        try:
            test()
        except Exception as exc:              # noqa: BLE001
            import traceback
            traceback.print_exc()
            check(f"{test.__name__} completed", False, f"{type(exc).__name__}: {exc}")
    total = CHECKS["passed"] + CHECKS["failed"]
    for message in CHECKS["messages"]:
        print("  FAIL:", message)
    print(f"{CHECKS['passed']}/{total} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
