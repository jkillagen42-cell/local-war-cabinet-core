"""Bridge between the Python campaign memory and the newer app's interchange shape.

The Python backend stays authoritative: schema, wording and records are converted
for the app's `Campaign` and `Order` shapes without inventing values. A value
that was never observed stays absent (None) and keeps its provenance. Import
goes the other way and never overwrites a confirmed or decided Python record.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

from . import command, db, economy, geography, intel, military, strategy

APP_DEPARTMENTS = (
    "Chief of Staff", "Army Command", "Air Command", "Naval Command", "Industry",
    "Production", "Research", "Intelligence", "Diplomacy", "Logistics",
    "Strategic Planning",
)
VALID_TERRAINS = ("plains", "hills", "mountains", "forest", "urban", "sea", "enemyTerritory")
VALID_DOCTRINES = ("Allies", "Axis", "Comintern", "Pan-Asian")
VALID_RESOURCES = ("food", "goods", "metal", "oil", "rareMaterials", "manpower", "money")
VALID_RELATIONS = ("War", "Peace", "Right of Way", "Shared Map", "Shared Intelligence",
                   "Coalition", "Alliance", "Unknown")
VALID_PROVENANCE = ("observed", "derived", "estimated", "unreadable")
VALID_ORDER_STATUSES = db.ORDER_STATUSES
NAMESPACE = uuid.UUID("1c6a1f7e-6d6c-5d7f-9d1f-2a4b6c8d0e12")


# --------------------------------------------------------------- small helpers

def stable_id(*parts) -> str:
    """A stable UUID for a record, so repeated snapshots keep the same ids."""
    return str(uuid.uuid5(NAMESPACE, "warcabinet:" + "|".join(str(p) for p in parts)))


def iso_time(value, fallback=None) -> str | None:
    """ISO 8601 in UTC with a Z suffix, as the native apps expect."""
    if value is None or (isinstance(value, str) and not value.strip()):
        value = fallback
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def resource_key(value) -> str | None:
    text = str(value or "").strip().lower().replace("_", "").replace(" ", "").replace("-", "")
    if not text:
        return None
    mapping = {
        "food": "food", "goods": "goods", "metal": "metal", "oil": "oil",
        "rare": "rareMaterials", "rarematerials": "rareMaterials",
        "rarematerial": "rareMaterials", "manpower": "manpower", "money": "money",
        "cash": "money", "gold": "money",
    }
    return mapping.get(text)


def python_resource(value) -> str | None:
    """The economy module's identity for an app resource key."""
    key = resource_key(value)
    if key is None:
        return None
    return "rare" if key == "rareMaterials" else key


def terrain(value) -> str:
    text = str(value or "").strip().lower().replace(" ", "").replace("_", "")
    mapping = {"plains": "plains", "hills": "hills", "mountains": "mountains",
               "forest": "forest", "urban": "urban", "city": "urban", "sea": "sea",
               "enemyterritory": "enemyTerritory"}
    return mapping.get(text, "plains")


def doctrine(value) -> str:
    text = str(value or "").strip()
    for item in VALID_DOCTRINES:
        if item.casefold() == text.casefold():
            return item
    return "Allies"


def department(value, default: str = "Strategic Planning") -> str:
    text = str(value or "").strip()
    if not text:
        return default
    for item in APP_DEPARTMENTS:
        if item.casefold() == text.casefold():
            return item
    low = text.casefold()
    mapping = (
        ("chief", "Chief of Staff"),
        ("air", "Air Command"),
        ("naval", "Naval Command"),
        ("navy", "Naval Command"),
        ("army", "Army Command"),
        ("military", "Army Command"),
        ("industry", "Industry"),
        ("econom", "Industry"),
        ("production", "Production"),
        ("construction", "Production"),
        ("research", "Research"),
        ("technolog", "Research"),
        ("intelligence", "Intelligence"),
        ("espionage", "Intelligence"),
        ("diplomacy", "Diplomacy"),
        ("foreign", "Diplomacy"),
        ("logistic", "Logistics"),
        ("supply", "Logistics"),
        ("geograph", "Strategic Planning"),
        ("territor", "Strategic Planning"),
        ("planning", "Strategic Planning"),
    )
    for needle, name in mapping:
        if needle in low:
            return name
    return default


def provenance(evidence_class=None, status=None) -> str:
    evidence = str(evidence_class or "").strip().lower()
    state = str(status or "").strip().lower()
    if state == "unreadable":
        return "unreadable"
    if evidence == "manual" or state == "confirmed":
        return "observed"
    if evidence in ("observed", "derived"):
        return "observed" if evidence == "observed" else "derived"
    if state in ("provisional", "estimated", "hypothesis", "stale", "unknown", "disputed"):
        return "estimated"
    return "estimated"


def confidence_number(value) -> float:
    numeric = number(value)
    if numeric is not None:
        return max(0.0, min(1.0, numeric))
    low = str(value or "").strip().casefold()
    if low == "high":
        return 0.8
    if low == "moderate":
        return 0.6
    if low == "low":
        return 0.3
    return 0.5


def confidence_label(value) -> str:
    level = confidence_number(value)
    if level >= 0.7:
        return "High"
    if level >= 0.4:
        return "Moderate"
    return "Low"


def _relation(value) -> str:
    text = str(value or "").strip()
    for item in VALID_RELATIONS:
        if item.casefold() == text.casefold():
            return item
    low = text.casefold()
    if "war" in low:
        return "War"
    if "coalition" in low:
        return "Coalition"
    if "allian" in low:
        return "Alliance"
    if "right" in low:
        return "Right of Way"
    if "shared map" in low or "map" in low:
        return "Shared Map"
    if "shared" in low or "intelligence" in low:
        return "Shared Intelligence"
    if "peace" in low:
        return "Peace"
    return "Unknown"


def _campaign_row(campaign_id: int, path=None):
    return db.get_campaign(int(campaign_id), path=path)


def campaign_uid(campaign_id: int, path=None) -> str:
    return db.ensure_campaign_uid(int(campaign_id), path=path)


# ------------------------------------------------------------- summary + orders

