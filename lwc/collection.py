"""Collect All Intelligence: a passive, guided collection checklist.

The player opens the panels; LiveRecon reads what is visible. This module never
clicks, types, scrolls or reads game memory. It reports which of the fifteen
intelligence groups are current, which are missing or stale, what to open next,
and whether a persisted collection session is collecting, paused, complete or
cancelled. A session survives a backend restart and comes back paused so the
player decides when to continue.

Nothing here invents a value: a group is current only when campaign memory has a
fresh record of the required kind. Unknown values stay missing.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from . import command, db, economy, geography, intel, military

# The complete collection, in the order the player is guided through it.
REQUIREMENTS = (
    {"key": "clock", "title": "Campaign identity & game day",
     "panel": "Game window (top bar)", "fresh_hours": 24,
     "guidance": "Keep Call of War in view with the top bar shown. LiveRecon reads the game day and speed automatically; if OCR cannot read it, enter them in Continuous Operations."},
    {"key": "national_status", "title": "National status",
     "panel": "Command", "fresh_hours": 24,
     "guidance": "Keep intelligence current. The event-driven Cabinet produces National Status automatically; Deep Cabinet Analysis refreshes the full briefing."},
    {"key": "resources", "title": "Resources & hourly production",
     "panel": "Resource Overview", "fresh_hours": 6,
     "guidance": "Open Resource Overview and keep stockpiles, production and consumption visible until the figures are read."},
    {"key": "province_admin", "title": "Province Administration",
     "panel": "Province Administration", "fresh_hours": 24,
     "guidance": "Open Province Administration and keep the province table and Build Queue visible; scroll slowly through the rows."},
    {"key": "territory", "title": "Territory ownership",
     "panel": "Province Administration / Strategic Map", "fresh_hours": 72,
     "guidance": "Open Province Administration for your provinces, or a province panel on the Strategic Map, so ownership is visible."},
    {"key": "army_lists", "title": "Army lists",
     "panel": "Army Information (ARMIES list)", "fresh_hours": 12,
     "guidance": "Open Army Information and keep the ARMIES list visible; scroll through your formations."},
    {"key": "army_composition", "title": "Army composition",
     "panel": "Army Information (Army Information detail)", "fresh_hours": 12,
     "guidance": "Open each formation from the ARMIES list so its unit rows, counts and levels are visible."},
    {"key": "queues", "title": "Construction & production queues",
     "panel": "Construction / Military Production", "fresh_hours": 12,
     "guidance": "Open Construction (or Province Administration → Build Queue) and Military Production; keep progress and remaining time visible."},
    {"key": "research", "title": "Research & technology",
     "panel": "Research", "fresh_hours": 24,
     "guidance": "Open Research and keep the current technology and progress visible."},
    {"key": "diplomacy", "title": "Diplomacy & coalitions",
     "panel": "Diplomacy / Coalition", "fresh_hours": 24,
     "guidance": "Open Diplomacy and Coalition; keep nation relations and coalition members visible."},
    {"key": "player_profile", "title": "Player profile & objectives",
     "panel": "Command → Standing Objectives", "fresh_hours": 24 * 30,
     "guidance": "Open Command → Standing Objectives and record the desired finish and priorities that every ministry reads."},
    {"key": "espionage", "title": "Espionage reports",
     "panel": "Espionage Reports", "fresh_hours": 72,
     "guidance": "Open Espionage Reports and scroll slowly through the visible intelligence reports."},
    {"key": "battle_reports", "title": "Battle reports",
     "panel": "Combat Reports", "fresh_hours": 72,
     "guidance": "Open Combat Reports (or the battle reports list) and keep the visible outcome and losses on screen."},
    {"key": "victory_points", "title": "Victory points & standings",
     "panel": "Victory Points and Rankings", "fresh_hours": 24,
     "guidance": "Open Victory Points and Rankings and keep the standings and points visible."},
    {"key": "strategic_geography", "title": "Strategic geography",
     "panel": "Strategic Map", "fresh_hours": 72,
     "guidance": "Open the Strategic Map with several province labels visible, then pan or zoom only slightly so relative positions are learned."},
)

REQUIREMENT_BY_KEY = {item["key"]: item for item in REQUIREMENTS}
ALL_KEYS = tuple(item["key"] for item in REQUIREMENTS)
SESSION_PREFIX = "collection_session:"
SECONDS_PER_REQUIREMENT = 18


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _parse_time(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _age_hours(value, now: datetime | None = None) -> float | None:
    stamp = _parse_time(value)
    if stamp is None:
        return None
    moment = now or _now_dt()
    return max(0.0, (moment - stamp).total_seconds() / 3600.0)


def _fresh(value, hours: int, now: datetime) -> bool:
    age = _age_hours(value, now)
    return age is not None and age <= max(0, int(hours))


def _status_for(times: list, hours: int, now: datetime) -> str:
    stamps = [value for value in times if value]
    if not stamps:
        return "missing"
    if any(_fresh(value, hours, now) for value in stamps):
        return "current"
    return "stale"


def _summary_for(status: str, fresh_count: int, observed_count: int,
                 missing: list[str]) -> str:
    if status == "current":
        return f"{fresh_count} fresh record(s)" if fresh_count else "Confirmed in campaign memory"
    if status == "partial":
        return f"{fresh_count} fresh of {observed_count} record(s)"
    if status == "stale":
        return f"{observed_count} record(s), none fresh in the last window"
    return ", ".join(missing[:3]) if missing else "No record yet"


def _requirement(row: dict, status: str, *, summary: str = "", missing: list[str] | None = None,
                 observed: int = 0, fresh: int = 0, last: str | None = None) -> dict:
    complete = status == "current"
    missing_list = list(missing or [])
    if status != "current" and not missing_list:
        missing_list = [row["title"]]
    return {
        "key": row["key"],
        "title": row["title"],
        "panel": row["panel"],
        "guidance": row["guidance"],
        "freshHours": int(row["fresh_hours"]),
        "status": status,
        "complete": complete,
        "formalStatus": "current" if complete else ("stale" if status == "stale" else "missing"),
        "summary": summary or _summary_for(status, fresh, observed, missing_list),
        "missing": missing_list,
        "observedCount": int(observed),
        "freshCount": int(fresh),
        "lastObservedAt": last,
    }


def _records_by_kind(rows: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(str(row.get("kind") or ""), []).append(row)
    return groups


def _money_group(rows: list[dict], key: str, label: str, hours: int,
                 now: datetime) -> dict:
    times = [row.get("observed_at") or row.get("last_observed_at") for row in rows]
    fresh = sum(1 for row in rows if _fresh(
        row.get("observed_at") or row.get("last_observed_at"), hours, now))
    status = _status_for(times, hours, now)
    return {"key": key, "label": label, "status": status, "fresh": fresh,
            "observed": len(rows), "last": max((str(value) for value in times if value),
                                               default=None),
            "missing": [] if status == "current" else [label]}


def _evaluate(campaign_id: int, path=None, briefing=None, cycle=None,
              now: datetime | None = None) -> dict:
    moment = now or _now_dt()
    clock = _safe(lambda: db.campaign_clock(campaign_id, path=path), {}) or {}
    campaign_row = _safe(lambda: db.get_campaign(campaign_id, path=path), None)
    try:
        rows = intel.records(campaign_id, include_stale=False, limit=5000, path=path)
    except Exception:                                  # noqa: BLE001
        rows = []
    by_kind = _records_by_kind(rows)
    try:
        logs = intel.screen_log(campaign_id, limit=30, path=path)
    except Exception:                                  # noqa: BLE001
        logs = []
    last_log = logs[0].get("observed_at") if logs else None
    last_record = max((str(row.get("observed_at") or "") for row in rows), default="") or None
    last_observation = max((value for value in (last_log, last_record) if value), default=None)
    provinces = _safe(lambda: geography.provinces(campaign_id, path=path, sync=False), []) or []
    armies = _safe(lambda: military.armies(campaign_id, path=path), []) or []
    relations = _safe(lambda: geography.relations(campaign_id, path=path), []) or []
    profile = _safe(lambda: command.get_profile(campaign_id, path=path), {}) or {}

    results: dict[str, dict] = {}
    hours = REQUIREMENT_BY_KEY["clock"]["fresh_hours"]
    day_ok = isinstance(clock.get("gameDay"), int) and clock.get("gameDay") >= 1
    clock_status = "missing"
    if day_ok:
        clock_status = "current" if _fresh(last_observation or clock.get("observedFrom"),
                                           hours, moment) else "stale"
    missing = []
    if not campaign_row:
        missing.append("campaign record")
    if not day_ok:
        missing.append("game day")
    if clock_status != "current" and day_ok:
        missing.append("a fresh observation")
    results["clock"] = _requirement(
        REQUIREMENT_BY_KEY["clock"], clock_status,
        summary=(f"Day {clock.get('gameDay')} · speed {clock.get('gameSpeed') or 'not recorded'}"
                 if day_ok else "The game day has not been read yet"),
        missing=missing, observed=1 if day_ok else 0, fresh=1 if clock_status == "current" else 0,
        last=last_observation or clock.get("observedFrom"))

    report = cycle if isinstance(cycle, dict) else None
    report_at = report.get("createdAt") if report else None
    if report is None:
        stored = _safe(lambda: db.last_operation_report(campaign_id, path=path), None) or {}
        report = stored.get("payload") if isinstance(stored.get("payload"), dict) else {}
        report_at = stored.get("created_at")
    chief = report.get("chief") if isinstance(report.get("chief"), dict) else {}
    chief_summary = str(chief.get("summary") or "").strip()
    declared = bool(report) and bool(chief_summary or report.get("reportVersion"))
    if declared:
        status = "current" if _fresh(report_at, hours, moment) else "stale"
    else:
        status = "missing"
    results["national_status"] = _requirement(
        REQUIREMENT_BY_KEY["national_status"], status,
        summary=(chief_summary[:180] if chief_summary else
                 ("Ministry report on file" if declared else "No ministry pass on file")),
        missing=[] if status == "current" else ["a fresh ministry pass"],
        observed=1 if declared else 0, fresh=1 if status == "current" else 0, last=report_at)

    coverage = _safe(lambda: economy.coverage(campaign_id, path=path), {}) or {}
    groups = {item.get("key"): item for item in coverage.get("groups") or []
              if isinstance(item, dict)}
    economic_keys = ("resource_stockpile", "production", "consumption", "manpower")
    economic = [groups.get(key) or {"key": key, "label": key, "status": "missing",
                                    "missing_fields": []}
                for key in economic_keys]
    fresh_groups = [item for item in economic if item.get("status") in ("collected", "partial")]
    if all(item.get("status") == "collected" for item in economic):
        status = "current"
    elif fresh_groups:
        status = "partial"
    elif any(item.get("status") == "outdated" for item in economic):
        status = "stale"
    else:
        status = "missing"
    missing = []
    for item in economic:
        if item.get("status") != "collected":
            missing.extend(item.get("missing_fields") or [item.get("label") or item.get("key")])
    results["resources"] = _requirement(
        REQUIREMENT_BY_KEY["resources"], status,
        missing=sorted(set(str(item) for item in missing if item)),
        observed=sum(int(item.get("count") or 0) for item in economic if item.get("count")),
        fresh=sum(int(item.get("fresh_count") or 0) for item in economic),
        last=max((str(item.get("last_observed_at")) for item in economic
                  if item.get("last_observed_at")), default=None))

    # Province Administration: rows read from that panel or fresh geographic rows
    # that came from the panel.
    province_rows = [row for row in rows if row.get("screen") == "province_admin"]
    province_times = [row.get("observed_at") for row in province_rows]
    fresh_province_rows = [row for row in province_rows
                           if _fresh(row.get("observed_at"), hours, moment)]
    province_geo = []
    for item in provinces:
        if not _fresh(item.get("last_observed_at"), hours, moment):
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if (data.get("morale") is not None or item.get("infrastructure")
                or item.get("production")):
            province_geo.append(item)
    if fresh_province_rows or province_geo:
        status = "current"
    elif province_rows:
        status = "stale"
    else:
        status = "missing"
    results["province_admin"] = _requirement(
        REQUIREMENT_BY_KEY["province_admin"], status,
        missing=[] if status == "current" else ["Province Administration rows"],
        observed=len(province_rows), fresh=len(fresh_province_rows),
        last=max(province_times, default=None))

    owned = [item for item in provinces if str(item.get("owner") or "").strip()]
    owned_times = [item.get("last_observed_at") or item.get("updated_at") for item in owned]
    fresh_owned = [item for item in owned if _fresh(
        item.get("last_observed_at") or item.get("updated_at"), hours, moment)]
    if fresh_owned:
        status = "current"
    elif owned:
        status = "stale"
    else:
        status = "missing"
    results["territory"] = _requirement(
        REQUIREMENT_BY_KEY["territory"], status,
        missing=[] if status == "current" else ["province ownership"],
        observed=len(owned), fresh=len(fresh_owned), last=max(owned_times, default=None))

    fresh_armies = [item for item in armies if item.get("freshness") == "current"]
    if fresh_armies:
        status = "current"
    elif armies:
        status = "stale"
    else:
        status = "missing"
    results["army_lists"] = _requirement(
        REQUIREMENT_BY_KEY["army_lists"], status,
        missing=[] if status == "current" else ["Army Information list"],
        observed=len(armies), fresh=len(fresh_armies),
        last=max((str(item.get("last_seen_at") or "") for item in armies), default=None))

    detailed = [item for item in armies if item.get("unit_types")
                and item.get("detailed")]
    fresh_detailed = [item for item in detailed if item.get("freshness") == "current"]
    partial_detailed = [item for item in armies if item.get("unit_types")
                        and item.get("freshness") == "current"]
    if fresh_detailed:
        status = "current"
    elif partial_detailed:
        status = "partial"
    elif armies:
        status = "stale" if any(item.get("unit_types") for item in armies) else "missing"
    else:
        status = "missing"
    results["army_composition"] = _requirement(
        REQUIREMENT_BY_KEY["army_composition"], status,
        missing=[] if status == "current" else ["unit composition for each formation"],
        observed=len(detailed), fresh=len(fresh_detailed),
        last=max((str(item.get("last_seen_at") or "") for item in detailed), default=None))

    queues = [groups.get("construction") or {}, groups.get("unit_production") or {}]
    if all(item.get("status") == "collected" for item in queues):
        status = "current"
    elif any(item.get("status") in ("collected", "partial") for item in queues):
        status = "partial"
    elif any(item.get("status") == "outdated" for item in queues):
        status = "stale"
    else:
        status = "missing"
    missing = []
    for item in queues:
        if item.get("status") != "collected":
            missing.extend(item.get("missing_fields") or [item.get("label") or "queue"])
    results["queues"] = _requirement(
        REQUIREMENT_BY_KEY["queues"], status,
        missing=sorted(set(str(item) for item in missing if item)),
        observed=sum(int(item.get("count") or 0) for item in queues if item.get("count")),
        fresh=sum(int(item.get("fresh_count") or 0) for item in queues),
        last=max((str(item.get("last_observed_at")) for item in queues
                  if item.get("last_observed_at")), default=None))

    research = groups.get("research") or {"status": "missing", "missing_fields": []}
    if research.get("status") == "collected":
        status = "current"
    elif research.get("status") == "outdated":
        status = "stale"
    elif research.get("status") == "partial":
        status = "partial"
    else:
        status = "missing"
    results["research"] = _requirement(
        REQUIREMENT_BY_KEY["research"], status,
        missing=[] if status == "current" else (
            research.get("missing_fields") or ["research progress"]),
        observed=int(research.get("count") or 0),
        fresh=int(research.get("fresh_count") or 0),
        last=research.get("last_observed_at"))

    diplomacy = by_kind.get("diplomacy", [])
    dip_times = [row.get("observed_at") for row in diplomacy]
    fresh_dip = [row for row in diplomacy if _fresh(row.get("observed_at"), hours, moment)]
    if fresh_dip:
        status = "current"
    elif diplomacy:
        status = "stale"
    else:
        status = "missing"
    results["diplomacy"] = _requirement(
        REQUIREMENT_BY_KEY["diplomacy"], status,
        missing=[] if status == "current" else ["diplomacy relations or coalition members"],
        observed=len(diplomacy), fresh=len(fresh_dip), last=max(dip_times, default=None))

    profile_fields = [key for key in command.PROFILE_FIELDS
                      if str(profile.get(key) or "").strip()]
    results["player_profile"] = _requirement(
        REQUIREMENT_BY_KEY["player_profile"], "current" if profile_fields else "missing",
        summary=(f"{len(profile_fields)} objective field(s) set" if profile_fields
                 else "No standing objectives on file"),
        missing=[] if profile_fields else ["standing objectives / player profile"],
        observed=len(profile_fields), fresh=len(profile_fields),
        last=profile.get("updated_at"))

    espionage = by_kind.get("espionage", []) + by_kind.get("spy", [])
    spy_times = [row.get("observed_at") for row in espionage]
    fresh_spy = [row for row in espionage if _fresh(row.get("observed_at"), hours, moment)]
    if fresh_spy:
        status = "current"
    elif espionage:
        status = "stale"
    else:
        status = "missing"
    results["espionage"] = _requirement(
        REQUIREMENT_BY_KEY["espionage"], status,
        missing=[] if status == "current" else ["Espionage Reports"],
        observed=len(espionage), fresh=len(fresh_spy), last=max(spy_times, default=None))

    battles = by_kind.get("battle", [])
    battle_times = [row.get("observed_at") for row in battles]
    fresh_battles = [row for row in battles if _fresh(row.get("observed_at"), hours, moment)]
    if fresh_battles:
        status = "current"
    elif battles:
        status = "stale"
    else:
        status = "missing"
    results["battle_reports"] = _requirement(
        REQUIREMENT_BY_KEY["battle_reports"], status,
        missing=[] if status == "current" else ["Combat Reports"],
        observed=len(battles), fresh=len(fresh_battles), last=max(battle_times, default=None))

    victory_rows = [row for row in by_kind.get("report", [])
                    if str(row.get("attribute") or "").lower() in
                    ("rank", "victory_points", "score")]
    victory_rows += [row for row in by_kind.get("province", [])
                     if str(row.get("attribute") or "").lower() in
                     ("victory_points", "victory points", "vp")]
    victory_times = [row.get("observed_at") for row in victory_rows]
    fresh_victory = [row for row in victory_rows
                     if _fresh(row.get("observed_at"), hours, moment)]
    geo_victory = [item for item in provinces if item.get("victory_points") is not None]
    fresh_geo_victory = [item for item in geo_victory if _fresh(
        item.get("last_observed_at") or item.get("updated_at"), hours, moment)]
    if fresh_victory or fresh_geo_victory:
        status = "current"
    elif victory_rows or geo_victory:
        status = "stale"
    else:
        status = "missing"
    results["victory_points"] = _requirement(
        REQUIREMENT_BY_KEY["victory_points"], status,
        missing=[] if status == "current" else ["Victory Points and Rankings"],
        observed=len(victory_rows) + len(geo_victory),
        fresh=len(fresh_victory) + len(fresh_geo_victory),
        last=max(victory_times, default=None))

    relation_times = [row.get("last_observed_at") for row in relations]
    fresh_relations = [row for row in relations
                       if _fresh(row.get("last_observed_at"), hours, moment)]
    if fresh_relations:
        status = "current"
    elif relations:
        status = "stale"
    elif provinces:
        status = "partial"
    else:
        status = "missing"
    results["strategic_geography"] = _requirement(
        REQUIREMENT_BY_KEY["strategic_geography"],
        status,
        summary=(f"{len(relations)} relative map relation(s)" if relations
                 else "Map labels on file, relative layout not learned yet"),
        missing=[] if status == "current" else ["relative map relations from several labels"],
        observed=len(relations), fresh=len(fresh_relations),
        last=max(relation_times, default=None))

    ordered = [results[key] for key in ALL_KEYS]
    return {
        "generatedAt": _iso(moment),
        "requirements": ordered,
        "byKey": results,
        "coverage": {
            "current": sum(1 for item in ordered if item["complete"]),
            "total": len(ordered),
        },
    }


def _safe(call, default):
    try:
        return call()
    except Exception:                                  # noqa: BLE001 - a gap is data
        return default


def evaluate(campaign_id: int, path=None, briefing=None, cycle=None,
             now: datetime | None = None) -> dict:
    """Evaluate every collection requirement from the authoritative campaign memory."""
    return _evaluate(campaign_id, path=path, briefing=briefing, cycle=cycle, now=now)


# ------------------------------------------------------------- session storage

def _empty_session(campaign_id: int) -> dict:
    return {"campaignId": int(campaign_id), "id": None, "mode": "full", "targets": [],
            "state": "idle", "startedAt": None, "updatedAt": None, "pausedAt": None,
            "completedAt": None, "cancelledAt": None, "recovered": False}


def load_session(campaign_id: int, path=None) -> dict:
    empty = _empty_session(campaign_id)
    raw = _safe(lambda: db.get_meta(f"{SESSION_PREFIX}{int(campaign_id)}", path=path), None)
    if not raw:
        return empty
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return empty
    if not isinstance(value, dict):
        return empty
    session = dict(empty)
    for key in empty:
        if key in value:
            session[key] = value[key]
    targets = session.get("targets")
    session["targets"] = [str(key) for key in targets or [] if str(key) in REQUIREMENT_BY_KEY]
    session["mode"] = "quick" if session.get("mode") == "quick" else "full"
    if session["state"] not in ("idle", "collecting", "paused", "complete", "cancelled"):
        session["state"] = "idle"
    session["recovered"] = bool(session.get("recovered"))
    return session


def save_session(campaign_id: int, session: dict, path=None) -> dict:
    value = {
        "campaignId": int(campaign_id), "id": session.get("id"),
        "mode": session.get("mode") or "full",
        "targets": [str(key) for key in session.get("targets") or []
                    if str(key) in REQUIREMENT_BY_KEY],
        "state": session.get("state") or "idle",
        "startedAt": session.get("startedAt"), "updatedAt": session.get("updatedAt"),
        "pausedAt": session.get("pausedAt"), "completedAt": session.get("completedAt"),
        "cancelledAt": session.get("cancelledAt"), "recovered": bool(session.get("recovered")),
    }
    db.set_meta(f"{SESSION_PREFIX}{int(campaign_id)}", json.dumps(value), path=path)
    return value


def _targets_for(session: dict, requirements: list[dict]) -> list[str]:
    if session.get("mode") == "quick":
        selected = [key for key in session.get("targets") or [] if key in REQUIREMENT_BY_KEY]
        return selected
    return list(ALL_KEYS)


def _progress_for(session: dict, requirements: list[dict]) -> dict:
    by_key = {item["key"]: item for item in requirements}
    targets = _targets_for(session, requirements)
    completed = sum(1 for key in targets if by_key.get(key, {}).get("complete"))
    total = len(targets)
    remaining = max(0, total - completed)
    return {
        "completed": completed,
        "total": total,
        "percent": round(100.0 * completed / total) if total else 100,
        "remaining": remaining,
        "targets": targets,
    }


def snapshot(campaign_id: int, path=None, briefing=None, cycle=None,
             now: datetime | None = None) -> dict:
    """The full collection checklist, current operation, missing groups and progress."""
    session = load_session(campaign_id, path=path)
    evaluated = evaluate(campaign_id, path=path, briefing=briefing, cycle=cycle, now=now)
    requirements = evaluated["requirements"]
    by_key = {item["key"]: item for item in requirements}
    progress = _progress_for(session, requirements)
    state = session.get("state") or "idle"
    mode = session.get("mode") or "full"
    targets = progress["targets"]
    missing = [item for item in requirements if not item["complete"]]
    active = state in ("collecting", "paused")
    current = None
    if active:
        current = next((by_key[key] for key in targets
                        if not by_key.get(key, {}).get("complete")), None)
    nxt = current or (missing[0] if missing else None)
    remaining = progress["remaining"] if active else len(missing)
    estimated = remaining * SECONDS_PER_REQUIREMENT
    if state == "complete":
        guidance = "Collection complete. The Cabinet is convening for a deep analysis."
    elif state == "cancelled":
        guidance = "Collection cancelled. Campaign memory and progress are kept."
    elif state == "paused":
        guidance = ("Resume when the game window is visible again."
                    if not session.get("recovered") else
                    "Recovered after a backend restart. Resume when the game window is visible.")
    elif current is not None:
        guidance = f"Open {current['panel']}: {current['title']}."
    elif missing:
        guidance = f"Open {missing[0]['panel']}: {missing[0]['title']}."
    else:
        guidance = "Every intelligence group is current."
    return {
        "campaignId": int(campaign_id),
        "generatedAt": evaluated["generatedAt"],
        "state": state,
        "mode": mode,
        "session": session.get("id"),
        "startedAt": session.get("startedAt"),
        "updatedAt": session.get("updatedAt"),
        "pausedAt": session.get("pausedAt"),
        "completedAt": session.get("completedAt"),
        "cancelledAt": session.get("cancelledAt"),
        "recovered": bool(session.get("recovered")),
        "targets": targets,
        "requirements": requirements,
        "progress": progress,
        "current": current,
        "next": nxt,
        "missing": missing,
        "missingCount": len(missing),
        "estimatedSeconds": int(estimated),
        "estimatedLabel": _estimated_label(estimated),
        "estimateNote": "Rough estimate only; each panel takes as long as it takes you to open it.",
        "guidance": guidance,
        "passiveOnly": True,
        "navigationAuthorized": False,
        "advisoryOnly": True,
    }


def _estimated_label(seconds: int) -> str:
    if seconds <= 0:
        return "ready now"
    if seconds < 60:
        return f"about {max(10, int(seconds))} sec"
    minutes = max(1, int(round(seconds / 60.0)))
    return f"about {minutes} min"


# --------------------------------------------------------------------- control

def start_session(campaign_id: int, mode: str = "full", path=None,
                  now: datetime | None = None) -> dict:
    """Start a new full or quick collection. It never touches the game."""
    moment = now or _now_dt()
    mode = "quick" if str(mode or "").strip().lower() == "quick" else "full"
    evaluated = evaluate(campaign_id, path=path, now=moment)
    requirements = evaluated["requirements"]
    if mode == "quick":
        targets = [item["key"] for item in requirements if not item["complete"]]
    else:
        targets = list(ALL_KEYS)
    session = {
        "campaignId": int(campaign_id), "id": uuid.uuid4().hex[:16], "mode": mode,
        "targets": targets, "state": "collecting", "startedAt": _iso(moment),
        "updatedAt": _iso(moment), "pausedAt": None, "completedAt": None,
        "cancelledAt": None, "recovered": False,
    }
    save_session(campaign_id, session, path=path)
    return snapshot(campaign_id, path=path, now=moment)


def set_state(campaign_id: int, action: str, path=None,
              now: datetime | None = None) -> dict:
    """Pause, resume or cancel the stored session. Unknown actions keep the state."""
    moment = now or _now_dt()
    session = load_session(campaign_id, path=path)
    state = session.get("state")
    act = str(action or "").strip().lower()
    if act == "pause" and state == "collecting":
        session["state"] = "paused"
        session["pausedAt"] = _iso(moment)
        session["updatedAt"] = _iso(moment)
    elif act == "resume" and state == "paused":
        session["state"] = "collecting"
        session["pausedAt"] = None
        session["updatedAt"] = _iso(moment)
    elif act == "cancel" and state in ("collecting", "paused"):
        session["state"] = "cancelled"
        session["cancelledAt"] = _iso(moment)
        session["updatedAt"] = _iso(moment)
    save_session(campaign_id, session, path=path)
    return snapshot(campaign_id, path=path, now=moment)


def recover_session(campaign_id: int, path=None, now: datetime | None = None) -> dict:
    """After a backend restart, keep the session but pause it for the player."""
    moment = now or _now_dt()
    session = load_session(campaign_id, path=path)
    if session.get("state") == "collecting":
        session["state"] = "paused"
        session["pausedAt"] = _iso(moment)
        session["updatedAt"] = _iso(moment)
        session["recovered"] = True
        save_session(campaign_id, session, path=path)
    return snapshot(campaign_id, path=path, now=moment)


def complete_session(campaign_id: int, path=None, now: datetime | None = None) -> dict:
    moment = now or _now_dt()
    session = load_session(campaign_id, path=path)
    if session.get("state") in ("collecting", "paused"):
        session["state"] = "complete"
        session["completedAt"] = _iso(moment)
        session["updatedAt"] = _iso(moment)
        session["recovered"] = False
        save_session(campaign_id, session, path=path)
    return snapshot(campaign_id, path=path, now=moment)


def is_complete(campaign_id: int, path=None, now: datetime | None = None) -> bool:
    """True when an active session has every one of its targets current."""
    session = load_session(campaign_id, path=path)
    if session.get("state") not in ("collecting", "paused"):
        return False
    evaluated = evaluate(campaign_id, path=path, now=now)
    by_key = {item["key"]: item for item in evaluated["requirements"]}
    targets = _targets_for(session, evaluated["requirements"])
    return all(by_key.get(key, {}).get("complete") for key in targets)


def missing_snapshot(campaign_id: int, path=None, briefing=None, cycle=None,
                     now: datetime | None = None) -> dict:
    """Only what is missing or stale, with the guidance for each group."""
    data = snapshot(campaign_id, path=path, briefing=briefing, cycle=cycle, now=now)
    return {"generatedAt": data["generatedAt"], "missing": data["missing"],
            "missingCount": data["missingCount"], "progress": data["progress"],
            "session": data["state"], "guidance": data["guidance"],
            "advisoryOnly": True, "passiveOnly": True}
