"""Checks for advanced military intelligence: identities, army memory, threats,
information requests, campaign briefing and the Military Intelligence tab."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import advisor, collect, command, db, intel, military  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}
ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "real_20261216"

GROUND_TRUTH = {
    "41": {"name": "41st Armored Car Division", "location": "Jefferson City",
           "status": "IDLE", "fraction": "6/10", "health": (90.7, 110.0), "speed": 16.8,
           "condition": None, "destination": "", "arrival": ""},
    "33": {"name": "33rd Anti Air Division", "location": "Sioux City",
           "status": "IDLE", "fraction": "4/10", "health": (57.0, 57.0), "speed": 11.3,
           "condition": None, "destination": "", "arrival": ""},
    "4": {"name": "4th Militia Division", "location": "Jonesboro",
          "status": "IDLE", "fraction": "4/10", "health": (60.0, 60.0), "speed": 11.3,
          "condition": None, "destination": "", "arrival": ""},
    "28": {"name": "28th Militia Division", "location": "Kansas City",
           "status": "IDLE", "fraction": "4/10", "health": (53.4, 60.0), "speed": 10.3,
           "condition": None, "destination": "", "arrival": ""},
    "6": {"name": "6th Anti Air Division", "location": "Vienna (IL)",
          "status": "IDLE", "fraction": "3/10", "health": (39.2, 42.0), "speed": 13.2,
          "condition": 30, "destination": "", "arrival": ""},
    "43": {"name": "43rd Rocket Artillery Division", "location": "Kansas City",
           "status": "MOVING", "fraction": "3/10", "health": (44.4, 45.0), "speed": 9.5,
           "condition": None, "destination": "Kansas City", "arrival": "14:23"},
    "35": {"name": "35th Medium Tank Division", "location": "Lebanon",
           "status": "MOVING", "fraction": "3/10", "health": (67.2, 70.0), "speed": 10.5,
           "condition": None, "destination": "Lebanon", "arrival": "01:25:00"},
    "13": {"name": "13th Attack Bomber Squadron", "location": "Chicago",
           "status": "REFUELING", "fraction": "2/10", "health": (16.7, 20.0), "speed": 1.0,
           "condition": 15, "destination": "", "arrival": "01:10:57"},
    "19": {"name": "19th Attack Bomber Squadron", "location": "Lake Huron",
           "status": "IDLE", "fraction": "2/10", "health": (38.0, 46.0), "speed": 8.6,
           "condition": None, "destination": "", "arrival": ""},
    "37": {"name": "37th Militia Regiment", "location": "Olathe",
           "status": "MOVING", "fraction": "2/10", "health": (17.1, 30.0), "speed": 3.7,
           "condition": None, "destination": "Topeka", "arrival": "01:30:18"},
    "42": {"name": "42nd Infantry Regiment", "location": "Topeka",
           "status": "UNDER ATTACK", "fraction": "2/10", "health": (26.3, 30.0), "speed": 10.9,
           "condition": 59, "destination": "", "arrival": ""},
}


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


def _pump(app, seconds: float = 0.25):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


# ------------------------------------------------------- diplomatic identities


def test_identity_resolution_aliases_and_confirmation():
    cid = _fresh("lwc_mil_id_")
    other = db.create_campaign("Other", "call_of_war", nation="Other")
    own = military.add_identity(cid, "Rust Belt", kind="coalition", role="own",
                                aliases=["RB"], members=["Rust Belt Nation"], confirmed=True)
    proposed = military.propose_identity(cid, "Western coalition", kind="coalition",
                                         role="partner", aliases=["MAGA"],
                                         members=["West Texas"])
    check("own coalition identity is saved and confirmed",
          own["confirmed"] and own["role"] == "own"
          and any(alias["alias"] == "RB" and alias["confirmed"] for alias in own["aliases"]),
          str(own))
    check("proposed coalition gets a coalition kind and is not confirmed",
          proposed["kind"] == "coalition" and not proposed["confirmed"]
          and any(member["nation_name"] == "West Texas" and not member["confirmed"]
                  for member in proposed["members"]), str(proposed))
    pending = military.resolve_name(cid, "MAGA")
    check("uncertain alias is not linked before player confirmation",
          pending["status"] == "needs_confirmation" and pending["identity_id"] is None
          and any(name.startswith("MAGA ->") for name in military.pending_alias_names(cid)),
          str((pending, military.pending_alias_names(cid))))
    check("unconfirmed alias does not expand into command aliases",
          "maga" not in military.identity_aliases(cid, "MAGA"))
    check("identity lines label unconfirmed links as needing confirmation",
          any("Western coalition" in line and "needs player confirmation" in line
              for line in military.identity_lines(cid)), str(military.identity_lines(cid)))

    confirmed = military.confirm_identity(proposed["id"])
    resolved = military.resolve_name(cid, "MAGA")
    check("player-confirmed identity activates alias and member links",
          confirmed["confirmed"]
          and resolved["status"] == "confirmed"
          and resolved["canonical_name"] == "Western coalition"
          and resolved["via"] == "alias" and "West Texas" in resolved["members"], str(resolved))
    check("confirmed identity resolves its own canonical name and member nation",
          military.resolve_name(cid, "Western coalition")["status"] == "confirmed"
          and military.resolve_name(cid, "West Texas")["via"] == "member",
          str(military.resolve_name(cid, "West Texas")))
    check("confirmed aliases expand for command and military matching",
          {"maga", "west texas", "western coalition"} <= military.identity_aliases(
              cid, "MAGA and West Texas"))
    check("identity resolution is campaign-specific",
          military.resolve_name(other, "MAGA")["status"] == "unknown",
          str(military.resolve_name(other, "MAGA")))
    check("unconfirmed member of a confirmed identity still needs confirmation",
          military.add_member(cid, own["id"], "Iowa", confirmed=False)["confirmed"] == 0
          and "iowa" not in military.identity_aliases(cid, "Iowa")
          and military.resolve_name(cid, "Iowa")["status"] == "needs_confirmation")
    unnamed = military.add_alias(cid, own["id"], "Rustbelters", confirmed=False)
    check("unconfirmed alias on a confirmed identity is a separate pending link",
          military.resolve_name(cid, "Rustbelters")["status"] == "needs_confirmation")
    military.confirm_alias(unnamed["id"])
    check("confirming a single alias activates it",
          military.resolve_name(cid, "Rustbelters")["status"] == "confirmed"
          and "rustbelters" in military.identity_aliases(cid, "Rustbelters"))

    # Command Center agreements use aliases and coalition members.
    intel.add(cid, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                     "value": "peace", "confidence": 0.9}])
    command.add_agreement(cid, "finishing_position", "MAGA",
                          terms="They finish first, we finish second.",
                          agreed_position="Western coalition first, Rust Belt second",
                          conditions_invalidate="Confirmed hostile attack or war")
    agreement = command.agreements(cid)[0]
    check("agreement with alias reads official status through member identity",
          agreement["counterparty"] == "MAGA"
          and agreement["current_official_status"] == "peace", str(agreement))
    rec = {"priority": "High", "category": "Military", "title": "Attack West Texas now",
           "evidence": "weak stack", "action": "Attack West Texas", "benefit": "",
           "risk": "", "confidence": "Moderate", "stats": {}}
    guarded = command.guard_recommendations(cid, [rec])[0]
    check("Command Center guard expands coalitions to member nations",
          bool(guarded.get("command_note"))
          and ("MAGA" in (guarded.get("title") or "")
               or "MAGA" in (guarded.get("command_note") or "")), str(guarded))
    check("unrelated campaign is not guarded by another campaign's agreement",
          not command.guard_recommendations(other, [dict(rec)])[0].get("command_note"))


# ---------------------------------------------------------- army recognition


def test_real_army_panel_recognition_accuracy():
    cid = _fresh("lwc_mil_panel_")
    items = {}
    for number in (5, 6, 7):
        path = FIXTURES / f"frame-000{number}.jpg"
        check(f"real ARMIES frame {number} fixture exists", path.exists(), str(path))
        if path.exists():
            items[number] = collect.read_screen(str(path))
    check("ARMIES panels expose parsed army rows",
          all(items[n].get("army_rows") for n in items), str({n: len(items[n].get("army_rows") or [])
                                                               for n in items}))
    check("ARMIES list parsing does not fabricate province intelligence records",
          all(not (items[n].get("table") or {}).get("rows") for n in items))

    full = items[6]["army_rows"]
    by_id = {row["army_id"]: row for row in full}
    check("frame 6 parses all 11 visible armies", len(full) == 11, str(len(full)))
    check("frame 6 reads every visible army ID", set(by_id) == set(GROUND_TRUTH),
          str(sorted(by_id)))
    names = locations = statuses = fractions = 0
    health_ok = health_total = speed_ok = speed_total = condition_ok = condition_total = 0
    destination_ok = destination_total = arrival_ok = arrival_total = 0
    for army_id, truth in GROUND_TRUTH.items():
        row = by_id.get(army_id) or {}
        names += row.get("name") == truth["name"]
        locations += row.get("location") == truth["location"]
        statuses += (row.get("status") or "").upper() == truth["status"]
        fractions += row.get("unit_fraction_text") == truth["fraction"]
        if truth["health"] is not None:
            health_total += 1
            health_ok += (row.get("health_current") == truth["health"][0]
                          and row.get("health_max") == truth["health"][1])
        if truth["speed"] is not None:
            speed_total += 1
            speed_ok += row.get("speed") == truth["speed"]
        if truth["condition"] is not None:
            condition_total += 1
            condition_ok += row.get("condition_percent") == truth["condition"]
        destination_total += 1
        destination_ok += (row.get("destination") or "") == truth["destination"]
        arrival_total += 1
        arrival_ok += (row.get("arrival_text") or "").startswith(truth["arrival"])
    check("army names match the visible list", names == 11, f"{names}/11")
    check("army locations match the visible list", locations == 11, f"{locations}/11")
    check("army statuses match the visible list", statuses == 11, f"{statuses}/11")
    check("unit fractions match the visible list", fractions == 11, f"{fractions}/11")
    check("visible combat health values are read without guessing",
          health_ok >= 10 and by_id.get("37", {}).get("health_current") is None
          and "health" in (by_id.get("37", {}).get("uncertain_fields") or [])
          and by_id.get("43", {}).get("health_current") == 44.4
          and by_id.get("43", {}).get("health_max") == 45.0,
          f"{health_ok}/{health_total} "
          + str([(k, by_id.get(k, {}).get("health_current"),
                  by_id.get(k, {}).get("health_max")) for k in GROUND_TRUTH
                 if GROUND_TRUTH[k]["health"]]))
    check("decimal speed OCR errors are corrected and ambiguous speeds stay blank flagged",
          speed_ok >= 8
          and by_id.get("28", {}).get("speed") == 10.3
          and by_id.get("35", {}).get("speed") == 10.5
          and by_id.get("4", {}).get("speed") == 11.3
          and by_id.get("43", {}).get("speed") == 9.5
          and by_id.get("37", {}).get("speed") == 3.7
          and by_id.get("42", {}).get("speed") == 10.9
          and all(by_id.get(key, {}).get("speed") is None
                  and "speed" in (by_id.get(key, {}).get("uncertain_fields") or [])
                  for key in ("33", "13", "19")),
          f"{speed_ok}/{speed_total} "
          + str([(k, by_id.get(k, {}).get("speed"), by_id.get(k, {}).get("uncertain_fields"))
                 for k in GROUND_TRUTH if GROUND_TRUTH[k]["speed"] is not None]))

    check("moving destinations and arrival estimates are read",
          destination_ok == destination_total and arrival_ok == arrival_total,
          f"dest {destination_ok}/{destination_total}, arrival {arrival_ok}/{arrival_total}")
    check("the ARMIES list does not invent composition, levels or owners",
          all(not row.get("unit_types") for row in full)
          and all(not row.get("owner") for row in full)
          and all(row.get("unit_levels") in (None, []) for row in full),
          str([(row.get("army_id"), row.get("unit_types"), row.get("owner")) for row in full[:3]]))
    check("frame 5 reads the fully visible rows without duplicating them",
          {row["army_id"] for row in items[5]["army_rows"]} == {"41", "33", "4", "28", "6"},
          str([row.get("army_id") for row in items[5]["army_rows"]]))
    res5 = military.record_army_rows(cid, items[5]["army_rows"], source="frame-0005.jpg")
    res6 = military.record_army_rows(cid, items[6]["army_rows"], source="frame-0006.jpg")
    res7 = military.record_army_rows(cid, items[7]["army_rows"], source="frame-0007.jpg")
    check("overlapping army frames add each army once and update changed values",
          res5["added"] == 5 and res6["added"] == 6
          and res6["updated"] + res6["unchanged"] == 5 and res7["added"] == 0
          and res7["updated"] + res7["unchanged"] == 11, str((res5["seen"], res5["added"],
                                                              res6["added"], res6["updated"],
                                                              res6["unchanged"], res7["updated"],
                                                              res7["unchanged"])))
    armies = military.armies(cid)
    check("persistent memory holds 11 distinct armies after three frames",
          len(armies) == 11, str(len(armies)))
    check("list-screen records keep friendly classification with a clear basis",
          all(row["side"] == "friendly" and row["source_kind"] == "army_panel"
              and "ARMIES" in row["side_basis"] for row in armies),
          str([(row["display_name"], row["side_basis"]) for row in armies[:2]]))
    check("list-screen records are provisional and report missing composition",
          all(row["confirmed"] == 0 and row["missing_composition"] for row in armies)
          and all(0 < float(row["confidence"]) < 1.0 for row in armies),
          str([(row["display_name"], row["confidence"]) for row in armies[:2]]))


# ------------------------------------------------------------ military memory


def test_persistent_memory_changes_dedupe_and_freshness():
    cid = _fresh("lwc_mil_mem_")
    other = db.create_campaign("Other", "call_of_war", nation="Other")
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    stamp = lambda minutes: (t0 + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    base = {
        "army_id": "77", "name": "1st Armored Division", "owner": "Third Reich",
        "relation": "enemy", "location": "Topeka", "status": "IDLE",
        "units": [{"type": "Medium Tank", "count": 4, "level": 2, "hp_percent": 85}],
    }
    first = military.record_army_observation(cid, base, observed_at=stamp(0),
                                             source="army-panel-1.jpg")
    check("first observation adds one army with composition and owner",
          first["added"] == 1
          and first["records"][0]["unit_types"][0]["type"] == "Medium Tank"
          and first["records"][0]["unit_types"][0]["level"] == 2
          and first["records"][0]["owner"] == "Third Reich"
          and first["records"][0]["side"] == "hostile", str(first["records"][0]))
    record_id = first["records"][0]["id"]
    history1 = military.army_history(cid, record_id=record_id)
    check("first observation writes one history entry",
          len(history1) == 1 and history1[0]["action"] == "observed", str(history1))

    same = military.record_army_observation(cid, base, observed_at=stamp(5), source="army-panel-2.jpg")
    check("same army seen again is unchanged, not duplicated",
          same["added"] == 0 and same["unchanged"] == 1 and same["updated"] == 0
          and len(military.armies(cid)) == 1
          and len(military.army_history(cid, record_id=record_id)) == 1, str(same))

    moved = dict(base, location="Olathe", destination="Topeka", status="MOVING",
                 arrival_text="01:20:00")
    moved_res = military.record_army_observation(cid, moved, observed_at=stamp(10),
                                                 source="army-panel-3.jpg")
    record = military.get_army(record_id)
    actions = [row["action"] for row in military.army_history(cid, record_id=record_id)]
    check("movement updates last known location, destination and arrival",
          moved_res["updated"] == 1 and record["location"] == "Olathe"
          and record["destination"] == "Topeka" and record["arrival_text"] == "01:20:00"
          and "moved" in actions and record["revision"] == 2, str(record))
    check("last known location history keeps earlier observations",
          any("Topeka" in str((row.get("snapshot") or {}).get("location") or "")
              or "Olathe" in str((row.get("snapshot") or {}).get("location") or "")
              for row in military.army_history(cid, record_id=record_id)),
          str([row.get("snapshot", {}).get("location")
               for row in military.army_history(cid, record_id=record_id)]))

    comp = dict(moved, units=[{"type": "Medium Tank", "count": 2, "level": 2, "hp_percent": 60},
                              {"type": "Anti-Tank", "count": 1, "level": 1, "hp_percent": 90}],
                health_current=42.0, health_max=60.0, health_percent=70.0, condition_percent=55)
    comp_res = military.record_army_observation(cid, comp, observed_at=stamp(15),
                                                source="army-panel-4.jpg")
    record = military.get_army(record_id)
    actions = [row["action"] for row in military.army_history(cid, record_id=record_id)]
    check("composition, health and condition changes are stored with history",
          comp_res["updated"] == 1 and len(record["unit_types"]) == 2
          and record["health_current"] == 42.0 and record["condition_percent"] == 55
          and "composition_changed" in actions
          and any(row["action"] == "condition_changed" or "health_current" in (row.get("changes") or {})
                  for row in military.army_history(cid, record_id=record_id)),
          str(record))

    old = military.record_army_observation(cid, dict(base, location="Stale Town"),
                                           observed_at=stamp(-30), source="old.jpg")
    record = military.get_army(record_id)
    check("older observation does not overwrite fresher intelligence",
          old["updated"] == 0 and record["location"] == "Olathe"
          and record["last_seen_at"] == stamp(15), str(record))

    future = t0 + timedelta(hours=30)
    force = military.armies(cid, stale_after_hours=12, now=future)[0]
    check("army becomes outdated when the last sighting is old",
          force["freshness"] == "outdated" and force["age_hours"] > 12, str(force))
    check("army does not exist in another campaign",
          military.armies(other) == [], str(military.armies(other)))

    # Player confirmation and OCR protection.
    military.confirm_army(record_id)
    check("player confirmation marks the army confirmed",
          military.get_army(record_id)["confirmed"] == 1
          and military.get_army(record_id)["evidence_class"] == "manual")
    conflict = military.record_army_observation(
        cid, dict(comp, name="1st Armored Divisio", location="Nowhere"),
        observed_at=stamp(20), source="bad-ocr.jpg")
    record = military.get_army(record_id)
    check("confirmed army is protected from automatic OCR overwrites",
          conflict["conflicts"] == 1 and record["name"] == "1st Armored Division"
          and record["location"] == "Olathe"
          and any(row["action"] == "conflict_observed"
                  for row in military.army_history(cid, record_id=record_id)), str(record))
    military.update_army(record_id, side="allied", notes="Player confirmed alliance")
    record = military.get_army(record_id)
    check("manual edit changes side and keeps history",
          record["side"] == "allied" and record["notes"] == "Player confirmed alliance"
          and record["confirmed"] == 1
          and any(row["action"] == "manual_edit"
                  for row in military.army_history(cid, record_id=record_id)), str(record))

    # A known army missing from the visible list is not destroyed.
    rows = [{"army_id": "41", "name": "41st Armored Car Division", "location": "Jefferson City",
             "status": "IDLE", "unit_fraction_text": "6/10"}]
    military.record_army_rows(cid, rows, observed_at=stamp(25), source="list.jpg")
    after = military.armies(cid)
    check("missing from view is retained as last known, never marked destroyed",
          len(after) == 2 and military.get_army(record_id) is not None
          and record["location"] == "Olathe"
          and "destroy" not in " ".join(row["action"] for row in military.army_history(cid)),
          str([(row["display_name"], row["location"]) for row in after]))
    check("no duplicate track keys exist within the campaign",
          len({row["track_key"] for row in after}) == len(after))


def test_map_counter_dedupe_and_unknowns():
    cid = _fresh("lwc_mil_map_")
    counter = {"count": 2, "box": [100, 120, 30, 24], "confidence": 0.8,
               "nearest_label": "Topeka", "province": None}
    first = military.record_map_counters(cid, [counter], source="far.png")
    second = military.record_map_counters(
        cid, [dict(counter, box=[140, 120, 30, 24])], source="far-pan.png")
    check("same map counter after a pan is not counted twice",
          first["added"] == 1 and second["added"] == 0 and len(military.armies(cid)) == 1,
          str((first["added"], second["added"], len(military.armies(cid)))))
    row = military.armies(cid)[0]
    check("map counter records only visible count and never invents owner, side or type",
          row["counter_count"] == 2 and row["owner"] == "" and row["side"] == "unknown"
          and row["unit_types"] == [] and row["source_kind"] == "map_counter"
          and "near label Topeka" in row["notes"], str(row))
    check("unassociated counter does not claim a province",
          row["location"] == "" and "not associated" in row["notes"], str(row))
    assoc = military.record_map_counters(cid, [
        {"count": 3, "box": [300, 200, 30, 24], "confidence": 0.85,
         "province": "Topeka", "nearest_label": "Topeka"}], source="far.png")
    assoc_again = military.record_map_counters(cid, [
        {"count": 3, "box": [315, 205, 30, 24], "confidence": 0.85,
         "province": "Topeka", "nearest_label": "Topeka"}], source="far-pan.png")
    check("province-associated counter dedupes across pan/zoom",
          assoc["added"] == 1 and assoc_again["added"] == 0
          and len(military.armies(cid)) == 2, str((assoc["added"], assoc_again["added"])))
    unlocated = military.record_map_counters(cid, [
        {"count": 4, "box": [10, 10, 30, 24], "confidence": 0.8}], source="crop.png")
    unlocated2 = military.record_map_counters(cid, [
        {"count": 4, "box": [20, 15, 30, 24], "confidence": 0.8}], source="crop2.png")
    check("unlocated counters use a coarse stable region key",
          unlocated["added"] == 1 and unlocated2["added"] == 0
          and len(military.armies(cid)) == 3, str((unlocated["added"], unlocated2["added"])))
    requests = military.information_requests(cid)
    map_requests = [item for item in requests if item["kind"] == "map_counter_identity"]
    check("map counters produce an information request naming the army panel",
          len(map_requests) == 3
          and all(item["panel_to_open"] == military.PANEL_ARMY
                  and "information panel" in item["reason"] for item in map_requests),
          str(map_requests[:2]))


# --------------------------------------------- threats, requests and briefing


def test_threats_respect_agreements_and_separate_capability_from_intent():
    cid = _fresh("lwc_mil_threat_")
    military.add_identity(cid, "Western coalition", kind="coalition", role="partner",
                          aliases=["MAGA"], members=["West Texas"], confirmed=True)
    intel.add(cid, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                     "value": "peace", "confidence": 0.9}])
    command.add_agreement(cid, "finishing_position", "MAGA",
                          terms="They finish first, we finish second.",
                          agreed_position="Western coalition first, Rust Belt second",
                          conditions_invalidate="Confirmed hostile attack or war")
    command.save_profile(cid, {"desired_finish": "Second place",
                               "short_term_objectives": "Hold the river line",
                               "military_priorities": "Avoid unnecessary aggression"})
    command.save_instructions(cid, "Do not attack MAGA unless a confirmed hostile attack "
                                   "or war occurs.")

    protected = military.record_army_observation(cid, {
        "army_id": "61", "name": "1st Tank Corps", "owner": "West Texas", "relation": "enemy",
        "location": "Topeka", "status": "IDLE",
        "units": [{"type": "Medium Tank", "count": 6, "level": 3, "hp_percent": 95},
                  {"type": "Anti-Tank", "count": 3, "level": 2, "hp_percent": 90}],
        "health_current": 420, "health_max": 450, "health_percent": 93,
    }, source="west-texas.jpg")
    strong_intent = military.record_army_observation(cid, {
        "army_id": "88", "name": "2nd Panzer Army", "owner": "Third Reich", "relation": "enemy",
        "location": "Olathe", "status": "MOVING", "destination": "Topeka",
        "units": [{"type": "Heavy Tank", "count": 9, "level": 4, "hp_percent": 100},
                  {"type": "Attack Bomber", "count": 4, "level": 3, "hp_percent": 95}],
        "health_current": 650, "health_max": 680, "health_percent": 95,
    }, source="enemy.jpg")
    weak = military.record_army_observation(cid, {
        "army_id": "89", "name": "Raider Detachment", "owner": "Third Reich",
        "relation": "enemy", "location": "Topeka", "status": "IDLE",
        "units": [{"type": "Infantry", "count": 1, "level": 1, "hp_percent": 20}],
        "health_current": 6, "health_max": 30, "health_percent": 20,
    }, source="weak.jpg")
    unknown = military.record_army_observation(cid, {
        "army_id": "90", "name": "Unidentified Column", "owner": "",
        "location": "Topeka", "status": "IDLE",
    }, source="vision.jpg")
    data = military.assess_threats(cid)
    by_id = {row["army_id"]: row for row in data["threats"]}
    protected_row = by_id["61"]
    check("strong army covered by the MAGA/West Texas agreement is not called hostile",
          protected_row["protected"] and protected_row["side"] == "allied"
          and protected_row["threat_level"] == "Monitor"
          and "Constrained by active player agreement" in protected_row["intent"]
          and protected_row["capability"] in ("Medium", "High")
          and (protected_row.get("capability_score") or 0) > 0, str(protected_row))
    strong = by_id["88"]
    check("strong confirmed enemy is high capability with confirmed hostile intent",
          strong["side"] == "hostile" and strong["capability"] == "High"
          and strong["threat_level"] == "High"
          and "Confirmed hostile" in strong["intent"], str(strong))
    weak_row = by_id["89"]
    check("weak confirmed enemy keeps hostile intent but lower capability and threat",
          weak_row["intent"] == "Confirmed hostile (official relation)"
          and weak_row["capability"] == "Low" and weak_row["threat_level"] == "Low",
          str(weak_row))
    unknown_row = by_id["90"]
    check("unknown owner has unknown intent and capability, not automatic hostility",
          unknown_row["side"] == "unknown" and unknown_row["capability"] == "Unknown"
          and "Intent unknown" in unknown_row["intent"]
          and unknown_row["threat_level"] in ("Watch", "Unknown"), str(unknown_row))

    # Verified war through the alias frees the agreement and raises intent.
    intel.add(cid, [{"kind": "diplomacy", "subject": "MAGA", "attribute": "relation",
                     "value": "war", "confidence": 0.95, "confirmed": True,
                     "notes": "Official war declaration"}])
    command.evaluate_alerts(cid)
    after = military.assess_threats(cid)
    after_by_id = {row["army_id"]: row for row in after["threats"]}
    check("verified violation through alias allows hostile assessment",
          after_by_id["61"]["verified_violation"]
          and not after_by_id["61"]["protected"]
          and after_by_id["61"]["side"] == "hostile"
          and after_by_id["61"]["threat_level"] in ("Medium", "High")
          and "verified" in (after_by_id["61"]["intent"] + " "
                              + after_by_id["61"]["intent_basis"]).lower(),
          str(after_by_id["61"]))
    check("threat counts are reported", after["counts"].get("High", 0) >= 1
          and sum(after["counts"].values()) >= 4, str(after["counts"]))
    recs = advisor.advise(cid)
    military_recs = [rec for rec in recs if rec.get("category") == "Military"]
    check("advisor includes military recommendations for confirmed hostile forces",
          any("2nd Panzer Army" in (rec.get("title") or "") for rec in military_recs),
          str([rec.get("title") for rec in military_recs]))
    check("advisor does not recommend attacking the agreement partner",
          not any("West Texas" in (rec.get("action") or "")
                  and "attack" in (rec.get("action") or "").lower() for rec in recs),
          str([(rec.get("title"), rec.get("action")) for rec in recs]))


def test_information_requests_and_briefing_sections():
    cid = _fresh("lwc_mil_brief_")
    military.add_identity(cid, "Western coalition", kind="coalition", role="partner",
                          aliases=["MAGA"], members=["West Texas"], confirmed=True)
    command.save_profile(cid, {"desired_finish": "Second place",
                               "short_term_objectives": "Hold Topeka",
                               "military_priorities": "Build anti-tank cover"})
    command.save_instructions(cid, "Honor the MAGA finishing-position agreement.")
    command.add_agreement(cid, "finishing_position", "MAGA",
                          terms="They finish first, we finish second.",
                          agreed_position="Western coalition first, Rust Belt second")
    military.record_army_rows(cid, [
        {"army_id": "42", "name": "42nd Infantry Regiment", "location": "Topeka",
         "status": "UNDER ATTACK", "unit_fraction_text": "2/10",
         "health_current": 26.3, "health_max": 30.0, "condition_percent": 59}],
        source="frame-0007.jpg")
    military.record_army_observation(cid, {
        "army_id": "88", "name": "2nd Panzer Army", "owner": "Third Reich",
        "relation": "enemy", "location": "Olathe", "status": "MOVING",
        "destination": "Topeka",
        "units": [{"type": "Heavy Tank", "count": 9, "level": 4, "hp_percent": 100}],
        "health_current": 600, "health_max": 650, "health_percent": 92,
    }, source="enemy.jpg")
    military.propose_identity(cid, "Eastern bloc", aliases=["EastCo"], members=["Ohio"])
    requests = military.information_requests(cid)
    comp_req = next((r for r in requests if r["kind"] == "army_composition"
                     and "42nd" in r["target"]), None)
    check("army composition request names the exact panel to open",
          comp_req is not None and comp_req["panel_to_open"] == military.PANEL_ARMY
          and "Open #42 42nd Infantry Regiment's army information panel so I can evaluate "
              "its composition" in comp_req["reason"], str(comp_req))
    identity_req = next((r for r in requests if r["kind"] == "identity_confirmation"
                         and r["target"] == "Eastern bloc"), None)
    check("uncertain identity asks for player confirmation before use",
          identity_req is not None and "Confirm or reject" in identity_req["reason"]
          and identity_req["panel_to_open"] == military.PANEL_DIPLOMACY, str(identity_req))
    alias_req = next((r for r in requests if r["kind"] == "identity_confirmation"
                      and "EastCo" in r["target"]), None)
    check("uncertain alias produces a confirmation request",
          alias_req is not None and "Confirm the alias" in alias_req["reason"], str(alias_req))

    data = military.briefing(cid)
    text = data["text"]
    for heading in ("CURRENT STRATEGIC OBJECTIVES", "ACTIVE DIPLOMATIC AGREEMENTS",
                    "KNOWN FRIENDLY FORCES", "KNOWN ENEMY / HOSTILE FORCES",
                    "POTENTIAL THREATS", "IMPORTANT INTELLIGENCE CHANGES",
                    "MISSING INFORMATION", "RECOMMENDED PRIORITIES"):
        check(f"briefing has section {heading}", heading in text, text[:300])
    check("briefing includes objectives, agreement and instructions",
          "Second place" in text and "Hold Topeka" in text
          and "MAGA" in text and "finishing" in text.lower()
          and "Honor the MAGA" in text, text[:1200])
    check("briefing lists friendly and hostile forces with freshness labels",
          "42nd Infantry Regiment" in text and "2nd Panzer Army" in text
          and "provisional" in text and "friendly" in text and "hostile" in text, text)
    check("briefing includes threat capability and intent separately",
          "capability" in text.lower() and "intent:" in text
          and "Confirmed hostile" in text, text)
    check("briefing includes changes, missing information and priorities",
          "observed" in text.lower() and "information panel" in text
          and "RECOMMENDED PRIORITIES" in text, text)
    check("briefing clearly says it is advisory and view loss is not destruction",
          "Advisory only" in text and "not destroyed" in text, text[-400:])
    check("briefing history and object fields are returned for the UI",
          len(data["friendly_forces"]) == 1 and len(data["enemy_forces"]) == 1
          and len(data["threats"]) >= 1 and len(data["missing_information"]) >= 2,
          str((len(data["friendly_forces"]), len(data["enemy_forces"]))))
    context = advisor.context_for(cid, "What is the military situation?")
    check("advisor chat context includes military memory and missing information",
          "MILITARY" in context and "2ND PANZER ARMY" in context.upper()
          and "information panel" in context, context[:600])


# --------------------------------------------------------------- UI access


def _buttons(widget):
    found = []
    for child in widget.winfo_children():
        if child.winfo_class() == "TButton":
            try:
                found.append((str(child.cget("text")), child))
            except Exception:              # noqa: BLE001
                pass
        found.extend(_buttons(child))
    return found


def test_military_ui_tab_briefing_and_confirmations():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_mil_ui_")
    db.init_db()
    cid = db.create_campaign("Test campaign", "call_of_war", nation="Rust Belt")
    military.record_army_rows(cid, [
        {"army_id": "42", "name": "42nd Infantry Regiment", "location": "Topeka",
         "status": "UNDER ATTACK", "unit_fraction_text": "2/10",
         "health_current": 26.3, "health_max": 30.0, "condition_percent": 59}],
        source="frame-0007.jpg")
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    _pump(app, 0.4)
    mc = app.military_center
    sidebar = app.workspace_sidebar
    try:
        app_cid = app.campaign_id
        tabs = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        check("Military Intelligence has its own notebook tab",
              len(tabs) >= 12 and "Military Intelligence" in tabs[11], str(tabs))
        subtabs = [mc.tabs.tab(i, "text") for i in range(mc.tabs.index("end"))]
        check("Military Intelligence has briefing, armies, identities and requests sections",
              any("Briefing" in text for text in subtabs)
              and any("Armies" in text for text in subtabs)
              and any("Identities" in text for text in subtabs)
              and any("Requests" in text for text in subtabs), str(subtabs))
        check("sidebar exposes Briefing and Military buttons",
              any(text == "Briefing" for text, _b in _buttons(sidebar))
              and any(text == "Military" for text, _b in _buttons(sidebar)),
              str([text for text, _b in _buttons(sidebar)]))
        app._set_workspace_mode(True)
        _pump(app, 0.1)
        check("workspace mode keeps the Military tab visible",
              str(app.notebook.tab(11, "state")) == "normal")
        briefing_button = next(button for text, button in _buttons(sidebar)
                               if text == "Briefing")
        briefing_button.invoke()
        _pump(app, 0.2)
        check("sidebar Briefing button opens the briefing",
              app.notebook.index("current") == 11 and mc.tabs.index("current") == 0,
              str((app.notebook.index("current"), mc.tabs.index("current"))))
        briefing_text = mc.briefing_text.get("1.0", "end")
        check("UI briefing shows the campaign briefing text",
              "CAMPAIGN BRIEFING" in briefing_text
              and "MISSING INFORMATION" in briefing_text, briefing_text[:200])
        check("UI army table shows the observed army",
              len(mc.armies_tree.get_children()) == 1
              and "42nd Infantry Regiment" in str(mc.armies_tree.item(
                  mc.armies_tree.get_children()[0], "values")),
              str(mc.armies_tree.get_children()))

        app.open_military(1)
        _pump(app, 0.15)
        check("open_military selects a requested section",
              app.notebook.index("current") == 11 and mc.tabs.index("current") == 1)
        iid = mc.armies_tree.get_children()[0]
        mc.armies_tree.selection_set(iid)
        mc.confirm_selected_army()
        _pump(app, 0.15)
        row = military.get_army(int(iid))
        check("UI confirm button marks an army player-confirmed",
              row["confirmed"] == 1 and row["evidence_class"] == "manual", str(row))
        mc.armies_tree.selection_set(iid)
        mc.side_var.set("allied")
        mc.set_selected_side()
        _pump(app, 0.15)
        row = military.get_army(int(iid))
        check("UI side control changes classification with confirmation",
              row["side"] == "allied" and row["confirmed"] == 1, str(row))

        app.open_military(2)
        _pump(app, 0.15)
        mc.identity_name.set("Western coalition")
        mc.identity_kind.set("coalition")
        mc.identity_role.set("partner")
        mc.identity_aliases.set("MAGA")
        mc.identity_members.set("West Texas")
        mc.propose_identity()
        _pump(app, 0.15)
        proposed = [i for i in military.identities(app_cid)
                    if i["canonical_name"] == "Western coalition"]
        check("UI proposal creates an unconfirmed identity",
              len(proposed) == 1 and not proposed[0]["confirmed"]
              and military.resolve_name(app_cid, "MAGA")["status"] == "needs_confirmation",
              str(proposed))
        check("identity table marks the proposal as needing confirmation",
              "needs confirmation" in str(mc.identities_tree.item(str(proposed[0]["id"]),
                                                                "values")),
              str(mc.identities_tree.get_children()))
        mc.confirm_selected_identity()
        _pump(app, 0.15)
        resolved = military.resolve_name(app_cid, "MAGA")
        check("UI confirmation activates the identity, alias and member",
              resolved["status"] == "confirmed"
              and resolved["canonical_name"] == "Western coalition"
              and "West Texas" in resolved["members"], str(resolved))
        military.record_map_counters(app_cid, [
            {"count": 2, "box": [100, 120, 30, 24], "confidence": 0.8,
             "nearest_label": "Topeka"}], source="far.png")
        mc.refresh()
        mc.tabs.select(3)
        _pump(app, 0.15)
        check("UI shows missing information requests",
              len(mc.requests_tree.get_children()) >= 1,
              str(mc.requests_tree.get_children()))
    finally:
        try:
            app._on_close()
        except Exception:                  # noqa: BLE001
            pass


def main() -> int:
    for test in (test_identity_resolution_aliases_and_confirmation,
                 test_real_army_panel_recognition_accuracy,
                 test_persistent_memory_changes_dedupe_and_freshness,
                 test_map_counter_dedupe_and_unknowns,
                 test_threats_respect_agreements_and_separate_capability_from_intent,
                 test_information_requests_and_briefing_sections,
                 test_military_ui_tab_briefing_and_confirmations):
        try:
            test()
        except Exception as exc:           # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:30]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