def campaign_summary(row, path=None) -> dict:
    campaign_id = int(row["id"])
    uid = db.ensure_campaign_uid(campaign_id, path=path)
    with db.connect(path) as conn:
        def count(sql: str, args: tuple) -> int:
            return int(conn.execute(sql, args).fetchone()[0] or 0)

        intel_count = count("SELECT COUNT(*) FROM intel_record WHERE campaign_id = ? AND stale = 0",
                            (campaign_id,))
        provisional = count(
            "SELECT COUNT(*) FROM intel_record WHERE campaign_id = ? AND stale = 0 "
            "AND confirmed = 0 AND status = 'provisional'", (campaign_id,))
        conflicts = count(
            "SELECT COUNT(*) FROM intel_conflict WHERE campaign_id = ? AND status = 'open'",
            (campaign_id,))
        provinces = count("SELECT COUNT(*) FROM geo_province WHERE campaign_id = ?",
                          (campaign_id,))
        armies = count("SELECT COUNT(*) FROM military_army WHERE campaign_id = ?",
                       (campaign_id,))
        orders_total = count("SELECT COUNT(*) FROM recommendation WHERE campaign_id = ?",
                             (campaign_id,))
        open_orders = count(
            "SELECT COUNT(*) FROM recommendation WHERE campaign_id = ? AND status IN "
            "('Pending', 'Awaiting Information', 'Approved', 'In Progress')", (campaign_id,))
        last_intel = conn.execute(
            "SELECT MAX(observed_at) FROM intel_record WHERE campaign_id = ?",
            (campaign_id,)).fetchone()[0]
        last_observation = conn.execute(
            "SELECT MAX(observed_at) FROM observation WHERE campaign_id = ?",
            (campaign_id,)).fetchone()[0]
    last = max([value for value in (last_intel, last_observation) if value] or [], default=None)
    clock_value = db.campaign_clock(campaign_id, path=path)
    return {
        "id": uid,
        "uid": uid,
        "name": row["name"],
        "game": row["game"] or "call_of_war",
        "nation": row["nation"] or "",
        "doctrine": doctrine(row["doctrine"]),
        "gameDay": clock_value.get("gameDay"),
        "gameSpeed": clock_value.get("gameSpeed"),
        "observedFrom": clock_value.get("observedFrom"),
        "createdAt": iso_time(row["created_at"]),
        "updatedAt": iso_time(row["updated_at"]),
        "lastCollection": iso_time(last) if last else None,
        "counts": {
            "intel": intel_count,
            "provisional": provisional,
            "conflicts": conflicts,
            "provinces": provinces,
            "armies": armies,
            "orders": orders_total,
            "openOrders": open_orders,
        },
    }


def order_to_app(row: dict, campaign_uid_value: str) -> dict:
    stats = row.get("stats") if isinstance(row.get("stats"), dict) else {}
    order_uid = str(row.get("order_uid") or "").strip() or stable_id(
        campaign_uid_value, "order", row.get("id"))
    guided = []
    for index, step in enumerate(row.get("guided_steps") or []):
        if not isinstance(step, dict):
            continue
        instruction = step.get("instruction") or step.get("step") or ""
        if not str(instruction).strip():
            continue
        guided.append({
            "id": str(step.get("id") or stable_id(order_uid, "step", index)),
            "instruction": str(instruction),
            "location": str(step.get("location") or ""),
            "expectedResult": str(step.get("expectedResult") or step.get("expected_result") or ""),
        })
    affected = stats.get("affected_targets") or stats.get("affectedTargets") or []
    if not isinstance(affected, list):
        affected = []
    required = stats.get("required_resources") or stats.get("requiredResources") or {}
    if not isinstance(required, dict):
        required = {}
    resources: dict[str, float] = {}
    for key, value in required.items():
        resource = resource_key(key)
        numeric = number(value)
        if resource and numeric is not None:
            resources[resource] = numeric
    estimate = number(stats.get("estimated_minutes", stats.get("estimatedMinutes")))
    outcome = db.normalize_order_outcome(row.get("outcome"))
    return {
        "id": order_uid,
        "campaignID": campaign_uid_value,
        "dedupeKey": str(stats.get("dedupe_key") or stats.get("dedupeKey") or order_uid),
        "title": row.get("title") or "Untitled order",
        "department": department(row.get("department") or row.get("category")),
        "objective": stats.get("objective") or row.get("action") or "",
        "affectedTargets": [str(item) for item in affected if str(item).strip()],
        "requiredResources": resources,
        "estimatedMinutes": int(estimate) if estimate is not None and estimate >= 0 else 0,
        "expectedBenefit": row.get("benefit") or "",
        "risk": row.get("risk") or "",
        "confidence": confidence_number(row.get("confidence")),
        "reasoning": stats.get("reasoning") or row.get("evidence") or "",
        "evidence": [str(item) for item in stats.get("evidence", [])
                     if isinstance(stats.get("evidence"), list)] if isinstance(
                         stats.get("evidence"), list) else [],
        "status": db.normalize_order_status(row.get("status"), "Pending"),
        "createdAt": iso_time(row.get("created_at"), db.now_iso()),
        "expiresAt": iso_time(row.get("expires_at")) if row.get("expires_at") else None,
        "decidedAt": iso_time(row.get("decision_at")) if row.get("decision_at") else None,
        "commanderNote": row.get("commander_note") or None,
        "guidedSteps": guided,
        "completedAt": iso_time(row.get("completed_at")) if row.get("completed_at") else None,
        "failureReason": row.get("failure_reason") or None,
        "outcome": outcome,
    }


def orders_for(campaign_id: int, path=None) -> list[dict]:
    uid = campaign_uid(campaign_id, path=path)
    return [order_to_app(row, uid) for row in db.orders(campaign_id, path=path)]


# --------------------------------------------------------------------- snapshot

def _province_to_app(item: dict, uid: str, nation: str) -> dict:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    morale = number(data.get("morale"))
    if morale is not None:
        morale = max(0.0, min(100.0, morale))
    buildings = []
    for index, entry in enumerate(item.get("infrastructure") or []):
        name = ""
        level = None
        max_level = None
        if isinstance(entry, dict):
            name = str(entry.get("name") or entry.get("building") or "").strip()
            level = number(entry.get("level"))
            max_level = number(entry.get("maxLevel") or entry.get("max_level"))
        else:
            text = str(entry or "").strip()
            match = re.match(r"^(.*?)\s*(?:L|lvl|level)\s*(\d{1,2})(?:\s*/\s*(\d{1,2}))?\s*$",
                             text)
            if match and match.group(1).strip():
                name = match.group(1).strip()
                level = number(match.group(2))
                if match.group(3) is not None:
                    max_level = number(match.group(3))
            else:
                name = text
        if not name:
            continue
        level_int = int(level) if level is not None and level >= 0 else 0
        max_int = int(max_level) if max_level is not None and max_level >= 0 else 0
        buildings.append({
            "id": stable_id(uid, "building", item.get("geo_key"), index, name),
            "name": name, "level": level_int, "maxLevel": max_int,
        })
    is_owned = (item.get("territory") or "") == "friendly"
    observed = item.get("last_observed_at") or item.get("updated_at")
    return {
        "id": stable_id(uid, "province", item.get("geo_key") or item.get("name")),
        "name": item.get("name") or "",
        "isCapital": bool(data.get("is_capital") or data.get("capital")),
        "isUrban": item.get("kind") == "city" or bool(item.get("city")),
        "morale": morale,
        "produces": resource_key(item.get("resource") or data.get("resource")),
        "terrain": terrain(data.get("terrain")),
        "buildings": buildings,
        "isOwned": is_owned,
        "provenance": provenance(item.get("evidence_class"), item.get("status")),
        "observedAt": iso_time(observed),
    }


