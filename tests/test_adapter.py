"""Phase 2 checks: interchange adapter round trips and protected Python records."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import adapter, db, intel, geography, military  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}
UID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
NOW = "2026-12-19T10:00:00Z"


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def new_db() -> Path:
    folder = Path(tempfile.mkdtemp(prefix="lwc_adapter_"))
    path = folder / "cabinet.db"
    db.init_db(path=path)
    return path


def sample_document(uid: str = UID, morale=63) -> dict:
    return {
        "schemaVersion": 1,
        "exportedAt": NOW,
        "campaign": {
            "id": uid,
            "name": "Europe 22",
            "nation": {"name": "Testland", "doctrine": "Axis", "dayOfGame": 12,
                       "victoryPoints": 40, "provinceCount": 1, "isPremium": False},
            "createdAt": NOW, "updatedAt": NOW,
            "provinces": [{
                "id": "p-1", "name": "Springfield", "isCapital": True, "isUrban": True,
                "morale": morale, "produces": "food", "terrain": "hills",
                "buildings": [{"id": "b-1", "name": "Barracks", "level": 2, "maxLevel": 5}],
                "isOwned": True, "provenance": "observed", "observedAt": NOW,
            }],
            "armies": [{
                "id": "a-1", "name": "1st Army", "owner": "Testland", "doctrine": "Axis",
                "isFriendly": True,
                "units": [{"id": "u-1", "unit": "Infantry", "level": 2, "count": 10,
                           "healthFraction": 0.8}],
                "terrain": "plains", "provinceName": "Springfield", "destination": None,
                "arrivalAt": None, "provenance": "observed", "observedAt": NOW,
            }],
            "intel": [{
                "id": "i-1", "subject": "Berlin", "summary": "Infantry L2 x10 · observed",
                "isConfirmed": True, "source": "Direct Observation", "dayOfGame": 12,
                "recordedAt": NOW,
            }],
            "economy": {"stock": {"food": 1000, "metal": 500},
                        "hourlyIncome": {"food": 40}, "provenance": "observed",
                        "observedAt": NOW},
            "production": [],
            "research": [{
                "id": "r-1", "unit": "Infantry", "level": 2, "dayOfAvailability": 9,
                "cost": {"food": 1200, "oil": 800}, "provenance": "observed",
                "observedAt": NOW,
            }],
            "diplomacy": [{"id": "d-1", "nation": "France", "relation": "War",
                           "provenance": "observed", "observedAt": NOW}],
            "market": [{"id": "m-1", "resource": "food", "quantity": 10000, "price": 1200,
                        "direction": "Buy", "provenance": "observed", "observedAt": NOW}],
            "objectives": ["Hold the Rhine line until day 30"],
            "lastCollection": None,
        },
        "orders": [
            {
                "id": "h-1", "title": "Fortify Springfield",
                "department": "Army Command", "objective": "Raise morale",
                "affectedTargets": ["Springfield"], "requiredResources": {"food": 100},
                "estimatedMinutes": 30, "expectedBenefit": "Morale recovers",
                "risk": "Thin garrison", "confidence": 0.8,
                "reasoning": "Morale is low", "evidence": [],
                "status": "Pending", "createdAt": NOW, "expiresAt": None,
                "decidedAt": None, "commanderNote": None,
                "guidedSteps": [{"id": "s-1", "instruction": "Open Springfield",
                                 "location": "Province panel",
                                 "expectedResult": "Morale bar is shown"}],
                "completedAt": None, "failureReason": None, "outcome": None,
            },
            {
                "id": "h-2", "title": "Reinforce the border",
                "department": "Strategic Planning", "objective": "Move 1st Army",
                "affectedTargets": [], "requiredResources": {}, "estimatedMinutes": 0,
                "expectedBenefit": "Border is held", "risk": "",
                "confidence": 0.6, "reasoning": "Reported advance", "evidence": [],
                "status": "Approved", "createdAt": NOW, "expiresAt": None,
                "decidedAt": NOW, "commanderNote": "Approved earlier",
                "guidedSteps": [], "completedAt": None, "failureReason": None,
                "outcome": None,
            },
        ],
    }


def test_import_snapshot_round_trip():
    path = new_db()
    document = sample_document()
    result = adapter.import_document(document, path=path)
    check("import counts what it read",
          result["campaigns"] == 1 and result["campaigns_created"] == 1
          and result["provinces"] == 1 and result["armies"] == 1
          and result["orders"] == 2 and result["research"] == 1
          and result["diplomacy"] == 1 and result["market"] == 1
          and result["intel"] >= 1 and result["economy"] >= 3,
          str(result))
    row = db.campaign_by_uid(UID, path=path)
    check("the campaign is matched by its stable id", row is not None
          and row["name"] == "Europe 22" and row["doctrine"] == "Axis", str(row))
    campaign_id = int(row["id"])

    snapshot = adapter.interchange_document(campaign_id, path=path)
    campaign = snapshot["campaign"]
    province = campaign["provinces"][0] if campaign["provinces"] else {}
    check("the snapshot keeps the province's observed facts",
          campaign["id"] == UID and province.get("name") == "Springfield"
          and province.get("morale") == 63 and province.get("terrain") == "hills"
          and province.get("produces") == "food" and province.get("isOwned") is True
          and province.get("provenance") == "observed"
          and province.get("buildings") == [{"id": province["buildings"][0]["id"],
                                              "name": "Barracks", "level": 2,
                                              "maxLevel": 5}],
          str(province)[:400])
    army = campaign["armies"][0] if campaign["armies"] else {}
    check("the snapshot keeps the army and its units",
          army.get("name") == "1st Army" and army.get("isFriendly") is True
          and army.get("provinceName") == "Springfield"
          and len(army.get("units") or []) == 1
          and army["units"][0]["unit"] == "Infantry"
          and army["units"][0]["count"] == 10
          and army["units"][0]["level"] == 2
          and abs(army["units"][0]["healthFraction"] - 0.8) < 1e-9,
          str(army)[:400])
    check("the snapshot keeps the confirmed report",
          any(item.get("subject") == "Berlin" and item.get("isConfirmed") is True
              and item.get("source") == "Direct Observation"
              for item in campaign["intel"]), str(campaign["intel"])[:300])
    economy = campaign.get("economy") or {}
    check("the snapshot keeps the observed stockpile and income",
          economy.get("stock", {}).get("food") == 1000
          and economy.get("stock", {}).get("metal") == 500
          and economy.get("hourlyIncome", {}).get("food") == 40
          and economy.get("provenance") == "observed", str(economy))
    research = campaign["research"][0] if campaign["research"] else {}
    check("the snapshot keeps the research entry",
          research.get("unit") == "Infantry" and research.get("level") == 2
          and research.get("dayOfAvailability") == 9
          and research.get("cost", {}).get("food") == 1200
          and research.get("cost", {}).get("oil") == 800, str(research))
    check("the snapshot keeps the diplomacy relation",
          any(item.get("nation") == "France" and item.get("relation") == "War"
              for item in campaign["diplomacy"]), str(campaign["diplomacy"]))
    market = campaign["market"][0] if campaign["market"] else {}
    check("the snapshot keeps the market offer",
          market.get("resource") == "food" and market.get("quantity") == 10000
          and market.get("price") == 1200 and market.get("direction") == "Buy",
          str(market))
    check("the snapshot keeps the objectives",
          "Hold the Rhine line until day 30" in campaign["objectives"],
          str(campaign["objectives"]))
    orders = {item["id"]: item for item in snapshot["orders"]}
    check("the snapshot carries the orders in the app's shape",
          len(orders) == 2 and orders["h-1"]["status"] == "Pending"
          and orders["h-1"]["department"] == "Army Command"
          and orders["h-1"]["guidedSteps"][0]["instruction"] == "Open Springfield"
          and orders["h-2"]["status"] == "Approved"
          and orders["h-2"]["decidedAt"] == NOW,
          str(orders)[:400])

    # Reconciliation: Python decisions and confirmed rows are never overwritten.
    db.decide_order("h-1", "approve", note="Go", path=path)
    intel.manual_add(campaign_id, "report", "Berlin", "summary",
                     "Player-confirmed Berlin report", path=path)
    document2 = sample_document()
    document2["orders"] = [
        dict(document2["orders"][0], status="Rejected", commanderNote="Changed in the file"),
        dict(document2["orders"][1], title="Renamed in the file"),
        {
            "id": "h-3", "title": "New from the app", "department": "Industry",
            "objective": "Build a factory", "status": "Pending",
            "createdAt": NOW, "guidedSteps": [], "affectedTargets": [],
            "requiredResources": {}, "confidence": 0.55,
        },
    ]
    second = adapter.import_document(document2, path=path)
    check("re-import adds new orders and keeps decided ones",
          second["orders"] == 1 and second["orders_skipped"] == 2, str(second))
    kept = db.get_order("h-1", path=path)
    check("a decided order is not overwritten by an older file",
          kept["status"] == "Approved" and kept["commander_note"] == "Go",
          str(kept)[:300])
    h2 = db.get_order("h-2", path=path)
    check("an approved order keeps its title and decision",
          h2["title"] == "Reinforce the border" and h2["status"] == "Approved",
          str(h2)[:300])
    check("a new order in the file is stored",
          db.get_order("h-3", path=path)["title"] == "New from the app")

    snapshot2 = adapter.interchange_document(campaign_id, path=path)
    berlin = [item for item in snapshot2["campaign"]["intel"] if item["subject"] == "Berlin"]
    check("the confirmed report is not overwritten by the re-import",
          any(item["isConfirmed"] and "Player-confirmed" in item["summary"]
              for item in berlin), str(berlin)[:300])
    conflicts = intel.conflicts(campaign_id, path=path)
    check("a differing imported reading opens a conflict instead",
          any(item["subject"] == "Berlin" and item["new_value"]
              == "Infantry L2 x10 · observed" for item in conflicts),
          str(conflicts)[:300])

    # Missing values stay absent instead of being invented.
    plain = sample_document("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", morale=None)
    plain["campaign"]["provinces"][0]["provenance"] = "estimated"
    plain["campaign"]["provinces"][0]["terrain"] = "urban"
    plain["campaign"]["provinces"][0]["produces"] = None
    plain["campaign"]["provinces"][0]["buildings"] = []
    plain["orders"] = []
    adapter.import_document(plain, path=path)
    new_row = db.campaign_by_uid("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", path=path)
    new_snapshot = adapter.interchange_document(int(new_row["id"]), path=path)
    item = new_snapshot["campaign"]["provinces"][0]
    check("missing morale stays absent and keeps its provenance",
          item.get("morale") is None and item.get("provenance") == "estimated"
          and item.get("produces") is None and item.get("terrain") == "urban"
          and item.get("buildings") == [], str(item)[:300])

    # A web store export creates a round whose id is new to Python.
    web_uid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    store = {
        "schema": 1, "activeCampaignId": web_uid,
        "campaigns": [{
            "id": web_uid, "name": "Web Round",
            "nation": {"name": "Webland", "doctrine": "Allies", "dayOfGame": 3,
                       "victoryPoints": 0, "provinceCount": 0, "isPremium": False},
            "createdAt": NOW, "updatedAt": NOW, "provinces": [], "armies": [],
            "intel": [], "economy": None, "production": [], "research": [],
            "diplomacy": [], "market": [], "objectives": [], "lastCollection": None,
        }],
        "orders": {web_uid: [{
            "id": "w-1", "title": "Scout east", "department": "Intelligence",
            "objective": "Read the eastern panel", "status": "Pending",
            "createdAt": NOW, "guidedSteps": [], "affectedTargets": [],
            "requiredResources": {}, "confidence": 0.5,
        }]},
    }
    web_result = adapter.import_document(store, path=path)
    web_row = db.campaign_by_uid(web_uid, path=path)
    check("a web store export is imported with its orders",
          web_result["campaigns_created"] == 1 and web_result["orders"] == 1
          and web_row is not None, str(web_result))
    web_orders = adapter.orders_for(int(web_row["id"]), path=path)
    check("the imported web order is readable in the app's shape",
          len(web_orders) == 1 and web_orders[0]["title"] == "Scout east"
          and web_orders[0]["department"] == "Intelligence"
          and web_orders[0]["campaignID"] == web_uid, str(web_orders))


def test_newer_schema_is_refused():
    path = new_db()
    document = sample_document()
    document["schemaVersion"] = 2
    message = ""
    try:
        adapter.import_document(document, path=path)
    except ValueError as exc:
        message = str(exc)
    check("a file from a newer schema is refused with a plain message",
          "newer version" in message and "schema 2" in message, message)
    store = {"schema": 3, "campaigns": [], "orders": {}}
    message = ""
    try:
        adapter.import_document(store, path=path)
    except ValueError as exc:
        message = str(exc)
    check("a web store from a newer schema is refused too",
          "newer version" in message and "schema 3" in message, message)
    check("nothing was created by the refused files",
          db.campaigns(path=path) == [], str(db.campaigns(path=path)))


def main() -> int:
    for test in (test_import_snapshot_round_trip, test_newer_schema_is_refused):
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
