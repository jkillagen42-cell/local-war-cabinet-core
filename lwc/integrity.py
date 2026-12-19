"""Read-only campaign data integrity audit.

This module inspects stored intelligence for duplicates, stale data, wrong
campaign links, conflicts, OCR quality flags, geographic assumptions, resource
identity problems, unsupported military assumptions and browser/homepage
contamination.

The audit is strictly read-only: it never updates or deletes records. Findings
keep the original values as evidence for manual review.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone

from . import command, db, economy, geography, intel, military

STALE_PROVINCE_HOURS = geography.STALE_HOURS
MILITARY_STALE_HOURS = military.DEFAULT_STALE_HOURS
CONTAMINATION_RE = re.compile(
    r"\b(sign in|sign up|log in|login|password|create account|register|"
    r"privacy policy|terms of service|cookie|bookmarks?|new tab|address bar|"
    r"search the web|homepage|unrelated browser)\b|https?://|www\.", re.I)
RESOURCE_KINDS = ("resource_stockpile", "resource_production", "resource_consumption")
CAMPAIGN_TABLES = (
    "observation", "intel", "recommendation", "event", "intel_record", "intel_conflict",
    "live_screen_log", "command_profile", "command_agreement", "command_history",
    "command_alert", "diplomatic_identity", "diplomatic_alias", "diplomatic_member",
    "military_army", "military_history", "geo_province", "geo_observation", "geo_relation",
    "geo_ownership_history", "geo_sighting", "econ_metric", "econ_history", "econ_conflict",
    "econ_disruption",
)
CATEGORY_LABELS = {
    "duplicates": "Duplicate records",
    "campaign_associations": "Incorrect campaign associations",
    "conflicts": "Conflicting observations",
    "stale": "Stale information",
    "ocr_quality": "OCR errors and low-confidence reads",
    "geographic_assumptions": "Invalid geographic assumptions",
    "resource_identities": "Incorrect resource identities",
    "military_assumptions": "Unsupported military assumptions",
    "browser_contamination": "Homepage or unrelated browser contamination",
    "database_integrity": "Database integrity",
}
CATEGORY_ACTIONS = {
    "duplicates": "Review the duplicate rows and keep the better-evidenced one in the relevant correction screen; nothing is deleted automatically.",
    "campaign_associations": "Check which campaign owns these rows. Evidence is kept exactly as stored; repair links only after manual verification.",
    "conflicts": "Open the conflict review in the relevant panel and choose the value you trust. Original evidence stays stored.",
    "stale": "Re-open the named panel and collect a fresh observation. Old records remain as last known intelligence.",
    "ocr_quality": "Review the highlighted field in the panel and correct it by hand. Ambiguous values are not silently removed.",
    "geographic_assumptions": "Verify the province, ownership or relative position on the Strategic Map or province panel. Hypothetical items are labelled, not facts.",
    "resource_identities": "Check the resource label on the source panel. Unknown resource identities are rejected or flagged, never guessed.",
    "military_assumptions": "Confirm the army owner, side and identity from an Army Information or Diplomacy panel. Capability is not hostile intent.",
    "browser_contamination": "Open the source screen manually in the game and recollect. The questionable record is preserved as evidence and not used as fact.",
    "database_integrity": "Run a backup and inspect the database file. No automatic repair is performed by this audit.",
}


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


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
    return stamp


def _age_hours(value, now: datetime) -> float | None:
    stamp = _parse_time(value)
    if stamp is None:
        return None
    return max(0.0, (now - stamp).total_seconds() / 3600.0)


def _snippet(*parts, limit: int = 220) -> str:
    text = " | ".join(str(part) for part in parts if part not in (None, ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _table_exists(conn, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                       (table,)).fetchone()
    return row is not None


def _rows(conn, sql: str, params: tuple = ()) -> list[dict]:
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    except Exception:                         # noqa: BLE001 - older database may lack a table/column
        return []


def _category(key: str, items: list[dict], severity: str = "") -> dict:
    count = len(items)
    if not severity:
        severity = "Clean" if count == 0 else "Medium"
        if count and key in ("campaign_associations", "resource_identities",
                             "browser_contamination", "database_integrity"):
            severity = "High"
        elif count:
            severity = "Low"
    return {
        "key": key,
        "label": CATEGORY_LABELS[key],
        "count": count,
        "severity": severity,
        "items": items[:25],
        "action": CATEGORY_ACTIONS[key],
        "read_only": True,
    }


def _item(table: str, row_id, detail: str, evidence: str, severity: str = "Medium") -> dict:
    return {"table": table, "id": row_id, "detail": detail,
            "evidence": _snippet(evidence), "severity": severity}


# ------------------------------------------------------------------- checks

def _duplicates(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    groups = [
        ("intel_record", "kind, subject, attribute, value",
         "SELECT kind, subject, attribute, value, COUNT(*) AS n, GROUP_CONCAT(id) AS ids "
         "FROM intel_record WHERE campaign_id = ? GROUP BY kind, subject, attribute, value "
         "HAVING COUNT(*) > 1"),
        ("econ_metric", "kind, subject, attribute",
         "SELECT kind, subject, attribute, COUNT(*) AS n, GROUP_CONCAT(id) AS ids, "
         "GROUP_CONCAT(value) AS values_text FROM econ_metric WHERE campaign_id = ? "
         "GROUP BY kind, subject, attribute HAVING COUNT(*) > 1"),
        ("geo_province", "geo_key",
         "SELECT geo_key, COUNT(*) AS n, GROUP_CONCAT(id) AS ids, "
         "GROUP_CONCAT(name) AS names FROM geo_province WHERE campaign_id = ? "
         "GROUP BY geo_key HAVING COUNT(*) > 1"),
        ("military_army", "track_key",
         "SELECT track_key, COUNT(*) AS n, GROUP_CONCAT(id) AS ids, "
         "GROUP_CONCAT(name) AS names FROM military_army WHERE campaign_id = ? "
         "GROUP BY track_key HAVING COUNT(*) > 1"),
        ("diplomatic_identity", "kind, normalized_name",
         "SELECT kind, normalized_name, COUNT(*) AS n, GROUP_CONCAT(id) AS ids, "
         "GROUP_CONCAT(canonical_name) AS names FROM diplomatic_identity WHERE campaign_id = ? "
         "GROUP BY kind, normalized_name HAVING COUNT(*) > 1"),
        ("command_agreement", "kind, counterparty, agreed_position (active only)",
         "SELECT kind, counterparty, agreed_position, COUNT(*) AS n, GROUP_CONCAT(id) AS ids "
         "FROM command_agreement WHERE campaign_id = ? AND status = 'active' "
         "GROUP BY kind, counterparty, agreed_position HAVING COUNT(*) > 1"),
    ]
    for table, key_desc, sql in groups:
        if not _table_exists(conn, table):
            continue
        for row in _rows(conn, sql, (int(campaign_id),)):
            items.append(_item(
                table, row.get("ids"),
                f"Duplicate group on {key_desc}: {row.get('n')} rows.",
                f"keys={_snippet({k: v for k, v in row.items() if k not in ('ids',)})}; ids={row.get('ids')}",
                "Medium"))
    # Possible duplicate army identities: same non-empty army_id under several records.
    if _table_exists(conn, "military_army"):
        for row in _rows(conn,
                         "SELECT army_id, COUNT(*) AS n, GROUP_CONCAT(id) AS ids, "
                         "GROUP_CONCAT(track_key) AS keys_text, GROUP_CONCAT(name) AS names "
                         "FROM military_army WHERE campaign_id = ? AND army_id != '' "
                         "GROUP BY army_id HAVING COUNT(*) > 1", (int(campaign_id),)):
            items.append(_item(
                "military_army", row.get("ids"),
                f"Army ID '{row.get('army_id')}' appears in {row.get('n')} records; check whether they are the same army split across track keys.",
                f"army_id={row.get('army_id')}; ids={row.get('ids')}; track_keys={row.get('keys_text')}; names={row.get('names')}",
                "Medium"))
    return items


def _campaign_associations(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    campaign = conn.execute("SELECT id FROM campaign WHERE id = ?", (int(campaign_id),)).fetchone()
    if campaign is None:
        items.append(_item("campaign", campaign_id,
                           "Campaign row does not exist; its intelligence rows cannot belong to a valid campaign.",
                           f"campaign_id={campaign_id}", "High"))
    for table in CAMPAIGN_TABLES:
        if not _table_exists(conn, table):
            continue
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "campaign_id" not in columns:
            continue
        orphans = _rows(conn,
                        f"SELECT id, campaign_id FROM {table} WHERE campaign_id IS NOT NULL "
                        f"AND campaign_id != ? AND campaign_id NOT IN (SELECT id FROM campaign) "
                        f"LIMIT 20", (int(campaign_id),))
        for row in orphans:
            items.append(_item(table, row.get("id"),
                               "Row points to a campaign that does not exist.",
                               f"campaign_id={row.get('campaign_id')}; active_campaign={campaign_id}",
                               "High"))
    # Child rows whose parent belongs to another campaign.
    checks = [
        ("diplomatic_alias", "identity_id", "diplomatic_identity", "identity"),
        ("diplomatic_member", "identity_id", "diplomatic_identity", "identity"),
        ("military_history", "army_record_id", "military_army", "army_record_id"),
        ("geo_sighting", "army_record_id", "military_army", "sighting"),
        ("econ_history", "metric_id", "econ_metric", "history"),
        ("econ_conflict", "metric_id", "econ_metric", "conflict"),
    ]
    for table, fk, parent, label in checks:
        if not (_table_exists(conn, table) and _table_exists(conn, parent)):
            continue
        query = (f"SELECT c.id, c.campaign_id, c.{fk} AS parent_id, p.campaign_id AS parent_campaign "
                 f"FROM {table} c JOIN {parent} p ON p.id = c.{fk} "
                 f"WHERE c.campaign_id = ? AND p.campaign_id != c.campaign_id LIMIT 20")
        for row in _rows(conn, query, (int(campaign_id),)):
            items.append(_item(table, row.get("id"),
                               f"{label} row links to a parent record in another campaign.",
                               f"child campaign={row.get('campaign_id')}; parent_id={row.get('parent_id')} in campaign={row.get('parent_campaign')}",
                               "High"))
    # Intel conflict linked to a confirmed record in another campaign.
    if _table_exists(conn, "intel_conflict") and _table_exists(conn, "intel_record"):
        for row in _rows(conn,
                         "SELECT c.id, c.confirmed_record_id, r.campaign_id AS record_campaign "
                         "FROM intel_conflict c JOIN intel_record r ON r.id = c.confirmed_record_id "
                         "WHERE c.campaign_id = ? AND r.campaign_id != c.campaign_id LIMIT 20",
                         (int(campaign_id),)):
            items.append(_item("intel_conflict", row.get("id"),
                               "Conflict references a confirmed record from another campaign.",
                               f"confirmed_record_id={row.get('confirmed_record_id')} in campaign={row.get('record_campaign')}",
                               "High"))
    return items


def _conflicts(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    if _table_exists(conn, "intel_conflict"):
        for row in _rows(conn,
                         "SELECT * FROM intel_conflict WHERE campaign_id = ? AND status = 'open' "
                         "ORDER BY id DESC", (int(campaign_id),)):
            items.append(_item(
                "intel_conflict", row.get("id"),
                f"Open intelligence conflict: {row.get('kind')} {row.get('subject')} {row.get('attribute') or ''}.",
                f"confirmed={row.get('confirmed_value')} vs new={row.get('new_value')} (confidence {row.get('confidence')})",
                "Medium"))
    if _table_exists(conn, "econ_conflict"):
        for row in _rows(conn,
                         "SELECT * FROM econ_conflict WHERE campaign_id = ? AND status = 'open' "
                         "ORDER BY id DESC", (int(campaign_id),)):
            items.append(_item(
                "econ_conflict", row.get("id"),
                f"Open economic conflict: {row.get('kind')} {row.get('subject')} {row.get('attribute') or ''}.",
                f"confirmed={row.get('confirmed_value')} vs new={row.get('new_value')} (confidence {row.get('confidence')})",
                "Medium"))
    return items


def _stale(conn, campaign_id: int, now: datetime) -> list[dict]:
    items: list[dict] = []
    if _table_exists(conn, "intel_record"):
        rows = _rows(conn, "SELECT id, kind, subject, attribute, value, observed_at, stale, confirmed "
                           "FROM intel_record WHERE campaign_id = ? AND stale = 1 ORDER BY id DESC",
                     (int(campaign_id),))
        for row in rows[:25]:
            items.append(_item("intel_record", row.get("id"),
                               f"Stale intelligence record: {row.get('kind')} {row.get('subject')}.",
                               f"value={row.get('value')}; observed_at={row.get('observed_at')}",
                               "Low"))
    if _table_exists(conn, "econ_metric"):
        rows = _rows(conn, "SELECT id, kind, subject, attribute, value, last_observed_at, stale "
                           "FROM econ_metric WHERE campaign_id = ? AND stale = 1 ORDER BY id DESC",
                     (int(campaign_id),))
        for row in rows[:25]:
            items.append(_item("econ_metric", row.get("id"),
                               f"Stale economic metric: {row.get('kind')} {row.get('subject')}.",
                               f"value={row.get('value')}; last_observed_at={row.get('last_observed_at')}",
                               "Low"))
    if _table_exists(conn, "military_army"):
        for row in _rows(conn, "SELECT id, name, army_id, location, side, last_seen_at "
                               "FROM military_army WHERE campaign_id = ? ORDER BY id DESC",
                         (int(campaign_id),)):
            age = _age_hours(row.get("last_seen_at"), now)
            if age is not None and age > MILITARY_STALE_HOURS:
                items.append(_item("military_army", row.get("id"),
                                   f"Army observation is outdated ({age:.1f} h old; limit {MILITARY_STALE_HOURS:g} h).",
                                   f"{row.get('name') or row.get('army_id')} at {row.get('location')}; side={row.get('side')}; last_seen_at={row.get('last_seen_at')}",
                                   "Low"))
    if _table_exists(conn, "geo_province"):
        for row in _rows(conn, "SELECT id, name, owner, side, last_observed_at FROM geo_province "
                               "WHERE campaign_id = ? ORDER BY id DESC", (int(campaign_id),)):
            age = _age_hours(row.get("last_observed_at"), now)
            if age is not None and age > STALE_PROVINCE_HOURS:
                items.append(_item("geo_province", row.get("id"),
                                   f"Province record is outdated ({age:.1f} h old; limit {STALE_PROVINCE_HOURS:g} h).",
                                   f"{row.get('name')}; owner={row.get('owner')}; side={row.get('side')}; last_observed_at={row.get('last_observed_at')}",
                                   "Low"))
    return items[:60]


def _ocr_quality(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    if _table_exists(conn, "intel_record"):
        for row in _rows(conn,
                         "SELECT id, kind, subject, attribute, value, confidence, confirmed, "
                         "evidence_class, screen, method FROM intel_record "
                         "WHERE campaign_id = ? AND confirmed = 0 AND evidence_class != 'manual' "
                         "AND confidence < 0.6 ORDER BY confidence ASC, id DESC", (int(campaign_id),)):
            items.append(_item(
                "intel_record", row.get("id"),
                f"Low-confidence unconfirmed read ({float(row.get('confidence') or 0):.0%}): "
                f"{row.get('kind')} {row.get('subject')} {row.get('attribute') or ''}.",
                f"value={row.get('value')}; screen={row.get('screen')}; method={row.get('method')}",
                "Medium"))
    if _table_exists(conn, "military_army"):
        for row in _rows(conn,
                         "SELECT id, name, army_id, location, uncertain_fields, ocr_notes, "
                         "confidence, confirmed FROM military_army WHERE campaign_id = ? "
                         "ORDER BY id DESC", (int(campaign_id),)):
            try:
                uncertain = json.loads(row.get("uncertain_fields") or "[]")
            except (json.JSONDecodeError, TypeError):
                uncertain = []
            notes = " ".join(str(row.get("ocr_notes") or "").split())
            if uncertain or notes:
                items.append(_item(
                    "military_army", row.get("id"),
                    "OCR ambiguity or note stored on army record."
                    + (f" Uncertain fields: {', '.join(str(x) for x in uncertain[:6])}." if uncertain else ""),
                    f"{row.get('name') or row.get('army_id')} at {row.get('location')}; confidence={row.get('confidence')}; notes={notes}",
                    "Low"))
    if _table_exists(conn, "econ_metric"):
        for row in _rows(conn,
                         "SELECT id, kind, subject, attribute, value, confidence, confirmed, screen "
                         "FROM econ_metric WHERE campaign_id = ? AND confirmed = 0 "
                         "AND confidence < 0.7 ORDER BY confidence ASC, id DESC", (int(campaign_id),)):
            items.append(_item(
                "econ_metric", row.get("id"),
                f"Low-confidence economic read ({float(row.get('confidence') or 0):.0%}): "
                f"{row.get('kind')} {row.get('subject')} {row.get('attribute') or ''}.",
                f"value={row.get('value')}; screen={row.get('screen')}",
                "Low"))
    if _table_exists(conn, "geo_province"):
        for row in _rows(conn,
                         "SELECT id, name, owner, side, confidence, status FROM geo_province "
                         "WHERE campaign_id = ? AND confirmed = 0 AND confidence < 0.6 "
                         "ORDER BY confidence ASC, id DESC", (int(campaign_id),)):
            items.append(_item(
                "geo_province", row.get("id"),
                f"Low-confidence geographic read ({float(row.get('confidence') or 0):.0%}): {row.get('name')}.",
                f"owner={row.get('owner')}; side={row.get('side')}; status={row.get('status')}",
                "Low"))
    return items


def _geographic_assumptions(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    key_rows = _rows(conn, "SELECT geo_key, name FROM geo_province WHERE campaign_id = ?",
                     (int(campaign_id),)) if _table_exists(conn, "geo_province") else []
    keys = {row["geo_key"] for row in key_rows}
    if _table_exists(conn, "geo_province"):
        for row in _rows(conn, "SELECT * FROM geo_province WHERE campaign_id = ?",
                         (int(campaign_id),)):
            side = str(row.get("side") or "unknown")
            if side not in geography.SIDES:
                items.append(_item("geo_province", row.get("id"),
                                   f"Unknown side value '{side}' on {row.get('name')}.",
                                   f"side={side}; owner={row.get('owner')}", "Medium"))
            if side not in ("unknown", "protected") and not row.get("owner") \
                    and not row.get("coalition") and not row.get("confirmed"):
                items.append(_item(
                    "geo_province", row.get("id"),
                    f"Provisional side '{side}' on {row.get('name')} has no recorded owner or coalition evidence.",
                    f"side={side}; owner={row.get('owner')}; coalition={row.get('coalition')}; confidence={row.get('confidence')}",
                    "Low"))
    if _table_exists(conn, "geo_relation"):
        for row in _rows(conn,
                         "SELECT * FROM geo_relation WHERE campaign_id = ?", (int(campaign_id),)):
            problems = []
            if row.get("from_key") == row.get("to_key"):
                problems.append("relation points a province to itself")
            if keys and (row.get("from_key") not in keys or row.get("to_key") not in keys):
                problems.append("relation references a province key that is not stored")
            for field in ("dx", "dy"):
                value = row.get(field)
                if value is None or not math.isfinite(float(value)):
                    problems.append(f"{field} is not a finite number")
            if problems:
                items.append(_item(
                    "geo_relation", row.get("id"), "; ".join(problems),
                    f"{row.get('from_key')} -> {row.get('to_key')}; dx={row.get('dx')}; dy={row.get('dy')}",
                    "Medium"))
    # Relative positions that are not established are informational, not wrong.
    try:
        layout = geography.layout(campaign_id, path=conn_db_path(conn))
    except Exception:                         # noqa: BLE001
        layout = {}
    for key, pos in layout.items():
        if pos.get("placed") is False:
            name = next((row["name"] for row in key_rows if row["geo_key"] == key), key)
            items.append(_item(
                "geo_province", key,
                f"Relative map position is not established for {name}; it stays unplaced, not invented.",
                f"placed=False; observations={pos.get('observations')}", "Low"))
    # Protected territory without any active agreement or instruction basis.
    try:
        active = [item for item in command.agreements(campaign_id, path=conn_db_path(conn))
                  if item.get("status") == "active"]
        profile = command.get_profile(campaign_id, path=conn_db_path(conn))
        instruction_text = " ".join(str(profile.get(key) or "") for key in (
            "instructions", "defensive_priorities", "territorial_ambitions")).casefold()
    except Exception:                         # noqa: BLE001
        active, instruction_text = [], ""
    if not active and not instruction_text:
        try:
            provinces = geography.provinces(campaign_id, path=conn_db_path(conn))
        except Exception:                     # noqa: BLE001
            provinces = []
        for province in provinces:
            if province.get("protected"):
                items.append(_item(
                    "geo_province", province.get("geo_key"),
                    f"{province.get('name')} is marked protected, but no active agreement or instruction is stored.",
                    f"protected=True; active_agreements=0; owner={province.get('owner')}",
                    "Medium"))
    return items[:60]


def conn_db_path(conn) -> str | None:
    """Return the main database path for helper calls, or None for in-memory."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        return row["file"] if row and row["file"] else None
    except Exception:                         # noqa: BLE001
        return None