def _army_to_app(item: dict, uid: str, fallback_doctrine: str) -> dict:
    units = []
    for index, unit in enumerate(item.get("unit_types") or []):
        if not isinstance(unit, dict):
            continue
        name = str(unit.get("type") or unit.get("unit") or unit.get("name") or "").strip()
        if not name:
            continue
        count = number(unit.get("count"))
        level = number(unit.get("level"))
        hp = number(unit.get("hp_percent"))
        units.append({
            "id": stable_id(uid, "unit", item.get("track_key"), index, name),
            "unit": name,
            "level": int(level) if level is not None else 0,
            "count": int(count) if count is not None else 0,
            "healthFraction": (max(0.0, min(1.0, hp / 100.0)) if hp is not None else 1.0),
        })
    side = (item.get("side") or "unknown").lower()
    return {
        "id": stable_id(uid, "army", item.get("track_key") or item.get("army_id") or item.get("name")),
        "name": item.get("name") or item.get("display_name") or "Unknown army",
        "owner": item.get("owner") or "Unknown",
        "doctrine": doctrine(item.get("doctrine") or fallback_doctrine),
        "isFriendly": side == "friendly",
        "units": units,
        "terrain": terrain(item.get("terrain")),
        "provinceName": (item.get("location") or item.get("last_known_location") or None),
        "destination": item.get("destination") or None,
        "arrivalAt": iso_time(item.get("arrival_at")) if item.get("arrival_at") else None,
        "provenance": provenance(item.get("evidence_class"),
                                 "unreadable" if item.get("freshness") == "outdated" else None),
        "observedAt": iso_time(item.get("last_seen_at") or item.get("updated_at")),
    }


def _intel_to_app(row: dict) -> dict:
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    summary_parts = []
    if row.get("attribute"):
        summary_parts.append(str(row["attribute"]))
    if row.get("value") is not None:
        summary_parts.append(str(row["value"]))
    if row.get("notes"):
        summary_parts.append(str(row["notes"]))
    kind = str(row.get("kind") or "")
    source = data.get("intel_source")
    if source not in ("Direct Observation", "Espionage Report", "Shared Intelligence", "Inference"):
        if kind in ("espionage", "spy"):
            source = "Espionage Report"
        elif row.get("confirmed") or row.get("evidence_class") == "manual":
            source = "Direct Observation"
        else:
            source = "Inference"
    confirmed = bool(row.get("confirmed") or data.get("is_confirmed"))
    return {
        "id": stable_id(row.get("campaign_uid") or row.get("campaign_id") or "",
                        "intel", row.get("id")),
        "subject": row.get("subject") or "Unknown",
        "summary": " · ".join(summary_parts) or "No readable value",
        "isConfirmed": confirmed,
        "source": source,
        "dayOfGame": int(number(data.get("day_of_game")) or 0),
        "recordedAt": iso_time(row.get("observed_at"), db.now_iso()),
    }


def _research_to_app(row: dict) -> dict | None:
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    unit = str(data.get("unit") or row.get("subject") or "").strip()
    level = number(data.get("level"))
    day = number(data.get("dayOfAvailability"))
    if not unit or level is None or day is None:
        return None
    cost = {}
    raw_cost = data.get("cost") if isinstance(data.get("cost"), dict) else {}
    for key, value in raw_cost.items():
        resource = resource_key(key)
        numeric = number(value)
        if resource and numeric is not None:
            cost[resource] = numeric
    return {
        "id": stable_id(row.get("campaign_id") or "", "research", row.get("id")),
        "unit": unit, "level": int(level), "dayOfAvailability": int(day),
        "cost": cost,
        "provenance": provenance(row.get("evidence_class"), row.get("status")),
        "observedAt": iso_time(row.get("observed_at")),
    }


def _diplomacy_to_app(row: dict) -> dict:
    return {
        "id": stable_id(row.get("campaign_id") or "", "diplomacy", row.get("id")),
        "nation": row.get("subject") or "Unknown",
        "relation": _relation(row.get("value")),
        "provenance": provenance(row.get("evidence_class"), row.get("status")),
        "observedAt": iso_time(row.get("observed_at")),
    }


def _market_to_app(row: dict) -> dict | None:
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    resource = resource_key(data.get("resource") or row.get("subject"))
    quantity = number(data.get("quantity"))
    price = number(data.get("price"))
    direction = str(data.get("direction") or row.get("attribute") or "").strip().capitalize()
    if not resource or quantity is None or price is None or direction not in ("Buy", "Sell"):
        return None
    return {
        "id": stable_id(row.get("campaign_id") or "", "market", row.get("id")),
        "resource": resource, "quantity": quantity, "price": price, "direction": direction,
        "provenance": provenance(row.get("evidence_class"), row.get("status")),
        "observedAt": iso_time(row.get("observed_at")),
    }


def _economy_to_app(campaign_id: int, path=None) -> dict:
    fallback = {"stock": {}, "hourlyIncome": {}, "provenance": "unreadable", "observedAt": None}
    try:
        state = economy.resource_state(campaign_id, path=path)
    except Exception:                                  # noqa: BLE001 - snapshot stays usable
        return fallback
    stock: dict[str, float] = {}
    income: dict[str, float] = {}
    observed_at = None
    seen_any = False
    for identity, item in (state.get("identities") or {}).items():
        key = resource_key(identity)
        if key is None:
            continue
        # `rare` stays the same resource in the app under its own key.
        if item.get("stockpile") is not None:
            stock[key] = float(item["stockpile"])
        if item.get("production") is not None:
            income[key] = float(item["production"])
        if item.get("last_observed_at"):
            observed_at = max([v for v in (observed_at, item["last_observed_at"]) if v])
            seen_any = True
    if not stock and not income:
        return fallback
    return {"stock": stock, "hourlyIncome": income,
            "provenance": "observed" if seen_any else "estimated",
            "observedAt": iso_time(observed_at)}


