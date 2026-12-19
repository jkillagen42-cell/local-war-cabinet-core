"""Continuous campaign cycle checks: ministries, Inspector General, Chief of Staff, clock.

No turns or rounds are simulated: every pass reads persistent campaign memory.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import cycle, db, economy, intel, military, geography  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def new_db() -> Path:
    folder = Path(tempfile.mkdtemp(prefix="lwc_cycle_"))
    path = folder / "cabinet.db"
    db.init_db(path=path)
    return path


def seed_campaign(path: Path) -> int:
    cid = db.create_campaign("Continuous Round", "call_of_war", "Testland", "Allies",
                             path=path)
    geography.record_province(cid, "Springfield", {
        "owner": "Testland", "side": "friendly", "morale": 22, "capital": True,
        "terrain": "plains", "resource": "food",
    }, source="test", screen="province_admin", confidence=0.8, path=path)
    military.record_army_observation(cid, {
        "name": "1st Army", "owner": "Testland", "side": "friendly",
        "unit_types": [{"type": "Infantry", "count": 10, "level": 2}],
        "location": "Springfield", "terrain": "plains",
    }, source="test", screen="army_info", path=path)
    military.record_army_observation(cid, {
        "name": "Enemy Corps", "owner": "Rival", "side": "hostile",
        "unit_types": [{"type": "Infantry", "count": 25, "level": 3}],
        "location": "Chicago", "terrain": "plains",
    }, source="test", screen="army_info", path=path)
    economy.observe(cid, [
        {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
         "numeric": 400, "value": "400", "confidence": 0.9},
        {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
         "numeric": 0, "value": "0", "confidence": 0.9},
    ], source="test", screen="resource_overview", path=path)
    db.add_order(cid, {"title": "Fortify Springfield", "department": "Army Command",
                       "objective": "Raise morale", "status": "Pending"}, path=path)
    intel.add(cid, [{"category": "domestic", "kind": "research", "subject": "Infantry",
                     "attribute": "level", "value": "L2", "confidence": 0.8,
                     "data": {"unit": "Infantry", "level": 2, "dayOfAvailability": 9,
                              "cost": {"food": 1200}}}],
              source="test", path=path)
    intel.add(cid, [{"category": "foreign", "kind": "diplomacy", "subject": "Rival",
                     "attribute": "relation", "value": "War", "confidence": 0.8}],
              source="test", path=path)
    intel.add_live(cid, [{"kind": "province", "subject": "Springfield",
                          "attribute": "morale", "value": "22%", "confidence": 0.8}],
                   source="test", path=path)
    return cid


def test_ministries_inspector_and_chief():
    path = new_db()
    cid = seed_campaign(path)
    memory = cycle.load_memory(cid, path=path)
    check("memory loads the persistent campaign records",
          len(memory["armies"]) >= 2 and len(memory["provinces"]) >= 1
          and memory["economy"].get("identities") and memory["orders"],
          str({key: len(memory[key]) if isinstance(memory[key], list) else bool(memory[key])
               for key in ("armies", "provinces", "economy", "orders")}))
    findings = cycle.ministry_pass(cid, memory, path=path)
    departments = {item["department"] for item in findings}
    check("every ministry reads the memory and reports advisory findings",
          {"Army Command", "Industry", "Production", "Research", "Diplomacy",
           "Strategic Planning"} <= departments, str(sorted(departments)))
    check("every finding is marked advisory", all(item.get("advisoryOnly") for item in findings))
    low = next((item for item in findings if item["department"] == "Industry"
                and item["severity"] in ("critical", "caution")), None)
    check("low province morale is reported by Industry", low is not None, str(findings)[:300])

    verification = cycle.inspector_general(cid, findings, memory, path=path)
    check("the Inspector General checks every finding and gives a verdict",
          verification["checked"] == len(findings)
          and verification["verified"] >= 1
          and verification["verdict"] in ("verified", "qualified", "unsupported"),
          str(verification))
    check("verified findings keep their severity and evidence",
          any(item.get("verified") and item.get("severity") == "caution"
              for item in findings), str([(item["title"], item.get("verified"))
                                          for item in findings])[:300])

    weak = [cycle._finding("Industry", "Unsupported critical claim", "detail", "critical",
                          0.9, [], "weak")]
    weak_verification = cycle.inspector_general(cid, weak, memory, path=path)
    check("a finding without evidence is downgraded before the Chief of Staff sees it",
          weak[0]["severity"] == "caution" and weak[0]["verified"] is False
          and weak_verification["downgraded"] == 1, str(weak))

    first = cycle.chief_of_staff(findings, verification, None)
    check("the Chief of Staff consolidates verified findings and reports them",
          first["verified"] == verification["verified"]
          and first["advisoryOnly"] is True and bool(first["summary"]),
          str(first)[:300])
    verified_titles = {item["title"] for item in findings if item.get("verified")}
    check("developments are drawn from verified findings only",
          all(item["title"] in verified_titles for item in first["developments"]),
          str(first["developments"])[:300])
    previous_payload = {"chief": {"developments": first["developments"]}}
    second = cycle.chief_of_staff(findings, verification, previous_payload)
    repeated = {item["title"] for item in second["developments"]} & {
        item["title"] for item in first["developments"]}
    check("a second pass does not report the same development again",
          not repeated, str(repeated))


def test_cycle_executor_persists_report():
    path = new_db()
    cid = seed_campaign(path)
    other = db.create_campaign("Other Round", "call_of_war", "Otherland", "Axis", path=path)
    executor = cycle.build_executor(path)
    report = executor.execute(cid, ["intel_live", "orders"], revision=7)
    check("one pass produces a consolidated advisory report",
          report["reportVersion"] == 1 and report["campaignId"] == cid
          and report["kinds"] == ["intel_live", "orders"]
          and report["advisoryOnly"] is True and report["significant"] is True,
          str(report)[:300])
    check("the report covers every ministry",
          [item["department"] for item in report["ministries"]]
          == list(cycle.MINISTRY_NAMES),
          str([item["department"] for item in report["ministries"]]))
    check("the report carries the Inspector General verdict and Chief summary",
          report["verification"]["verdict"] in ("verified", "qualified", "unsupported")
          and bool(report["chief"]["summary"]), str(report["chief"])[:200])
    stored = db.last_operation_report(cid, path=path)
    check("the report is kept in the campaign database",
          stored is not None and stored["payload"]["reportVersion"] == 1
          and stored["revision"] == 7 and stored["significant"] is True
          and "intel_live" in stored["kinds"], str(stored)[:300])
    check("the report is isolated per campaign",
          db.last_operation_report(other, path=path) is None)

    second = executor.execute(cid, ["intel_live"], revision=8)
    first_titles = {item["title"] for item in report["chief"]["developments"]}
    second_titles = {item["title"] for item in second["chief"]["developments"]}
    check("a repeated pass reports no repeated development",
          not (first_titles & second_titles), str(second_titles))


def test_clock_tracks_day_speed_and_observation():
    path = new_db()
    first = seed_campaign(path)
    second = db.create_campaign("Second Round", "call_of_war", "Otherland", "Axis", path=path)
    empty = db.campaign_clock(first, path=path)
    check("a new campaign has no invented game day or speed",
          empty["gameDay"] is None and empty["gameSpeed"] is None
          and empty["observedFrom"] is None, str(empty))
    clock = db.set_campaign_clock(first, game_day=12, path=path)
    check("recording the game day starts observation and keeps the speed absent",
          clock["gameDay"] == 12 and clock["gameSpeed"] is None
          and bool(clock["observedFrom"]), str(clock))
    started = clock["observedFrom"]
    clock = db.set_campaign_clock(first, game_speed=2.5, path=path)
    check("recording the speed keeps the day and the first observation time",
          clock["gameDay"] == 12 and clock["gameSpeed"] == 2.5
          and clock["observedFrom"] == started, str(clock))
    clock = db.set_campaign_clock(first, game_day=15, path=path)
    check("the day advances while the speed stays recorded",
          clock["gameDay"] == 15 and clock["gameSpeed"] == 2.5, str(clock))
    clock = db.set_campaign_clock(first, game_day=0, game_speed=-1, path=path)
    check("invalid clock readings are ignored",
          clock["gameDay"] == 15 and clock["gameSpeed"] == 2.5, str(clock))
    check("another campaign has its own clock",
          db.campaign_clock(second, path=path)["gameDay"] is None)
    memory = cycle.load_memory(first, path=path)
    view = cycle._clock(memory)
    check("the cycle report reads the stored game clock",
          view["gameDay"] == 15 and view["gameSpeed"] == 2.5, str(view))
    check("freshness is reported from the last observation, not a turn number",
          view["fresh"] in (True, False) and "lastObservationAt" in view, str(view))


def main() -> int:
    for test in (test_ministries_inspector_and_chief,
                 test_cycle_executor_persists_report,
                 test_clock_tracks_day_speed_and_observation):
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
