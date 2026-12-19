"""Checks for the Collect All Intelligence workflow and its persisted session.

All data is synthetic and kept in temporary folders. No game window, Tesseract
or model is used.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import collection, command, db, economy, geography, intel, military, ocr, reports  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_campaign():
    path = Path(tempfile.mkdtemp(prefix="lwc_collection_")) / "cabinet.db"
    db.init_db(path=path)
    cid = db.create_campaign("Collection Round", "call_of_war", "Testland", "Allies", path=path)
    return path, cid


def test_requirements_and_statuses():
    path, cid = fresh_campaign()
    empty = collection.snapshot(cid, path=path)
    check("the collection has all fifteen requirements",
          len(empty["requirements"]) == 15 and len(collection.ALL_KEYS) == 15,
          str([item["key"] for item in empty["requirements"]]))
    check("a new campaign reports missing groups, not invented zeroes",
          empty["state"] == "idle" and empty["missingCount"] >= 14
          and empty["progress"]["completed"] == 0 and empty["next"] is not None,
          str(empty["progress"]))
    check("the workflow stays passive and advisory",
          empty["passiveOnly"] is True and empty["navigationAuthorized"] is False
          and empty["advisoryOnly"] is True, str(empty))

    # Seed one fresh record in every domain the backend can currently read.
    db.set_campaign_clock(cid, game_day=14, game_speed=2, path=path)
    intel.log_screen(cid, "seed", "province_admin", "stored", source="test", path=path)
    geography.record_province(cid, "Springfield", {
        "owner": "Testland", "side": "friendly", "morale": 70, "resource": "food",
        "production": [20.0, 4.0], "infrastructure": ["Industry L2"],
    }, source="test", screen="province_admin", confidence=0.8, path=path)
    geography.observe_map(cid, {
        "labels": [
            {"name": "Springfield", "confidence": 0.9, "box": [100, 100, 190, 120]},
            {"name": "Chicago", "confidence": 0.9, "box": [240, 120, 310, 140]},
        ],
        "counters": [], "rejected_counters": [], "rejected_labels": [],
        "viewport": {"box": [0, 0, 800, 600]}, "zoom": {"bucket": "near"}, "seconds": 0.1,
        "cache": {}, "timings": {},
    }, source="test", path=path)
    military.record_army_observation(cid, {
        "name": "1st Army", "owner": "Testland", "side": "friendly",
        "unit_types": [{"type": "Infantry", "count": 10, "level": 2}],
        "location": "Springfield", "terrain": "plains", "source_kind": "army_detail",
    }, source="test", screen="army_info", path=path)
    military.record_army_rows(cid, [
        {"name": "2nd Army", "owner": "Testland", "unit_fraction": "10/10", "health": "100%"},
    ], source="test", screen="army_info", path=path)
    resource_observations = []
    for identity in economy.RESOURCES:
        resource_observations.extend([
            {"kind": "resource_stockpile", "subject": identity, "attribute": "stockpile",
             "value": "9000", "numeric": 9000, "confidence": 0.85},
            {"kind": "resource_production", "subject": identity, "attribute": "per_hour",
             "value": "120", "numeric": 120, "confidence": 0.85},
            {"kind": "resource_consumption", "subject": identity, "attribute": "per_hour",
             "value": "80", "numeric": 80, "confidence": 0.85},
        ])
    resource_observations.append({
        "kind": "resource_stockpile", "subject": "manpower", "attribute": "capacity",
        "value": "5000", "numeric": 5000, "confidence": 0.85,
    })
    economy.observe(cid, resource_observations + [
        {"kind": "construction_queue", "subject": "Industry", "attribute": "progress",
         "value": "50", "numeric": 50, "unit": "%", "confidence": 0.8},
        {"kind": "unit_production_queue", "subject": "Infantry", "attribute": "progress",
         "value": "30", "numeric": 30, "unit": "%", "confidence": 0.8},
        {"kind": "research", "subject": "Improved Infantry", "attribute": "progress",
         "value": "40", "numeric": 40, "unit": "%", "confidence": 0.8},
    ], source="test", path=path)
    intel.add_live(cid, [{
        "kind": "diplomacy", "subject": "Rival", "attribute": "relation", "value": "War",
        "confidence": 0.9, "screen": "diplomacy",
    }], source="test", path=path)
    intel.add_live(cid, [{
        "kind": "espionage", "subject": "Rival", "attribute": "report", "value": "spotted",
        "confidence": 0.8, "screen": "espionage",
    }], source="test", path=path)
    intel.add_live(cid, [{
        "kind": "battle", "subject": "Springfield", "attribute": "outcome", "value": "Victory",
        "confidence": 0.8, "screen": "combat_report",
    }], source="test", path=path)
    intel.add_live(cid, [{
        "kind": "report", "subject": "Standings", "attribute": "rank", "value": "3",
        "numeric": 3, "confidence": 0.8, "screen": "victory_points",
    }], source="test", path=path)
    command.save_profile(cid, {"desired_finish": "Hold the line until day 30"}, path=path)
    db.save_operation_report(cid, {"reportVersion": 1, "chief": {"summary": "Ready"},
                                   "createdAt": db.now_iso()}, path=path)

    data = collection.snapshot(cid, path=path)
    by_key = {item["key"]: item for item in data["requirements"]}
    for key in ("clock", "national_status", "resources", "province_admin", "territory",
                "army_lists", "army_composition", "queues", "research", "diplomacy",
                "player_profile", "espionage", "battle_reports", "victory_points",
                "strategic_geography"):
        check(f"{key} is read as current from fresh memory",
              by_key[key]["complete"] is True and by_key[key]["status"] == "current",
              str(by_key[key]))
    check("all fifteen groups are current when every domain is fresh",
          data["missingCount"] == 0 and data["progress"]["percent"] == 100
          and data["next"] is None, str(data["progress"]))
    started = collection.start_session(cid, mode="full", path=path)
    check("a full collection starts when everything is already current",
          started["state"] == "collecting" and collection.is_complete(cid, path=path),
          str(started)[:300])
    completed = collection.complete_session(cid, path=path)
    check("completion is persisted with one hundred percent progress",
          completed["state"] == "complete" and completed["progress"]["percent"] == 100
          and bool(completed["completedAt"]), str(completed["progress"]))


def test_session_pause_resume_cancel_and_recovery():
    path, cid = fresh_campaign()
    started = collection.start_session(cid, mode="full", path=path)
    check("collecting starts with a persisted session",
          started["state"] == "collecting" and bool(started["session"])
          and started["progress"]["total"] == 15, str(started["progress"]))
    session_id = started["session"]
    paused = collection.set_state(cid, "pause", path=path)
    check("pause keeps the session id and progress",
          paused["state"] == "paused" and paused["session"] == session_id
          and paused["progress"]["total"] == 15, str(paused["state"]))
    resumed = collection.set_state(cid, "resume", path=path)
    check("resume continues the same session",
          resumed["state"] == "collecting" and resumed["session"] == session_id,
          str(resumed["state"]))
    recovered = collection.recover_session(cid, path=path)
    check("a backend restart recovers the session paused for the player",
          recovered["state"] == "paused" and recovered["recovered"] is True
          and recovered["session"] == session_id, str(recovered))
    cancelled = collection.set_state(cid, "cancel", path=path)
    check("cancel is persisted and preserves campaign memory",
          cancelled["state"] == "cancelled" and cancelled["session"] == session_id
          and cancelled["completedAt"] is None, str(cancelled["state"]))
    stored = collection.load_session(cid, path=path)
    check("the cancelled session survives a reload",
          stored["state"] == "cancelled" and stored["id"] == session_id, str(stored))


def test_quick_update_targets_missing_only():
    path, cid = fresh_campaign()
    db.set_campaign_clock(cid, game_day=14, path=path)
    intel.log_screen(cid, "seed", "province_admin", "stored", source="test", path=path)
    quick = collection.start_session(cid, mode="quick", path=path)
    check("Quick Update targets the missing groups, not the whole checklist",
          quick["mode"] == "quick" and "clock" not in quick["targets"]
          and "province_admin" in quick["targets"] and len(quick["targets"]) >= 10,
          str(quick["targets"]))
    check("Quick Update reports its smaller progress total",
          quick["progress"]["total"] == len(quick["targets"]),
          str(quick["progress"]))


def test_clock_battle_and_standings_parsers():
    clock = ocr.parse_clock_text("Day 14\nSpeed: 2x\nCall of War")
    check("the top strip parses game day fourteen and speed two",
          clock.get("gameDay") == 14 and clock.get("gameSpeed") == 2.0, str(clock))
    absent = ocr.parse_clock_text("Province Administration")
    check("missing clock text stays unknown instead of day one",
          absent.get("gameDay") is None and absent.get("gameSpeed") is None, str(absent))
    diplo = reports.parse_diplomacy_records("Germany: War\nCoalition members: France, Italy")
    check("explicit diplomacy lines and coalition members are read",
          len(diplo) == 3 and diplo[0]["subject"] == "Germany"
          and diplo[0]["value"] == "War"
          and {item["subject"] for item in diplo[1:]} == {"France", "Italy"}, str(diplo))
    battle = reports.parse_battle_records("Battle Report\nAttacker: 1st Army\nOutcome: Victory\n"
                                          "Losses: 120")
    check("explicit battle report fields are read",
          len(battle) == 1 and battle[0]["kind"] == "battle"
          and "Victory" in battle[0]["value"], str(battle))
    standings = reports.parse_standings_records("Nation: Testland\nRank: 3\nVictory Points: 1,250")
    check("explicit standings lines are read with numeric values",
          len(standings) == 2 and standings[0]["attribute"] == "rank"
          and standings[1]["numeric"] == 1250.0, str(standings))


def main() -> int:
    for test in (test_requirements_and_statuses, test_session_pause_resume_cancel_and_recovery,
                 test_quick_update_targets_missing_only, test_clock_battle_and_standings_parsers):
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
    sys.exit(main())