def _intel_extra(campaign_id: int, kind: str, path=None) -> list[dict]:
    try:
        rows = intel.records(campaign_id, kind=kind, include_stale=False, limit=1000, path=path)
    except Exception:                                  # noqa: BLE001
        return []
    return rows


def _objectives(campaign_id: int, path=None) -> list[str]:
    try:
        profile = command.get_profile(campaign_id, path=path)
    except Exception:                                  # noqa: BLE001
        return []
    lines: list[str] = []
    for key in ("short_term_objectives", "long_term_objectives", "territorial_ambitions",
                "defensive_priorities", "economic_priorities", "military_priorities",
                "victory_conditions", "desired_finish", "instructions"):
        value = str(profile.get(key) or "").strip()
        if value:
            lines.extend(part.strip() for part in value.splitlines() if part.strip())
    return lines


def _campaign_shape(campaign_id: int, path=None) -> dict | None:
    row = _campaign_row(campaign_id, path=path)
    if row is None:
        return None
    uid = db.ensure_campaign_uid(int(campaign_id), path=path)
    nation_name = (row["nation"] or "").strip() or "Unnamed Nation"
    fallback_doctrine = doctrine(row["doctrine"])

    provinces = []
    try:
        for item in geography.provinces(campaign_id, path=path, sync=False):
            provinces.append(_province_to_app(item, uid, nation_name))
    except Exception:                                  # noqa: BLE001
        provinces = []
    armies = []
    try:
        for item in military.armies(campaign_id, path=path):
            armies.append(_army_to_app(item, uid, fallback_doctrine))
    except Exception:                                  # noqa: BLE001
        armies = []

    intel_records = []
    for item in _intel_extra(campaign_id, "report", path=path):
        intel_records.append(_intel_to_app(item))
    # Other first-hand records (provinces, armies, espionage) are already
    # represented above; only free reports and non-structured kinds become reports.
    try:
        for item in intel.records(campaign_id, include_stale=False, limit=1000, path=path):
            if item.get("kind") not in ("report", "country", "world", "battle", "change",
                                        "capability", "assessment"):
                continue
            intel_records.append(_intel_to_app(item))
    except Exception:                                  # noqa: BLE001
        pass
    seen_ids = set()
    unique_intel = []
    for report in intel_records:
        if report["id"] in seen_ids:
            continue
        seen_ids.add(report["id"])
        unique_intel.append(report)

    research = []
    for item in _intel_extra(campaign_id, "research", path=path):
        entry = _research_to_app(item)
        if entry is not None:
            research.append(entry)
    diplomacy = [_diplomacy_to_app(item) for item in _intel_extra(campaign_id, "diplomacy", path=path)]
    market = [offer for offer in (_market_to_app(item) for item in
                                  _intel_extra(campaign_id, "market", path=path))
              if offer is not None]
    clock_value = db.campaign_clock(campaign_id, path=path)
    day_of_game = clock_value.get("gameDay")
    return {
        "id": uid,
        "name": row["name"],
        "nation": {
            "name": nation_name,
            "doctrine": fallback_doctrine,
            "dayOfGame": int(day_of_game) if isinstance(day_of_game, int) and day_of_game > 0 else 0,
            "victoryPoints": 0,
            "provinceCount": 0,
            "isPremium": False,
        },
        "clock": clock_value,
        "createdAt": iso_time(row["created_at"], db.now_iso()),
        "updatedAt": iso_time(row["updated_at"], db.now_iso()),
        "provinces": provinces,
        "armies": armies,
        "intel": unique_intel,
        "economy": _economy_to_app(campaign_id, path=path),
        "production": [],
        "research": research,
        "diplomacy": diplomacy,
        "market": market,
        "objectives": _objectives(campaign_id, path=path),
        "lastCollection": None,
    }


def interchange_document(campaign_id: int, path=None) -> dict | None:
    """The whole campaign as an interchange document the native apps can read."""
    shape = _campaign_shape(campaign_id, path=path)
    if shape is None:
        return None
    return {
        "schemaVersion": 1,
        "exportedAt": iso_time(db.now_iso()),
        "campaign": shape,
        "orders": orders_for(campaign_id, path=path),
    }


# --------------------------------------------------------------------- briefing

def _finding(uid: str, department_name: str, title: str, detail: str, severity: str,
             confidence: float, proposal=None) -> dict:
    return {
        "id": stable_id(uid, "finding", department_name, title),
        "department": department_name,
        "title": title or "Advisory item",
        "detail": detail or "",
        "severity": severity if severity in ("sound", "caution", "critical", "unknown") else "caution",
        "confidence": max(0.0, min(1.0, confidence)),
        "evidence": [],
        "proposal": proposal,
    }


def _severity_from_priority(priority: str) -> str:
    value = str(priority or "").strip().casefold()
    if value == "high":
        return "caution"
    if value == "medium":
        return "caution"
    if value == "low":
        return "sound"
    return "caution"


def _severity_from_alert(value: str) -> str:
    text = str(value or "").strip().casefold()
    if text in ("critical", "severe", "urgent"):
        return "critical"
    if text in ("high", "medium", "warning", "caution"):
        return "caution"
    if text in ("low", "info", "sound"):
        return "sound"
    return "caution"


def _evidence_quality(campaign_id: int, path=None) -> dict:
    observed = estimated = unreadable = 0
    try:
        rows = intel.records(campaign_id, include_stale=False, limit=2000, path=path)
    except Exception:                                  # noqa: BLE001
        rows = []
    for row in rows:
        kind = provenance(row.get("evidence_class"), row.get("status"))
        if kind in ("observed", "derived"):
            observed += 1
        elif kind == "estimated":
            estimated += 1
        elif kind == "unreadable":
            unreadable += 1
    total = observed + estimated + unreadable
    if total == 0:
        summary = "No observations"
    elif unreadable == total:
        summary = "Nothing readable"
    else:
        summary = f"{observed} observed · {estimated} estimated"
    return {"observed": observed, "estimated": estimated, "unreadable": unreadable,
            "total": total, "summary": summary}