def _resource_identities(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    if _table_exists(conn, "econ_metric"):
        for row in _rows(conn, "SELECT * FROM econ_metric WHERE campaign_id = ?",
                         (int(campaign_id),)):
            kind = str(row.get("kind") or "")
            subject = str(row.get("subject") or "")
            if kind in RESOURCE_KINDS and subject not in economy.IDENTITIES:
                items.append(_item(
                    "econ_metric", row.get("id"),
                    f"Resource kind '{kind}' uses unknown resource identity '{subject}'.",
                    f"value={row.get('value')}; attribute={row.get('attribute')}; screen={row.get('screen')}",
                    "High"))
            if kind == "resource_stockpile" and subject == "gold" \
                    and row.get("attribute") not in ("stockpile", "capacity"):
                items.append(_item(
                    "econ_metric", row.get("id"),
                    "Gold metric has an attribute that does not describe a stockpile or capacity.",
                    f"subject=gold; attribute={row.get('attribute')}; value={row.get('value')}",
                    "Medium"))
    if _table_exists(conn, "econ_disruption"):
        for row in _rows(conn,
                         "SELECT * FROM econ_disruption WHERE campaign_id = ?", (int(campaign_id),)):
            subject = str(row.get("subject") or "")
            if row.get("kind") in ("resource_shortage", "resource_depleted") \
                    and subject and subject not in economy.IDENTITIES \
                    and subject not in ("food", "goods", "metal", "oil", "rare", "manpower",
                                        "money", "war_bonds", "gold"):
                items.append(_item(
                    "econ_disruption", row.get("id"),
                    f"Economic disruption names unknown resource identity '{subject}'.",
                    f"detail={row.get('detail')}", "Medium"))
    if _table_exists(conn, "intel_record"):
        allowed = set(economy.IDENTITIES) | {"resources", "cash"}
        for row in _rows(conn,
                         "SELECT id, kind, subject, attribute, value, screen FROM intel_record "
                         "WHERE campaign_id = ? AND kind IN ('resource', 'production', "
                         "'consumption', 'capacity')", (int(campaign_id),)):
            subject = str(row.get("subject") or "").strip().casefold()
            if subject and subject not in allowed:
                # Province-level production has a province subject and is legitimate.
                if row.get("kind") == "production" and row.get("attribute") in (
                        "province_production", "production", "per_hour"):
                    continue
                items.append(_item(
                    "intel_record", row.get("id"),
                    f"Legacy {row.get('kind')} record uses an unrecognised resource identity '{row.get('subject')}'.",
                    f"attribute={row.get('attribute')}; value={row.get('value')}; screen={row.get('screen')}",
                    "Medium"))
    return items[:60]


def _military_assumptions(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    identities = {}
    if _table_exists(conn, "diplomatic_identity"):
        for row in _rows(conn, "SELECT * FROM diplomatic_identity WHERE campaign_id = ?",
                         (int(campaign_id),)):
            identities[row["id"]] = row
    if _table_exists(conn, "military_army"):
        for row in _rows(conn, "SELECT * FROM military_army WHERE campaign_id = ? ORDER BY id DESC",
                         (int(campaign_id),)):
            side = str(row.get("side") or "unknown")
            basis = " ".join(str(row.get("side_basis") or "").split())
            if side not in military.SIDES:
                items.append(_item("military_army", row.get("id"),
                                   f"Unknown army side '{side}' for {row.get('name') or row.get('army_id')}.",
                                   f"side={side}; side_basis={basis}; source_kind={row.get('source_kind')}",
                                   "Medium"))
            if bool(row.get("confirmed")) == False and row.get("source_kind") == "map_counter" \
                    and side != "unknown":
                items.append(_item(
                    "military_army", row.get("id"),
                    "Unconfirmed map counter has a non-unknown side; a counter number alone does not establish allegiance.",
                    f"{row.get('name') or row.get('army_id')}; side={side}; side_basis={basis}; screen={row.get('screen')}",
                    "High"))
            if not row.get("confirmed") and side in ("hostile", "allied", "neutral") \
                    and not basis:
                items.append(_item(
                    "military_army", row.get("id"),
                    f"Unconfirmed army '{row.get('name') or row.get('army_id')}' has side '{side}' without a stored basis.",
                    f"side={side}; side_basis empty; source_kind={row.get('source_kind')}; screen={row.get('screen')}",
                    "Medium"))
            identity_id = row.get("owner_identity_id")
            if identity_id:
                identity = identities.get(identity_id)
                if identity is None:
                    items.append(_item(
                        "military_army", row.get("id"),
                        "Army links to an owner identity that does not exist in this campaign.",
                        f"owner_identity_id={identity_id}; owner={row.get('owner')}", "High"))
                elif not identity.get("confirmed"):
                    items.append(_item(
                        "military_army", row.get("id"),
                        "Army links to an unconfirmed diplomatic identity; the link is an assumption until the player confirms it.",
                        f"owner={row.get('owner')}; identity={identity.get('canonical_name')} (confirmed=0)",
                        "Medium"))
    if _table_exists(conn, "geo_sighting"):
        for row in _rows(conn, "SELECT * FROM geo_sighting WHERE campaign_id = ?",
                         (int(campaign_id),)):
            if row.get("side") not in (None, "", "unknown") and not row.get("owner") \
                    and not row.get("army_record_id"):
                items.append(_item(
                    "geo_sighting", row.get("id"),
                    f"Map sighting at {row.get('province_name') or row.get('nearest_label') or 'unknown'} has side '{row.get('side')}' without owner or linked army evidence.",
                    f"side={row.get('side')}; owner={row.get('owner')}; source_kind={row.get('source_kind')}; count={row.get('count')}",
                    "Low"))
    return items[:60]


def _browser_contamination(conn, campaign_id: int) -> list[dict]:
    items: list[dict] = []
    if _table_exists(conn, "intel_record"):
        for row in _rows(conn, "SELECT * FROM intel_record WHERE campaign_id = ?",
                         (int(campaign_id),)):
            fields = {
                "subject": row.get("subject"), "attribute": row.get("attribute"),
                "value": row.get("value"), "notes": row.get("notes"),
                "screen": row.get("screen"), "provenance": row.get("provenance"),
                "data": row.get("data"),
            }
            hit = None
            for key, value in fields.items():
                if not value:
                    continue
                match = CONTAMINATION_RE.search(str(value))
                if match:
                    hit = (key, match.group(0), str(value))
                    break
            if hit:
                items.append(_item(
                    "intel_record", row.get("id"),
                    f"Possible homepage or unrelated browser text in {hit[0]} ('{hit[1]}').",
                    f"{hit[0]}={hit[2][:160]}; kind={row.get('kind')}; source={row.get('source')}",
                    "High"))
    if _table_exists(conn, "live_screen_log"):
        for row in _rows(conn, "SELECT * FROM live_screen_log WHERE campaign_id = ? ORDER BY id DESC",
                         (int(campaign_id),)):
            text = " ".join(str(row.get(key) or "") for key in ("screen", "status", "note", "source"))
            match = CONTAMINATION_RE.search(text)
            screen_low = str(row.get("screen") or "").casefold()
            if match or any(word in screen_low for word in ("browser", "homepage", "login", "sign in")):
                items.append(_item(
                    "live_screen_log", row.get("id"),
                    "Live screen log shows browser/homepage or login content that is not game intelligence.",
                    f"screen={row.get('screen')}; status={row.get('status')}; source={row.get('source')}; note={row.get('note')}",
                    "Medium"))
    if _table_exists(conn, "observation"):
        for row in _rows(conn, "SELECT * FROM observation WHERE campaign_id = ? ORDER BY id DESC",
                         (int(campaign_id),)):
            text = " ".join(str(row.get(key) or "") for key in ("source", "evidence", "payload"))
            match = CONTAMINATION_RE.search(text)
            if match:
                items.append(_item(
                    "observation", row.get("id"),
                    f"Observation contains homepage or unrelated browser text ('{match.group(0)}').",
                    f"source={row.get('source')}; evidence={str(row.get('evidence') or '')[:180]}",
                    "Medium"))
    if _table_exists(conn, "econ_metric"):
        for row in _rows(conn, "SELECT id, kind, subject, attribute, screen, source "
                               "FROM econ_metric WHERE campaign_id = ?", (int(campaign_id),)):
            text = " ".join(str(row.get(key) or "") for key in
                            ("kind", "subject", "attribute", "screen", "source"))
            match = CONTAMINATION_RE.search(text)
            if match:
                items.append(_item(
                    "econ_metric", row.get("id"),
                    f"Economic metric contains homepage or browser marker ('{match.group(0)}').",
                    f"kind={row.get('kind')}; subject={row.get('subject')}; screen={row.get('screen')}",
                    "High"))
    return items[:60]


def audit(campaign_id: int, path=None, now: datetime | None = None) -> dict:
    """Run every read-only integrity check and return findings with evidence."""
    moment = now or _now_dt()
    with db.connect(path) as conn:
        ok, message = db.integrity_check(path)
        db_item = _category("database_integrity", [], "Clean" if ok else "High")
        if not ok:
            db_item["items"] = [_item("database", None, "SQLite integrity check failed.",
                                      message, "High")]
            db_item["count"] = 1
        else:
            db_item["items"] = [_item("database", None, "SQLite integrity check passed.",
                                      message, "Info")]
        categories = [
            _category("duplicates", _duplicates(conn, campaign_id)),
            _category("campaign_associations", _campaign_associations(conn, campaign_id)),
            _category("conflicts", _conflicts(conn, campaign_id)),
            _category("stale", _stale(conn, campaign_id, moment)),
            _category("ocr_quality", _ocr_quality(conn, campaign_id)),
            _category("geographic_assumptions", _geographic_assumptions(conn, campaign_id)),
            _category("resource_identities", _resource_identities(conn, campaign_id)),
            _category("military_assumptions", _military_assumptions(conn, campaign_id)),
            _category("browser_contamination", _browser_contamination(conn, campaign_id)),
            db_item,
        ]
    by_key = {item["key"]: item for item in categories}
    findings = []
    for item in categories:
        for row in item["items"]:
            if item["key"] == "database_integrity" and item["severity"] == "Clean":
                continue
            findings.append({**row, "category": item["key"], "label": item["label"],
                             "action": item["action"]})
    issue_total = sum(item["count"] for item in categories if item["key"] != "database_integrity")
    return {
        "campaign_id": int(campaign_id),
        "checked_at": moment.replace(microsecond=0).isoformat(),
        "categories": categories,
        "by_key": by_key,
        "findings": findings,
        "total_issues": issue_total,
        "status": "review needed" if issue_total or not ok else "clean",
        "database_ok": ok,
        "database_message": message,
        "read_only": True,
        "preserved_evidence": True,
        "deleted": 0,
        "modified": 0,
        "note": ("Read-only audit. Questionable intelligence is reported with its original "
                 "values for manual review. Nothing is deleted, overwritten or auto-repaired."),
    }


def audit_text(campaign_id: int, path=None, data: dict | None = None) -> str:
    report = data or audit(campaign_id, path=path)
    lines = [
        "CAMPAIGN DATA INTEGRITY AUDIT (read-only)",
        f"Checked: {report['checked_at']} | Status: {report['status'].upper()} | "
        f"Findings: {report['total_issues']} | Deleted: {report['deleted']} | Modified: {report['modified']}",
        f"Database: {'OK' if report['database_ok'] else 'FAILED'} — {report['database_message']}",
        "",
    ]
    for item in report["categories"]:
        lines.append(f"[{item['severity'].upper()}] {item['label']}: {item['count']} finding(s)")
        for row in item["items"]:
            if item["key"] == "database_integrity" and item["severity"] == "Clean":
                continue
            lines.append(f"  - {row['table']} #{row['id']}: {row['detail']}")
            lines.append(f"    Evidence (kept): {row['evidence']}")
        if item["count"]:
            lines.append(f"  Action: {item['action']}")
    lines.append("")
    lines.append(report["note"])
    return "\n".join(lines)
