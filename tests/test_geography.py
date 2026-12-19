"""Checks for persistent strategic map memory, relative positioning, coverage,
planning guards and the Strategic Map UI."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import command, db, geography, military  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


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


def _label(name: str, x: float, y: float, w: float = 70, h: float = 14,
           confidence: float = 0.8) -> dict:
    return {"name": name, "box": [x, y, w, h], "confidence": confidence,
            "height": h, "source": "test"}


def _visual(labels: list[dict], counters: list[dict] | None = None,
            zoom: str = "far", median_h: float = 14.0) -> dict:
    return {"labels": labels, "counters": counters or [],
            "zoom": {"bucket": zoom, "median_label_height": median_h},
            "viewport": {"box": [0, 0, 1286, 1059]}}


def _pump(app, seconds: float = 0.25):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


def test_schema_and_map_memory():
    cid = _fresh("lwc_geo_schema_")
    with db.connect() as conn:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    check("schema version is 9", version and version["value"] == "9", str(version))
    check("geographic tables exist",
          {"geo_province", "geo_observation", "geo_relation", "geo_ownership_history",
           "geo_sighting"} <= tables, str(sorted(tables)))

    labels = [_label("Topeka", 100, 100), _label("Holton", 220, 100),
              _label("Olathe", 100, 210)]
    first = geography.observe_map(cid, _visual(labels), source="view1.png")
    provinces = geography.provinces(cid)
    by_name = {p["name"]: p for p in provinces}
    check("map labels create remembered provinces", len(provinces) == 3
          and first["new_provinces"] == 3, str((len(provinces), first)))
    check("unseen ownership, victory points and production stay empty",
          all(p["owner"] == "" and p["victory_points"] is None and p["production"] == []
              and p["side"] == "unknown" and p["territory"] == "unknown"
              for p in provinces), str(provinces[:1]))
    check("map labels are provisional and timestamped",
          all(p["status"] == "provisional" and p["confirmed"] is False
              and p["last_observed_at"] for p in provinces), str(provinces[:1]))
    relations = geography.relations(cid)
    check("co-visible labels create relative relations", len(relations) == 3,
          str(len(relations)))
    layout = geography.layout(cid)
    check("relative layout places all co-visible provinces",
          all(layout[p["geo_key"]]["placed"] for p in provinces), str(layout))
    check("layout is explicitly relative, not world coordinates",
          all("relative only" in layout[p["geo_key"]]["uncertainty"] for p in provinces),
          str(layout))

    # Pan: same labels shifted by a camera move. Relative positions are unchanged.
    pan_labels = [_label("Topeka", 340, 220), _label("Holton", 460, 220),
                  _label("Olathe", 340, 330)]
    pan = geography.observe_map(cid, _visual(pan_labels), source="view1-pan.png")
    after_pan = geography.relations(cid)
    check("camera pan is detected as the same view",
          pan["duplicate_view"] is True and pan["relations_new"] == 0
          and pan["relations_updated"] == 0, str(pan))
    check("camera pan does not change relative offsets or relation counts",
          [(r["from_key"], r["to_key"], round(r["dx"], 3), round(r["dy"], 3),
            r["observations"]) for r in after_pan] ==
          [(r["from_key"], r["to_key"], round(r["dx"], 3), round(r["dy"], 3),
            r["observations"]) for r in relations], str(after_pan))
    check("camera pan refreshes last observation without duplicating provinces",
          len(geography.provinces(cid)) == 3 and pan["matched_provinces"] == 3, str(pan))

    # Zoom: labels are twice as large and twice as far apart. Normalised offsets stay stable.
    zoom_labels = [_label("Topeka", 100, 100, 140, 28), _label("Holton", 340, 100, 140, 28),
                   _label("Olathe", 100, 320, 140, 28)]
    zoom = geography.observe_map(cid, _visual(zoom_labels, zoom="near", median_h=28.0),
                                 source="view1-zoom.png")
    after_zoom = geography.relations(cid)
    check("zoom view is a new observation, not a duplicate",
          zoom["duplicate_view"] is False and zoom["relations_updated"] == 3, str(zoom))
    check("relative offsets are stable across zoom levels",
          all(abs(a["dx"] - b["dx"]) < 0.05 and abs(a["dy"] - b["dy"]) < 0.05
              for a, b in zip(relations, after_zoom)), str(after_zoom))
    check("zoom view increments relation observations",
          all(r["observations"] == 2 for r in after_zoom), str(after_zoom))
    zoom_layout = geography.layout(cid)
    check("relative layout is stable across zoom",
          all(abs(layout[k]["x"] - zoom_layout[k]["x"]) < 0.2
              and abs(layout[k]["y"] - zoom_layout[k]["y"]) < 0.2 for k in layout),
          str((layout, zoom_layout)))

    # A different view adds a new province and new relations.
    other = geography.observe_map(cid, _visual([
        _label("Topeka", 100, 100), _label("Kansas City", 240, 160)]), source="view2.png")
    check("a new map view adds a new province and relation",
          other["new_provinces"] == 1 and other["relations_new"] == 1
          and len(geography.provinces(cid)) == 4, str(other))
    check("new province is placed relative to a known anchor",
          geography.layout(cid)[geography.resolve_name(cid, "Kansas City")["geo_key"]]["placed"])

    # Conservative OCR variant matching.
    fuzzy = geography.observe_map(cid, _visual([_label("Topekaa", 100, 100)]),
                                  source="ocr-variant.png")
    check("a clear OCR variant matches the known province instead of duplicating it",
          fuzzy["new_provinces"] == 0 and fuzzy["matched_provinces"] == 1
          and len(geography.provinces(cid)) == 4, str(fuzzy))
    check("unrelated names are not merged",
          geography.resolve_name(cid, "Wichita")["matched"] is False)


def test_province_fields_and_ownership_changes():
    cid = _fresh("lwc_geo_fields_")
    result = geography.record_province(cid, "Topeka", {
        "owner": "Rust Belt", "coalition": "Western Coalition", "side": "friendly",
        "victory_points": 5, "resource": "food", "production": [120, 80],
        "infrastructure": ["Barracks", "Fortress"], "fortifications": 3,
        "city": True, "importance": "capital", "notes": "seen in province panel",
    }, confirmed=True, source="manual entry")
    province = result["province"]
    check("manual province fields are stored",
          province["owner"] == "Rust Belt" and province["coalition"] == "Western Coalition"
          and province["victory_points"] == 5 and province["production"] == [120.0, 80.0]
          and province["infrastructure"] == ["Barracks", "Fortress"]
          and province["fortifications"] == 3 and province["city"] == 1
          and province["resource"] == "food", str(province))
    check("manual province is confirmed and friendly",
          province["confirmed"] is True and province["status"] == "confirmed"
          and province["territory"] == "friendly", str(province))
    auto = geography.record_province(cid, "Topeka", {"owner": "Enemyland", "side": "hostile"},
                                     source="map read")
    check("automatic reads cannot overwrite a confirmed province",
          auto["conflicts"] and auto["province"]["owner"] == "Rust Belt"
          and auto["province"]["side"] == "friendly", str(auto))
    check("blocked automatic overwrite does not create a false ownership change",
          geography.ownership_history(cid) == [], str(geography.ownership_history(cid)))

    geography.record_province(cid, "Olathe", {"owner": "Rust Belt", "side": "friendly"},
                              source="province panel")
    changed = geography.record_province(cid, "Olathe", {"owner": "Enemyland", "side": "hostile"},
                                        source="map read")
    history = geography.ownership_history(cid)
    check("observed ownership change is recorded",
          changed["ownership_changed"] is True and len(history) == 1
          and history[0]["previous_owner"] == "Rust Belt"
          and history[0]["new_owner"] == "Enemyland"
          and history[0]["previous_side"] == "friendly"
          and history[0]["new_side"] == "hostile", str(history))
    check("ownership change updates the current province",
          changed["province"]["owner"] == "Enemyland"
          and changed["province"]["side"] == "hostile", str(changed["province"]))

    panel = geography.record_province_panel(cid, [{
        "name": "Holton", "morale": 72, "production": [45, 12], "level": 3,
        "buildings": ["Barracks", "Bunker"], "resource": "metal", "confidence": 0.75,
    }], owner="Rust Belt", source="province_admin.png")
    holton = geography.resolve_name(cid, "Holton")
    stored = next(p for p in geography.provinces(cid) if p["name"] == holton["name"])
    check("Province Administration rows feed geographic memory",
          panel["added"] == 1 and stored["production"] == [45.0, 12.0]
          and stored["infrastructure"] == ["Barracks", "Bunker"]
          and stored["owner"] == "Rust Belt" and stored["data"].get("morale") == 72
          and stored["data"].get("level") == 3, str(stored))
    check("province panel does not invent victory points or fortification levels",
          stored["victory_points"] is None and stored["fortifications"] is None, str(stored))


def test_sightings_do_not_merge_by_count():
    cid = _fresh("lwc_geo_sight_")
    labels = [_label("Topeka", 100, 100), _label("Holton", 300, 100)]
    counters = [
        {"count": 2, "box": [120, 130, 30, 24], "confidence": 0.8,
         "nearest_label": "Topeka", "province": None},
        {"count": 2, "box": [180, 130, 30, 24], "confidence": 0.8,
         "nearest_label": "Topeka", "province": None},
        {"count": 2, "box": [320, 130, 30, 24], "confidence": 0.8,
         "nearest_label": "Holton", "province": None},
    ]
    first = geography.observe_map(cid, _visual(labels, counters), source="counters.png")
    sightings = geography.sightings(cid)
    check("two same-count counters near one label stay separate sightings",
          first["counters_new"] == 3 and len(sightings) == 3, str((first, len(sightings))))
    check("map counter sightings keep side unknown and do not claim a province",
          all(s["kind"] == "map_counter" and s["side"] == "unknown"
              and s["owner"] == "" and s["located"] is False for s in sightings),
          str(sightings))
    check("map counter uncertainty is explicit",
          all("near label" in s["uncertainty"] for s in sightings), str(sightings))
    repeat = geography.observe_map(cid, _visual(labels, counters), source="counters.png")
    check("repeating the same map view deduplicates sightings",
          repeat["duplicate_view"] is True and repeat["counters_new"] == 0
          and repeat["counters_matched"] == 3 and len(geography.sightings(cid)) == 3,
          str(repeat))
    associated = geography.observe_map(cid, _visual(labels, [
        {"count": 4, "box": [110, 120, 30, 24], "confidence": 0.85,
         "nearest_label": "Topeka", "province": "Topeka"}]), source="associated.png")
    located = [s for s in geography.sightings(cid) if s.get("province_name") == "Topeka"
               and s.get("count") == 4]
    check("an associated counter is located at its province",
          associated["counters_new"] == 1 and len(located) == 1 and located[0]["located"] is True,
          str(located))

    # Military map-counter memory also keeps two same-count counters in one view.
    cid2 = _fresh("lwc_geo_mil_counter_")
    result = military.record_map_counters(cid2, [
        {"count": 3, "box": [100, 100, 30, 24], "confidence": 0.85,
         "province": "Topeka", "nearest_label": "Topeka"},
        {"count": 3, "box": [160, 100, 30, 24], "confidence": 0.85,
         "province": "Topeka", "nearest_label": "Topeka"},
    ], source="same-view.png")
    armies = military.armies(cid2)
    check("military map counters with equal counts in one view are not merged",
          result["added"] == 2 and len(armies) == 2
          and len({a["track_key"] for a in armies}) == 2, str((result, armies)))
    check("unidentified map counters still produce identity requests",
          len([r for r in military.information_requests(cid2)
               if r["kind"] == "map_counter_identity"]) == 2)


def test_coverage_and_planning_respect_agreements():
    cid = _fresh("lwc_geo_plan_")
    geography.record_province(cid, "Topeka", {
        "owner": "Rust Belt", "side": "friendly", "victory_points": 5,
        "production": [100], "infrastructure": ["Barracks"], "fortifications": 2,
        "city": True, "resource": "food"}, confirmed=True)
    geography.record_province(cid, "Holton", {
        "owner": "Enemyland", "side": "hostile", "victory_points": 3}, confirmed=True)
    geography.record_province(cid, "Olathe", {
        "owner": "Rust Belt", "side": "friendly"}, confirmed=True)
    geography.record_province(cid, "Protectedville", {
        "owner": "Friendland", "side": "neutral"}, confirmed=True)
    geography.record_province(cid, "Unknownville", {}, confirmed=True)
    geography.observe_map(cid, _visual([
        _label("Topeka", 100, 100), _label("Holton", 220, 100),
        _label("Olathe", 100, 210), _label("Protectedville", 340, 100),
        _label("Unknownville", 460, 100)]), source="planning-view.png")
    military.record_army_rows(cid, [{
        "army_id": "1", "name": "1st Guard", "owner": "Rust Belt", "side": "friendly",
        "location": "Olathe", "status": "IDLE"}], source="armies.png")
    military.record_army_rows(cid, [{
        "army_id": "2", "name": "Enemy 1st", "owner": "Enemyland", "side": "hostile",
        "location": "Holton", "status": "IDLE"}], source="armies.png")
    command.add_agreement(cid, "non_aggression", "Friendland", terms="No attacks.")
    command.save_profile(cid, {"desired_finish": "Hold Topeka and capture Holton",
                               "territorial_ambitions": "Capture Holton"})

    provinces = {p["name"]: p for p in geography.provinces(cid)}
    check("protected territory is identified from the active agreement",
          provinces["Protectedville"]["protected"] is True
          and provinces["Protectedville"]["territory"] == "protected",
          str(provinces["Protectedville"]))
    check("territory categories cover friendly, hostile, protected and unknown",
          provinces["Topeka"]["territory"] == "friendly"
          and provinces["Holton"]["territory"] == "hostile"
          and provinces["Unknownville"]["territory"] == "unknown",
          str({k: v["territory"] for k, v in provinces.items()}))

    coverage = geography.coverage(cid)
    check("coverage reports known provinces and missing fields",
          0 < coverage["percent"] < 100 and coverage["total_provinces"] == 5
          and any("victory points" in gap["missing"] for gap in coverage["gaps"]),
          str(coverage)[:500])
    check("coverage recommends manual panels and areas",
          any("Province Administration" in rec["action"] or "province panel" in rec["action"]
              for rec in coverage["recommendations"])
          and any("Army Information" in rec["action"] for rec in coverage["recommendations"]),
          str(coverage["recommendations"])[:500])
    coverage_text = geography.coverage_text(cid)
    check("coverage text shows observed areas and recommendations",
          "STRATEGIC MAP COVERAGE" in coverage_text
          and "RECOMMENDED MANUAL CHECKS" in coverage_text
          and "Topeka" in coverage_text, coverage_text[:300])

    plan = geography.planning(cid)
    vulnerable = {item["province"] for item in plan["vulnerable_borders"]}
    check("observed hostile neighbour creates a vulnerable border",
          "Topeka" in vulnerable and "Olathe" in vulnerable
          and all(item["basis"] == "observed" for item in plan["vulnerable_borders"]),
          str(plan["vulnerable_borders"]))
    gaps = {item["province"]: item for item in plan["defensive_gaps"]}
    check("defensive gap is observed where a hostile neighbour exists and no friendly army is recorded",
          "Topeka" in gaps and gaps["Topeka"]["basis"] == "observed"
          and "Olathe" not in gaps, str(gaps))
    check("potential reinforcements are marked hypothetical",
          any(item["to"] == "Topeka" and item["from"] == "Olathe"
              and item["basis"] == "hypothetical" for item in plan["potential_reinforcements"]),
          str(plan["potential_reinforcements"]))
    check("strategic infrastructure and victory points come from recorded fields",
          any(item["province"] == "Topeka" and item["fortifications"] == 2
              for item in plan["strategic_infrastructure"])
          and {item["province"] for item in plan["victory_point_locations"]} ==
          {"Topeka", "Holton"}, str(plan["strategic_infrastructure"]))
    protected_priority = next(item for item in plan["territorial_priorities"]
                              if item["province"] == "Protectedville")
    check("protected territorial priority respects the agreement",
          protected_priority["protected"] is True
          and "Respect the active agreement" in protected_priority["action"],
          str(protected_priority))
    check("observed threats are separated from hypothetical scenarios",
          any(item["province"] == "Holton" for item in plan["observed_threats"])
          and all(item["basis"] == "observed" for item in plan["observed_threats"])
          and any(item["basis"] == "hypothetical" for item in plan["hypothetical_scenarios"]),
          str((plan["observed_threats"], plan["hypothetical_scenarios"]))[:500])
    check("risks to desired finish mention observed hostile or vulnerable provinces",
          any("Topeka" in item["risk"] or "Holton" in item["risk"]
              for item in plan["risks_to_finish"]), str(plan["risks_to_finish"]))
    check("planning recommendations are advisory and agreement-guarded",
          bool(plan["recommendations"])
          and all("title" in rec and "action" in rec for rec in plan["recommendations"])
          and not any("attack Friendland" in (rec.get("action") or "").lower()
                      for rec in plan["recommendations"]),
          str(plan["recommendations"])[:500])
    planning_text = geography.planning_text(cid)
    check("planning text separates observed threats and hypothetical scenarios",
          "OBSERVED THREATS" in planning_text and "HYPOTHETICAL SCENARIOS" in planning_text
          and "VULNERABLE BORDERS (observed)" in planning_text
          and "POTENTIAL REINFORCEMENTS (hypothetical)" in planning_text,
          planning_text[:400])

    # A fresh campaign has no invented geography.
    empty = _fresh("lwc_geo_empty_")
    empty_coverage = geography.coverage(empty)
    empty_plan = geography.planning(empty)
    check("empty campaign coverage is zero and recommends observing the map",
          empty_coverage["percent"] == 0 and empty_coverage["total_provinces"] == 0
          and any("strategic map" in rec["action"].lower()
                  for rec in empty_coverage["recommendations"]),
          str(empty_coverage))
    check("empty campaign planning invents no borders or threats",
          empty_plan["vulnerable_borders"] == [] and empty_plan["observed_threats"] == []
          and empty_plan["victory_point_locations"] == [], str(empty_plan)[:300])


def test_strategic_map_ui():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_geo_ui_")
    db.init_db()
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.withdraw()
    _pump(app, 0.4)
    try:
        cid = app.campaign_id
        geography.record_province(cid, "Topeka", {
            "owner": "Rust Belt", "side": "friendly", "victory_points": 5,
            "production": [100], "infrastructure": ["Barracks"], "fortifications": 2,
            "city": True}, confirmed=True)
        geography.record_province(cid, "Holton", {
            "owner": "Enemyland", "side": "hostile", "victory_points": 3}, confirmed=True)
        geography.observe_map(cid, _visual([
            _label("Topeka", 100, 100), _label("Holton", 220, 100),
            _label("Olathe", 100, 210)], [
                {"count": 2, "box": [110, 130, 30, 24], "confidence": 0.8,
                 "nearest_label": "Topeka", "province": "Topeka"}]),
            source="ui-view.png")
        military.record_army_rows(cid, [{
            "army_id": "1", "name": "1st Guard", "owner": "Rust Belt", "side": "friendly",
            "location": "Olathe", "status": "IDLE"}], source="armies.png")
        tabs = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        check("Strategic Map has its own notebook tab",
              len(tabs) >= 13 and "Strategic Map" in tabs[12], str(tabs))
        app.open_strategic_map(0)
        _pump(app, 0.3)
        sm = app.strategic_map
        check("open_strategic_map selects the Strategic Map tab",
              app.notebook.index("current") == 12, str(app.notebook.index("current")))
        subtabs = [sm.tabs.tab(i, "text") for i in range(sm.tabs.index("end"))]
        check("Strategic Map has coverage, planning, sightings and confirmation sections",
              any("Coverage" in text for text in subtabs)
              and any("Planning" in text for text in subtabs)
              and any("Sightings" in text for text in subtabs)
              and any("Confirm" in text for text in subtabs), str(subtabs))
        check("Strategic Map summary shows accumulated counts",
              "Provinces: 3" in sm.summary_label.cget("text")
              and "Coverage:" in sm.summary_label.cget("text"),
              sm.summary_label.cget("text"))
        check("Strategic Map canvas draws remembered provinces",
              len(sm.canvas.find_all()) >= 3 and len(sm._node_tags) == 3,
              str((len(sm.canvas.find_all()), len(sm._node_tags))))
        sm.select_province(geography.resolve_name(cid, "Topeka")["geo_key"], fill_form=True)
        _pump(app, 0.1)
        detail = sm.detail_text.get("1.0", "end")
        check("province detail shows confirmed fields and uncertainty",
              "Topeka" in detail and "confirmed" in detail and "friendly" in detail
              and "Victory points: 5" in detail and "Relative position" in detail,
              detail[:400])
        coverage_text = sm.coverage_text.get("1.0", "end")
        planning_text = sm.planning_text.get("1.0", "end")
        check("Strategic Map UI shows coverage guidance and planning",
              "STRATEGIC MAP COVERAGE" in coverage_text
              and "STRATEGIC PLANNING FROM GEOGRAPHIC INTELLIGENCE" in planning_text,
              (coverage_text[:120], planning_text[:120]))
        check("sightings and ownership history tables are populated",
              len(sm.sightings_tree.get_children()) >= 2,
              str(sm.sightings_tree.get_children()))
        # Manual confirmation through the form.
        sm.edit_name_var.set("Topeka")
        sm.edit_owner_var.set("Rust Belt")
        sm.edit_side_var.set("friendly")
        sm.edit_vp_var.set("7")
        sm.edit_production_var.set("120, 60")
        sm.edit_infrastructure_var.set("Barracks, Fortress")
        sm.edit_fortifications_var.set("3")
        sm.edit_city_var.set(True)
        sm.save_province()
        _pump(app, 0.2)
        saved = next(p for p in geography.provinces(cid) if p["name"] == "Topeka")
        check("manual form saves player-confirmed geographic fields",
              saved["confirmed"] is True and saved["victory_points"] == 7
              and saved["production"] == [120.0, 60.0]
              and saved["infrastructure"] == ["Barracks", "Fortress"]
              and saved["fortifications"] == 3, str(saved))
        check("manual save reports confirmation in the UI",
              "player-confirmed" in sm.edit_status.cget("text"),
              sm.edit_status.cget("text"))
        # Command Center and Military Intelligence integration.
        cc = app.command_center
        cc_tabs = [cc.tabs.tab(i, "text") for i in range(cc.tabs.index("end"))]
        check("Command Center has a Geography & Planning section",
              len(cc_tabs) >= 5 and "Geography" in cc_tabs[4], str(cc_tabs))
        cc.refresh()
        _pump(app, 0.1)
        check("Command Center geography section shows guarded planning",
              "STRATEGIC PLANNING" in cc.geography_text.get("1.0", "end"),
              cc.geography_text.get("1.0", "end")[:120])
        mc = app.military_center
        mc_tabs = [mc.tabs.tab(i, "text") for i in range(mc.tabs.index("end"))]
        check("Military Intelligence has a Geography & Planning section",
              len(mc_tabs) >= 7 and "Geography" in mc_tabs[6], str(mc_tabs))
        mc.refresh()
        _pump(app, 0.1)
        check("Military Intelligence geography section shows planning",
              "STRATEGIC PLANNING" in mc.geography_text.get("1.0", "end"),
              mc.geography_text.get("1.0", "end")[:120])
        # Sidebar shortcut and workspace mode.
        texts = []
        def walk(widget):
            for child in widget.winfo_children():
                try:
                    if child.winfo_class() == "TButton":
                        texts.append((child.cget("text"), child))
                except Exception:          # noqa: BLE001
                    pass
                walk(child)
        walk(app.workspace_sidebar)
        map_button = next((button for text, button in texts if text == "Strategic map"), None)
        check("compact sidebar exposes a Strategic map shortcut", map_button is not None,
              str([text for text, _b in texts]))
        if map_button is not None:
            map_button.invoke()
            _pump(app, 0.2)
            check("sidebar Strategic map button opens the tab",
                  app.notebook.index("current") == 12, str(app.notebook.index("current")))
        app._set_workspace_mode(True)
        _pump(app, 0.1)
        check("workspace mode keeps the Strategic Map tab visible",
              str(app.notebook.tab(12, "state")) == "normal"
              and "Map" in app.notebook.tab(12, "text"),
              str(app.notebook.tab(12, "text")))
        app._set_workspace_mode(False)
    finally:
        try:
            app._on_close()
        except Exception:                  # noqa: BLE001
            pass


def main() -> int:
    test_schema_and_map_memory()
    test_province_fields_and_ownership_changes()
    test_sightings_do_not_merge_by_count()
    test_coverage_and_planning_respect_agreements()
    test_strategic_map_ui()
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    for message in CHECKS["messages"]:
        print("FAIL:", message)
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