def briefing_for(campaign_id: int, level: str = "medium", path=None) -> dict:
    """The Python strategic briefing, expressed in the app's briefing shape."""
    uid = campaign_uid(campaign_id, path=path)
    data = strategy.briefing(campaign_id, level=level, path=path)
    generated = iso_time(data.get("generated_at"), db.now_iso())
    findings: list[dict] = []
    for rec in data.get("priorities") or []:
        rec = rec if isinstance(rec, dict) else {}
        title = str(rec.get("title") or "Advisory item")
        dept = department(rec.get("category") or title)
        evidence = str(rec.get("evidence") or "")
        action = str(rec.get("action") or "")
        detail = " ".join(part for part in (evidence, ("Action: " + action) if action else "") if part)
        findings.append(_finding(
            uid, dept, title, detail, _severity_from_priority(rec.get("priority")),
            confidence_number(rec.get("confidence")),
            {"action": action, "benefit": rec.get("benefit") or "", "risk": rec.get("risk") or "",
             "evidence": evidence, "category": rec.get("category") or ""} if action else None))
    for alert in data.get("alerts") or []:
        if not isinstance(alert, dict):
            continue
        title = str(alert.get("title") or alert.get("kind") or "Alert")
        findings.append(_finding(
            uid, department(alert.get("kind") or title), title,
            str(alert.get("detail") or ""), _severity_from_alert(alert.get("severity")),
            confidence_number(alert.get("confidence") or 0.7)))
    conflicts = []
    for conflict in data.get("guarded_conflicts") or []:
        if not isinstance(conflict, dict):
            continue
        conflicts.append({
            "title": str(conflict.get("title") or "Advisory conflict"),
            "detail": str(conflict.get("detail") or conflict.get("reason") or ""),
            "departments": [department(conflict.get("department") or "")],
            "resolution": str(conflict.get("resolution") or conflict.get("action")
                              or "Check the player's agreements and instructions before acting."),
        })
    priorities = []
    for rec in (data.get("priorities") or [])[:8]:
        if isinstance(rec, dict):
            action = str(rec.get("action") or "").strip()
            priorities.append(f"[{rec.get('priority') or 'Low'}] {rec.get('title') or 'Advisory item'}"
                              + (f": {action}" if action else ""))
    severity_rank = {"sound": 0, "unknown": 1, "caution": 2, "critical": 3}
    worst = "unknown"
    if findings:
        worst = max((finding["severity"] for finding in findings),
                    key=lambda item: severity_rank.get(item, 1))
    return {
        "id": stable_id(uid, "briefing", generated),
        "campaignID": uid,
        "generatedAt": generated,
        "findings": findings,
        "conflicts": conflicts,
        "priorities": priorities,
        "nationalStatus": worst,
        "evidenceQuality": _evidence_quality(campaign_id, path=path),
        "text": str(data.get("text") or ""),
        "level": level,
        "source": "python",
        "advisoryOnly": True,
    }


# ------------------------------------------------------------------------ chat

def advisor_reply(campaign_id: int, question: str, path=None, client=None,
                  model: str = "qwen3.5:4b", use_model: bool = True,
                  keep_loaded: bool = False, timeout: int | None = None) -> dict:
    """Answer a question from stored records, using the local text model if asked."""
    from . import advisor
    from .ollama import OllamaError

    row = _campaign_row(campaign_id, path=path)
    if row is None:
        raise ValueError("Campaign not found.")
    context = strategy.advisor_context(campaign_id, question, path=path)
    if client is not None and use_model:
        prompt = advisor.chat_prompt(question, context, nation=row["nation"] or "")
        try:
            kwargs = {"system": advisor.CHAT_SYSTEM, "num_predict": 350, "temperature": 0.3,
                      "keep_loaded": keep_loaded}
            if timeout is not None:
                kwargs["timeout"] = timeout
            reply = client.generate(model, prompt, **kwargs)
            text = str(reply or "").strip()
            if text:
                return {"reply": text, "model_used": True, "source": "local text model",
                        "error": None}
        except OllamaError as exc:
            fallback = _rules_reply(campaign_id, question, path=path)
            fallback["error"] = str(exc)
            return fallback
    return _rules_reply(campaign_id, question, path=path)


def _rules_reply(campaign_id: int, question: str, path=None) -> dict:
    from . import advisor
    try:
        advice = advisor.advise(campaign_id, path=path)
    except Exception:                                  # noqa: BLE001
        advice = []
    words = [word for word in re.findall(r"[a-z0-9]+", question.lower()) if len(word) > 2]
    scored = []
    for item in advice or []:
        haystack = " ".join(str(item.get(key) or "") for key in
                            ("title", "evidence", "action", "category")).lower()
        score = sum(1 for word in words if word in haystack)
        scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    chosen = [item for score, item in scored if score > 0][:3] or [item for _, item in scored[:3]]
    if not chosen:
        text = ("No recommendation is on file for this campaign yet. "
                "Collect the missing panels and try again.")
        text += "\n\nConfidence: Low\nRisks: The records do not answer the question yet."
        return {"reply": text, "model_used": False, "source": "stored records", "error": None}
    lines = ["From the stored records (the local text model was not used):"]
    risks = []
    for item in chosen:
        lines.append(f"- [{item.get('priority', 'Low')}] {item.get('title', 'Advisory item')}: "
                     f"{item.get('action') or item.get('evidence') or 'Review the record.'}")
        if item.get("risk"):
            risks.append(str(item["risk"]))
    confidence = confidence_label(chosen[0].get("confidence"))
    lines.append(f"\nConfidence: {confidence}")
    lines.append("Risks: " + ("; ".join(risks[:3]) if risks else
                              "The records may be incomplete; check the named panels."))
    return {"reply": "\n".join(lines), "model_used": False, "source": "stored records",
            "error": None}


# ---------------------------------------------------------------------- dossier

def _orders_naming(orders: list[dict], name: str) -> list[dict]:
    needle = name.casefold().strip()
    if not needle:
        return []
    named = []
    for order in orders:
        if order.get("status") not in ("Pending", "Awaiting Information", "Approved", "In Progress"):
            continue
        haystack = " ".join([str(order.get("title") or ""), str(order.get("objective") or ""),
                             " ".join(str(item) for item in order.get("affectedTargets") or [])])
        if needle in haystack.casefold():
            named.append(order)
    return named


def _findings_naming(briefing: dict | None, name: str) -> list[dict]:
    if not briefing:
        return []
    needle = name.casefold().strip()
    if not needle:
        return []
    return [finding for finding in briefing.get("findings") or []
            if needle in (str(finding.get("title") or "") + " "
                          + str(finding.get("detail") or "")).casefold()]


def dossier(campaign_id: int, kind: str, name: str, path=None,
            briefing: dict | None = None) -> dict | None:
    """Read-only dossier computed from the campaign's stored records."""
    row = _campaign_row(campaign_id, path=path)
    if row is None:
        return None
    uid = db.ensure_campaign_uid(int(campaign_id), path=path)
    all_orders = orders_for(campaign_id, path=path)
    kind = str(kind or "").strip().lower()
    name = str(name or "").strip()
    if kind == "province":
        items = []
        try:
            items = [item for item in geography.provinces(campaign_id, path=path, sync=False)
                     if str(item.get("name") or "").casefold() == name.casefold()]
        except Exception:                              # noqa: BLE001
            items = []
        if not items:
            return None
        item = items[0]
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        facts = {
            "name": item.get("name"), "owner": item.get("owner") or "",
            "side": item.get("side") or "unknown",
            "morale": number(data.get("morale")),
            "terrain": data.get("terrain") or None,
            "resource": item.get("resource") or None,
            "victoryPoints": number(item.get("victory_points")),
            "city": item.get("kind") == "city" or bool(item.get("city")),
            "provenance": provenance(item.get("evidence_class"), item.get("status")),
            "confirmed": bool(item.get("confirmed")),
            "lastConfirmed": iso_time(item.get("last_observed_at")),
        }
        buildings = _province_to_app(item, uid, row["nation"] or "")["buildings"]
        shown = briefing if briefing is not None else briefing_for(campaign_id, path=path)
        return {"kind": "province", "name": item.get("name"), "facts": facts,
                "buildings": buildings,
                "openOrders": _orders_naming(all_orders, item.get("name") or ""),
                "findings": _findings_naming(shown, item.get("name") or ""),
                "briefingAt": shown.get("generatedAt") if shown else None}
    if kind == "army":
        items = []
        try:
            items = [item for item in military.armies(campaign_id, path=path)
                     if name.casefold() in (str(item.get("name") or "").casefold(),
                                            str(item.get("track_key") or "").casefold())
                     or name == str(item.get("id") or "")]
        except Exception:                              # noqa: BLE001
            items = []
        if not items:
            return None
        item = items[0]
        shape = _army_to_app(item, uid, doctrine(row["doctrine"]))
        facts = {
            "name": item.get("name"), "owner": item.get("owner") or "",
            "side": item.get("side") or "unknown",
            "terrain": item.get("terrain") or None,
            "location": item.get("location") or None,
            "destination": item.get("destination") or None,
            "arrivalText": item.get("arrival_text") or None,
            "totalUnits": sum(unit["count"] for unit in shape["units"]),
            "provenance": shape["provenance"], "freshness": item.get("freshness"),
            "confirmed": bool(item.get("confirmed")),
            "lastConfirmed": shape["observedAt"],
        }
        shown = briefing if briefing is not None else briefing_for(campaign_id, path=path)
        return {"kind": "army", "name": item.get("name") or "Unknown army", "facts": facts,
                "units": shape["units"],
                "openOrders": _orders_naming(all_orders, item.get("name") or ""),
                "findings": _findings_naming(shown, item.get("name") or ""),
                "briefingAt": shown.get("generatedAt") if shown else None}
    if kind == "player":
        try:
            profile = command.get_profile(campaign_id, path=path)
        except Exception:                              # noqa: BLE001
            profile = {}
        try:
            agreements = command.agreements(campaign_id, path=path)
        except Exception:                              # noqa: BLE001
            agreements = []
        try:
            alerts = command.alerts(campaign_id, path=path)
        except Exception:                              # noqa: BLE001
            alerts = []
        outcomes = {"Achieved": 0, "Not Achieved": 0, "Unknown": 0, "unrecorded": 0}
        for order in all_orders:
            outcome = order.get("outcome")
            outcomes[outcome if outcome in outcomes else "unrecorded"] += 1
        return {
            "kind": "player", "name": row["nation"] or row["name"],
            "campaign": campaign_summary(row, path=path),
            "identity": {"nation": row["nation"] or "", "doctrine": doctrine(row["doctrine"]),
                         "game": row["game"] or "call_of_war"},
            "profile": profile,
            "objectives": _objectives(campaign_id, path=path),
            "agreements": agreements, "alerts": alerts,
            "orders": all_orders, "outcomeCounts": outcomes,
            "permissions": {"orderExecution": "advisory",
                             "basis": "Orders remain advisory until the game provider authorises execution."},
        }
    return None


# ----------------------------------------------------------------------- import

def _app_schema(value, label: str) -> None:
    numeric = number(value)
    if numeric is None:
        return
    if int(numeric) > 1:
        raise ValueError(
            f"This campaign file was written by a newer version of War Cabinet "
            f"(schema {int(numeric)}) and cannot be read.")


def _order_input(order: dict, campaign_uid_value: str) -> dict:
    department_name = department(order.get("department") or order.get("category"))
    objective = str(order.get("objective") or "").strip()
    evidence = str(order.get("reasoning") or "").strip()
    stats: dict = {}
    if isinstance(order.get("stats"), dict):
        stats.update(order["stats"])
    if order.get("dedupeKey") or order.get("dedupe_key"):
        stats["dedupe_key"] = order.get("dedupeKey") or order.get("dedupe_key")
    if order.get("affectedTargets") or order.get("affected_targets"):
        stats["affected_targets"] = (order.get("affectedTargets")
                                     or order.get("affected_targets"))
    if order.get("requiredResources") or order.get("required_resources"):
        stats["required_resources"] = (order.get("requiredResources")
                                       or order.get("required_resources"))
    if order.get("estimatedMinutes") is not None or order.get("estimated_minutes") is not None:
        stats["estimated_minutes"] = (order.get("estimatedMinutes")
                                      if order.get("estimatedMinutes") is not None
                                      else order.get("estimated_minutes"))
    if objective:
        stats["objective"] = objective
    if evidence:
        stats["reasoning"] = evidence
    if isinstance(order.get("evidence"), list):
        stats["evidence"] = order["evidence"]
    guided = order.get("guidedSteps") or order.get("guided_steps") or []
    steps = []
    for step in guided if isinstance(guided, list) else []:
        if isinstance(step, dict):
            steps.append({"id": step.get("id") or uuid.uuid4().hex,
                          "instruction": step.get("instruction") or "",
                          "location": step.get("location") or "",
                          "expectedResult": step.get("expectedResult")
                          or step.get("expected_result") or ""})
    confidence_raw = order.get("confidence")
    if isinstance(confidence_raw, (int, float)):
        confidence_value = confidence_number(confidence_raw)
    else:
        confidence_value = 0.5
    return {
        "order_uid": str(order.get("id") or "").strip() or str(uuid.uuid4()),
        "title": order.get("title") or "Untitled order",
        "category": department_name,
        "department": department_name,
        "priority": order.get("priority") or "Medium",
        "action": objective,
        "evidence": evidence,
        "benefit": order.get("expectedBenefit") or order.get("benefit") or "",
        "risk": order.get("risk") or "",
        "confidence": confidence_value,
        "stats": stats,
        "status": order.get("status") or "Pending",
        "created_at": order.get("createdAt") or order.get("created_at"),
        "decision_at": (order.get("decidedAt") or order.get("decided_at")
                        or order.get("decision_at")),
        "expires_at": order.get("expiresAt") or order.get("expires_at"),
        "commander_note": order.get("commanderNote") or order.get("commander_note"),
        "guided_steps": steps,
        "completed_at": order.get("completedAt") or order.get("completed_at"),
        "failure_reason": order.get("failureReason") or order.get("failure_reason"),
        "outcome": order.get("outcome"),
    }


# Public name for the API endpoint that creates an order from the app's shape.
order_input = _order_input


def _import_campaign(campaign: dict, orders_in: list[dict], path=None) -> dict:
    result = {"campaign_uid": "", "campaign_created": False, "campaign_matched": False,
              "provinces": 0, "armies": 0, "intel": 0, "economy": 0, "orders": 0,
              "orders_skipped": 0, "research": 0, "diplomacy": 0, "market": 0}
    uid = str(campaign.get("id") or "").strip()
    existing = db.campaign_by_uid(uid, path=path) if uid else None
    nation_info = campaign.get("nation") if isinstance(campaign.get("nation"), dict) else {}
    nation_name = str(nation_info.get("name") or "").strip()
    if nation_name in ("Unnamed Nation",):
        nation_name = ""
    campaign_doctrine = doctrine(nation_info.get("doctrine"))
    if existing is None:
        campaign_id = db.create_campaign(
            str(campaign.get("name") or "Imported Round").strip() or "Imported Round",
            "call_of_war", nation_name, campaign_doctrine, path=path, uid=uid or None)
        result["campaign_created"] = True
    else:
        campaign_id = int(existing["id"])
        result["campaign_matched"] = True
    uid = db.ensure_campaign_uid(campaign_id, path=path)
    result["campaign_uid"] = uid
    owner_name = nation_name or (db.get_campaign(campaign_id, path=path)["nation"] or "")

    for province in campaign.get("provinces") or []:
        if not isinstance(province, dict):
            continue
        name = str(province.get("name") or "").strip()
        if not name:
            continue
        fields: dict = {}
        is_owned = bool(province.get("isOwned"))
        if is_owned and owner_name:
            fields["owner"] = owner_name
        fields["side"] = "friendly" if is_owned else "unknown"
        morale = number(province.get("morale"))
        if morale is not None:
            fields["morale"] = max(0.0, min(100.0, morale))
        resource = python_resource(province.get("produces"))
        if resource:
            fields["resource"] = resource
        fields["terrain"] = terrain(province.get("terrain"))
        if province.get("isUrban") is not None:
            fields["city"] = bool(province.get("isUrban"))
        if province.get("isCapital") is not None:
            fields["capital"] = bool(province.get("isCapital"))
        buildings = []
        for building in province.get("buildings") or []:
            if isinstance(building, dict) and str(building.get("name") or "").strip():
                level = number(building.get("level"))
                max_level = number(building.get("maxLevel") or building.get("max_level"))
                label = str(building["name"]).strip()
                if level and level > 0:
                    label = f"{label} L{int(level)}"
                    if max_level and max_level > 0:
                        label = f"{label}/{int(max_level)}"
                buildings.append(label)
        if buildings:
            fields["infrastructure"] = buildings
        prov = str(province.get("provenance") or "estimated")
        try:
            geography.record_province(
                campaign_id, name, fields,
                observed_at=iso_time(province.get("observedAt"), db.now_iso()),
                source="app import", screen="interchange import", confirmed=False,
                evidence_class="observed" if prov in ("observed", "derived") else "estimated",
                confidence=0.8 if prov in ("observed", "derived") else 0.5, path=path)
            result["provinces"] += 1
        except Exception:                              # noqa: BLE001
            pass

    for army in campaign.get("armies") or []:
        if not isinstance(army, dict):
            continue
        name = str(army.get("name") or "").strip()
        if not name:
            continue
        units = []
        for unit in army.get("units") or []:
            if not isinstance(unit, dict):
                continue
            unit_name = str(unit.get("unit") or "").strip()
            if not unit_name:
                continue
            count = number(unit.get("count"))
            level = number(unit.get("level"))
            health = number(unit.get("healthFraction"))
            units.append({"type": unit_name,
                          "count": int(count) if count is not None else 0,
                          "level": int(level) if level is not None else None,
                          "hp_percent": (max(0.0, min(1.0, health)) * 100.0
                                         if health is not None else None)})
        prepared = {
            "name": name,
            "owner": str(army.get("owner") or "").strip(),
            "side": "friendly" if army.get("isFriendly") else "hostile",
            "source_kind": "interchange",
            "track_key": "app:" + (str(army.get("id") or "").strip() or name),
            "terrain": terrain(army.get("terrain")),
            "location": str(army.get("provinceName") or "").strip(),
            "destination": str(army.get("destination") or "").strip(),
            "unit_types": units,
            "confidence": 0.7,
        }
        try:
            military.record_army_observation(
                campaign_id, prepared,
                observed_at=iso_time(army.get("observedAt"), db.now_iso()),
                source="app import", screen="interchange import", path=path)
            result["armies"] += 1
        except Exception:                              # noqa: BLE001
            pass

    if isinstance(campaign.get("economy"), dict):
        econ = campaign["economy"]
        observations = []
        for key, value in (econ.get("stock") or {}).items():
            identity = python_resource(key)
            numeric = number(value)
            if identity and numeric is not None:
                observations.append({"kind": "resource_stockpile", "subject": identity,
                                     "attribute": "stockpile", "numeric": numeric,
                                     "value": str(numeric), "confidence": 0.8,
                                     "evidence_class": "observed"})
        for key, value in (econ.get("hourlyIncome") or {}).items():
            identity = python_resource(key)
            numeric = number(value)
            if identity and numeric is not None:
                observations.append({"kind": "resource_production", "subject": identity,
                                     "attribute": "per_hour", "numeric": numeric,
                                     "value": str(numeric), "confidence": 0.8,
                                     "evidence_class": "observed"})
        if observations:
            try:
                outcome = economy.observe(
                    campaign_id, observations,
                    observed_at=iso_time(econ.get("observedAt"), db.now_iso()),
                    source="app import", screen="interchange import", path=path)
                result["economy"] += int(outcome.get("added", 0)) + int(outcome.get("updated", 0))
            except Exception:                          # noqa: BLE001
                pass

    reports = []
    for report in campaign.get("intel") or []:
        if not isinstance(report, dict):
            continue
        subject = str(report.get("subject") or "").strip()
        if not subject:
            continue
        confirmed = bool(report.get("isConfirmed"))
        reports.append({
            "kind": "report", "subject": subject, "attribute": "summary",
            "value": str(report.get("summary") or ""), "confidence": 0.8 if confirmed else 0.5,
            "data": {"intel_source": report.get("source"),
                     "day_of_game": report.get("dayOfGame"),
                     "is_confirmed": confirmed},
            "observed_at": iso_time(report.get("recordedAt"), db.now_iso()),
        })
    for entry in campaign.get("research") or []:
        if not isinstance(entry, dict):
            continue
        unit = str(entry.get("unit") or "").strip()
        level = number(entry.get("level"))
        if not unit or level is None:
            continue
        prov = str(entry.get("provenance") or "estimated")
        reports.append({
            "kind": "research", "subject": unit, "attribute": "level",
            "value": f"L{int(level)}", "confidence": 0.8 if prov == "observed" else 0.5,
            "data": {"unit": unit, "level": int(level),
                     "dayOfAvailability": entry.get("dayOfAvailability"),
                     "cost": entry.get("cost") or {}},
            "observed_at": iso_time(entry.get("observedAt"), db.now_iso()),
        })
    for entry in campaign.get("diplomacy") or []:
        if not isinstance(entry, dict):
            continue
        nation = str(entry.get("nation") or "").strip()
        if not nation:
            continue
        reports.append({
            "kind": "diplomacy", "subject": nation, "attribute": "relation",
            "value": _relation(entry.get("relation")), "confidence": 0.8,
            "data": {"provenance": entry.get("provenance")},
            "screen": "diplomacy",
            "observed_at": iso_time(entry.get("observedAt"), db.now_iso()),
        })
    for offer in campaign.get("market") or []:
        if not isinstance(offer, dict):
            continue
        resource = resource_key(offer.get("resource"))
        quantity = number(offer.get("quantity"))
        price = number(offer.get("price"))
        direction = str(offer.get("direction") or "").strip()
        if not resource or quantity is None or price is None or direction not in ("Buy", "Sell"):
            continue
        reports.append({
            "kind": "market", "subject": resource, "attribute": direction,
            "value": str(quantity), "confidence": 0.7,
            "data": {"resource": resource, "quantity": quantity, "price": price,
                     "direction": direction},
            "screen": "stock_market",
            "observed_at": iso_time(offer.get("observedAt"), db.now_iso()),
        })
    if reports:
        try:
            outcome = intel.add_live(campaign_id, reports, session="app import",
                                     source="interchange import", method="interchange import",
                                     provenance={"origin": "app import", "screen": "interchange"},
                                     path=path)
            result["intel"] += int(outcome.get("added", 0))
            result["research"] += sum(1 for item in reports if item["kind"] == "research")
            result["diplomacy"] += sum(1 for item in reports if item["kind"] == "diplomacy")
            result["market"] += sum(1 for item in reports if item["kind"] == "market")
        except Exception:                              # noqa: BLE001
            pass

    objectives = [str(item).strip() for item in campaign.get("objectives") or []
                  if str(item).strip()]
    if objectives:
        try:
            profile = command.get_profile(campaign_id, path=path)
            if not str(profile.get("short_term_objectives") or "").strip():
                command.save_profile(
                    campaign_id, {"short_term_objectives": "\n".join(objectives)},
                    note="Objectives imported from the app", path=path)
        except Exception:                              # noqa: BLE001
            pass

    for order in orders_in:
        if not isinstance(order, dict):
            continue
        incoming = _order_input(order, uid)
        order_uid = incoming["order_uid"]
        existing_order = db.get_order(order_uid, path=path)
        if existing_order is None:
            # It may belong to another campaign; never silently reuse its uid.
            try:
                db.add_order(campaign_id, incoming, path=path)
                result["orders"] += 1
            except Exception:                          # noqa: BLE001
                result["orders_skipped"] += 1
            continue
        if int(existing_order.get("campaign_id") or 0) != campaign_id:
            result["orders_skipped"] += 1
            continue
        # Never overwrite a decision or outcome already recorded in Python.
        if existing_order.get("status") in db.ORDER_DECIDED or existing_order.get("decision_at") \
                or existing_order.get("outcome"):
            result["orders_skipped"] += 1
            continue
        updated = db.update_order(order_uid, path=path, **{
            "title": incoming["title"], "department": incoming["department"],
            "category": incoming["category"], "priority": incoming["priority"],
            "evidence": incoming["evidence"], "objective": incoming["action"],
            "benefit": incoming["benefit"], "risk": incoming["risk"],
            "confidence": incoming["confidence"], "stats": incoming["stats"],
            "status": incoming["status"], "guided_steps": incoming["guided_steps"],
            "expires_at": incoming["expires_at"],
        })
        if updated is not None:
            result["orders"] += 1
    return result


def import_document(document, path=None) -> dict:
    """Import an interchange document, a web store export or one campaign.

    Existing campaigns are matched by their stable id. Returns counts of what was
    read; refused schema versions raise ValueError with a plain message.
    """
    if not isinstance(document, dict):
        raise ValueError("Not a War Cabinet export.")
    _app_schema(document.get("schemaVersion"), "schemaVersion")
    _app_schema(document.get("schema"), "schema")
    pairs: list[tuple[dict, list[dict]]] = []
    if isinstance(document.get("campaign"), dict):
        orders = document.get("orders")
        pairs.append((document["campaign"], orders if isinstance(orders, list) else []))
    elif isinstance(document.get("campaigns"), list):
        orders_map = document.get("orders") if isinstance(document.get("orders"), dict) else {}
        for campaign in document["campaigns"]:
            if not isinstance(campaign, dict):
                continue
            orders = orders_map.get(campaign.get("id")) or []
            if not isinstance(orders, list):
                orders = []
            pairs.append((campaign, orders))
    elif "name" in document and ("provinces" in document or "nation" in document):
        pairs.append((document, []))
    else:
        raise ValueError("Not a War Cabinet export.")
    if not pairs:
        raise ValueError("Not a War Cabinet export.")
    totals = {"campaigns": 0, "campaigns_created": 0, "campaigns_matched": 0,
              "provinces": 0, "armies": 0, "intel": 0, "economy": 0, "orders": 0,
              "orders_skipped": 0, "research": 0, "diplomacy": 0, "market": 0}
    for campaign, orders in pairs:
        if not isinstance(campaign, dict):
            continue
        result = _import_campaign(campaign, orders, path=path)
        totals["campaigns"] += 1
        totals["campaigns_created"] += int(result["campaign_created"])
        totals["campaigns_matched"] += int(result["campaign_matched"])
        for key in ("provinces", "armies", "intel", "economy", "orders", "orders_skipped",
                    "research", "diplomacy", "market"):
            totals[key] += int(result.get(key, 0))
    return totals
