"""Military intelligence: identity resolution, army memory, threats and briefings.

All data here is local to one campaign. Automatic observations stay provisional
and keep their source and timestamp. Player confirmations are never overwritten
by later OCR readings. An army that leaves the screen is kept as last known
intelligence; it is never marked destroyed without proof.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, intel, validation

IDENTITY_KINDS = ("coalition", "nation")
IDENTITY_ROLES = ("own", "partner", "other")
SIDES = ("friendly", "allied", "neutral", "hostile", "unknown")
DEFAULT_STALE_HOURS = 6.0
PANEL_ARMY = "Army Information panel"
PANEL_ARMIES = "ARMIES panel"
PANEL_DIPLOMACY = "Diplomacy / Coalition panel"

_COMPARE_FIELDS = (
    "army_id", "name", "owner", "coalition", "side", "side_basis", "status", "location",
    "destination", "arrival_text", "arrival_seconds", "unit_fraction_text", "unit_count",
    "unit_capacity", "health_current", "health_max", "health_percent", "speed",
    "condition_percent", "strength_value", "counter_count", "terrain", "terrain_modifier",
    "speed_modifier", "combat_stats", "unit_types", "uncertain_fields", "ocr_notes",
    "confidence", "confirmed",
)
_UNIT_FIELDS = ("army_id", "name", "unit_types", "unit_fraction_text", "unit_count",
                "unit_capacity", "health_current", "health_max", "health_percent", "speed",
                "condition_percent", "strength_value", "counter_count", "location",
                "destination", "arrival_text", "arrival_seconds", "status", "owner",
                "coalition", "side", "side_basis", "confidence", "notes", "terrain",
                "terrain_modifier", "speed_modifier", "combat_stats", "uncertain_fields",
                "ocr_notes")
_PRESERVE_WHEN_BLANK = (
    "owner", "coalition", "unit_types", "health_current", "health_max", "health_percent",
    "speed", "condition_percent", "terrain", "terrain_modifier", "speed_modifier",
    "combat_stats", "strength_value",
)


def _now_dt() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _now() -> str:
    return _now_dt().isoformat()


def _norm(value) -> str:
    return " ".join(str(value or "").strip().split())


def _key(value) -> str:
    return _norm(value).casefold()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _parse_iso(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _age_hours(value: str | None, now: datetime) -> float | None:
    stamp = _parse_iso(value)
    if stamp is None:
        return None
    return max(0.0, (now - stamp).total_seconds() / 3600.0)


def _float(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("%", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------- identities

def _identity_to_dict(conn, row) -> dict:
    item = dict(row)
    item["aliases"] = [dict(alias) for alias in conn.execute(
        "SELECT * FROM diplomatic_alias WHERE identity_id = ? ORDER BY id",
        (row["id"],)).fetchall()]
    item["alias_names"] = [alias["alias"] for alias in item["aliases"]]
    item["members"] = [dict(member) for member in conn.execute(
        "SELECT * FROM diplomatic_member WHERE identity_id = ? ORDER BY id",
        (row["id"],)).fetchall()]
    item["member_names"] = [member["nation_name"] for member in item["members"]]
    return item


def identities(campaign_id: int, include_unconfirmed: bool = True, path=None) -> list[dict]:
    with db.connect(path) as conn:
        sql = "SELECT * FROM diplomatic_identity WHERE campaign_id = ?"
        if not include_unconfirmed:
            sql += " AND confirmed = 1"
        sql += " ORDER BY confirmed DESC, canonical_name, id"
        rows = conn.execute(sql, (int(campaign_id),)).fetchall()
        return [_identity_to_dict(conn, row) for row in rows]


def get_identity(identity_id: int, path=None) -> dict | None:
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM diplomatic_identity WHERE id = ?",
                           (int(identity_id),)).fetchone()
        return _identity_to_dict(conn, row) if row else None


def add_identity(campaign_id: int, canonical_name: str, kind: str = "coalition",
                 role: str = "other", aliases: list[str] | None = None,
                 members: list[str] | None = None, confirmed: bool = False,
                 source: str = "player", evidence: str = "", confidence: float = 0.6,
                 path=None) -> dict:
    """Create or extend a coalition/nation identity.

    ``confirmed`` must be True only for a player-confirmed link. Proposed
    identities and aliases stay unconfirmed and are not used by resolution.
    """
    canonical = _norm(canonical_name)[:120]
    if not canonical:
        raise ValueError("An identity name is required.")
    kind = (kind or "coalition").strip().lower()
    if kind not in IDENTITY_KINDS:
        raise ValueError(f"Unknown identity kind: {kind}")
    role = (role or "other").strip().lower()
    if role not in IDENTITY_ROLES:
        role = "other"
    now = _now()
    flag = 1 if confirmed else 0
    with db.connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM diplomatic_identity WHERE campaign_id = ? AND kind = ? "
            "AND normalized_name = ?", (int(campaign_id), kind, _key(canonical))).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO diplomatic_identity (campaign_id, kind, canonical_name, "
                "normalized_name, role, confirmed, source, evidence, confidence, created_at, "
                "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (int(campaign_id), kind, canonical, _key(canonical), role, flag,
                 _norm(source) or "player", _norm(evidence)[:500], float(confidence), now, now))
            identity_id = int(cur.lastrowid)
        else:
            identity_id = int(row["id"])
            if confirmed and not row["confirmed"]:
                conn.execute("UPDATE diplomatic_identity SET confirmed = 1, updated_at = ? "
                             "WHERE id = ?", (now, identity_id))
            if role != "other" and row["role"] == "other":
                conn.execute("UPDATE diplomatic_identity SET role = ?, updated_at = ? WHERE id = ?",
                             (role, now, identity_id))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    for alias in (aliases or []):
        if _norm(alias):
            try:
                add_alias(campaign_id, identity_id, alias, confirmed=confirmed,
                          source=source, path=path)
            except ValueError:
                pass
    for member in (members or []):
        if _norm(member):
            try:
                add_member(campaign_id, identity_id, member, confirmed=confirmed,
                           source=source, path=path)
            except ValueError:
                pass
    return get_identity(identity_id, path=path) or {}


def propose_identity(campaign_id: int, canonical_name: str, kind: str = "coalition",
                     role: str = "other", aliases: list[str] | None = None,
                     members: list[str] | None = None, evidence: str = "",
                     confidence: float = 0.4, path=None) -> dict:
    """Create an uncertain identity proposal. The player must confirm it."""
    return add_identity(campaign_id, canonical_name, kind=kind, role=role, aliases=aliases,
                        members=members, confirmed=False, source="proposal",
                        evidence=evidence, confidence=confidence, path=path)


def confirm_identity(identity_id: int, path=None) -> dict:
    """Player confirms this identity and its listed aliases and members."""
    now = _now()
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM diplomatic_identity WHERE id = ?",
                           (int(identity_id),)).fetchone()
        if row is None:
            raise ValueError("Identity not found.")
        conn.execute("UPDATE diplomatic_identity SET confirmed = 1, updated_at = ? WHERE id = ?",
                     (now, identity_id))
        conn.execute("UPDATE diplomatic_alias SET confirmed = 1 WHERE identity_id = ?",
                     (identity_id,))
        conn.execute("UPDATE diplomatic_member SET confirmed = 1 WHERE identity_id = ?",
                     (identity_id,))
    return get_identity(identity_id, path=path) or {}


def add_alias(campaign_id: int, identity_id: int, alias: str, confirmed: bool = False,
              source: str = "proposal", path=None) -> dict:
    alias = _norm(alias)[:120]
    if not alias:
        raise ValueError("An alias is required.")
    key = _key(alias)
    identity = get_identity(identity_id, path=path)
    if not identity or int(identity["campaign_id"]) != int(campaign_id):
        raise ValueError("Identity not found in this campaign.")
    with db.connect(path) as conn:
        existing = conn.execute(
            "SELECT * FROM diplomatic_alias WHERE campaign_id = ? AND normalized_alias = ?",
            (int(campaign_id), key)).fetchone()
        if existing:
            if int(existing["identity_id"]) != int(identity_id):
                raise ValueError("This alias is already linked to another identity.")
            if confirmed and not existing["confirmed"]:
                conn.execute("UPDATE diplomatic_alias SET confirmed = 1, source = ? WHERE id = ?",
                             (_norm(source) or "player", existing["id"]))
            row = conn.execute("SELECT * FROM diplomatic_alias WHERE id = ?",
                               (existing["id"],)).fetchone()
            return dict(row)
        cur = conn.execute(
            "INSERT INTO diplomatic_alias (campaign_id, identity_id, alias, normalized_alias, "
            "confirmed, source, created_at) VALUES (?,?,?,?,?,?,?)",
            (int(campaign_id), int(identity_id), alias, key, 1 if confirmed else 0,
             _norm(source) or "proposal", _now()))
        row = conn.execute("SELECT * FROM diplomatic_alias WHERE id = ?",
                           (cur.lastrowid,)).fetchone()
        return dict(row)


def confirm_alias(alias_id: int, path=None) -> dict:
    with db.connect(path) as conn:
        conn.execute("UPDATE diplomatic_alias SET confirmed = 1 WHERE id = ?", (int(alias_id),))
        row = conn.execute("SELECT * FROM diplomatic_alias WHERE id = ?",
                           (int(alias_id),)).fetchone()
        if row is None:
            raise ValueError("Alias not found.")
        return dict(row)


def remove_alias(alias_id: int, path=None) -> None:
    with db.connect(path) as conn:
        conn.execute("DELETE FROM diplomatic_alias WHERE id = ?", (int(alias_id),))


def add_member(campaign_id: int, identity_id: int, nation_name: str,
               confirmed: bool = False, source: str = "proposal", path=None) -> dict:
    member = _norm(nation_name)[:120]
    if not member:
        raise ValueError("A nation name is required.")
    identity = get_identity(identity_id, path=path)
    if not identity or int(identity["campaign_id"]) != int(campaign_id):
        raise ValueError("Identity not found in this campaign.")
    with db.connect(path) as conn:
        existing = conn.execute(
            "SELECT * FROM diplomatic_member WHERE identity_id = ? AND normalized_name = ?",
            (int(identity_id), _key(member))).fetchone()
        if existing:
            if confirmed and not existing["confirmed"]:
                conn.execute("UPDATE diplomatic_member SET confirmed = 1 WHERE id = ?",
                             (existing["id"],))
            row = conn.execute("SELECT * FROM diplomatic_member WHERE id = ?",
                               (existing["id"],)).fetchone()
            return dict(row)
        cur = conn.execute(
            "INSERT INTO diplomatic_member (campaign_id, identity_id, nation_name, "
            "normalized_name, confirmed, source, created_at) VALUES (?,?,?,?,?,?,?)",
            (int(campaign_id), int(identity_id), member, _key(member),
             1 if confirmed else 0, _norm(source) or "proposal", _now()))
        row = conn.execute("SELECT * FROM diplomatic_member WHERE id = ?",
                           (cur.lastrowid,)).fetchone()
        return dict(row)


def confirm_member(member_id: int, path=None) -> dict:
    with db.connect(path) as conn:
        conn.execute("UPDATE diplomatic_member SET confirmed = 1 WHERE id = ?", (int(member_id),))
        row = conn.execute("SELECT * FROM diplomatic_member WHERE id = ?",
                           (int(member_id),)).fetchone()
        if row is None:
            raise ValueError("Member link not found.")
        return dict(row)


def remove_member(member_id: int, path=None) -> None:
    with db.connect(path) as conn:
        conn.execute("DELETE FROM diplomatic_member WHERE id = ?", (int(member_id),))


def _resolved_dict(identity: dict, via: str) -> dict:
    names = {identity["canonical_name"], identity["canonical_name"].casefold()}
    for alias in identity.get("aliases", []):
        if alias.get("confirmed"):
            names.add(alias["alias"])
            names.add(alias["alias"].casefold())
    for member in identity.get("members", []):
        if member.get("confirmed"):
            names.add(member["nation_name"])
            names.add(member["nation_name"].casefold())
    return {
        "status": "confirmed", "identity_id": identity["id"],
        "canonical_name": identity["canonical_name"], "kind": identity["kind"],
        "role": identity["role"], "via": via,
        "aliases": sorted(name for name in names if name),
        "members": [m["nation_name"] for m in identity.get("members", []) if m.get("confirmed")],
    }


def resolve_name(campaign_id: int, name: str, path=None) -> dict:
    """Resolve a nation/coalition name using only confirmed links."""
    raw = _norm(name)
    low = _key(raw)
    empty = {"status": "unknown", "identity_id": None, "canonical_name": "",
             "kind": None, "role": None, "via": None, "aliases": [], "members": []}
    if not raw:
        return empty
    all_ids = identities(campaign_id, include_unconfirmed=True, path=path)
    pending = []
    for identity in all_ids:
        confirmed = bool(identity.get("confirmed"))
        if identity["normalized_name"] == low:
            if confirmed:
                return _resolved_dict(identity, "canonical")
            pending.append(identity["canonical_name"])
        for alias in identity.get("aliases", []):
            if alias["normalized_alias"] == low:
                if alias.get("confirmed") and confirmed:
                    return _resolved_dict(identity, "alias")
                pending.append(f"{alias['alias']} -> {identity['canonical_name']}")
        for member in identity.get("members", []):
            if member["normalized_name"] == low:
                if member.get("confirmed") and confirmed:
                    return _resolved_dict(identity, "member")
                pending.append(f"{member['nation_name']} -> {identity['canonical_name']}")
    if pending:
        return {**empty, "status": "needs_confirmation", "candidate": pending[0]}
    return empty


def identity_aliases(campaign_id: int, text: str, path=None) -> set[str]:
    """All confirmed names of identities mentioned in ``text``."""
    low = _key(text)
    out: set[str] = set()
    if not low:
        return out
    for identity in identities(campaign_id, include_unconfirmed=False, path=path):
        names = {identity["canonical_name"].casefold(), identity["normalized_name"]}
        names |= {alias["alias"].casefold() for alias in identity.get("aliases", [])
                  if alias.get("confirmed")}
        members = {member["nation_name"].casefold() for member in identity.get("members", [])
                   if member.get("confirmed")}
        all_names = names | members
        if any(len(name) >= 3 and name in low for name in all_names):
            out |= {name for name in all_names if name}
            out.add(identity["canonical_name"])
    return out


def pending_alias_names(campaign_id: int, path=None) -> list[str]:
    out = []
    for identity in identities(campaign_id, include_unconfirmed=True, path=path):
        if not identity.get("confirmed"):
            out.append(identity["canonical_name"])
        for alias in identity.get("aliases", []):
            if not alias.get("confirmed"):
                out.append(f"{alias['alias']} -> {identity['canonical_name']}")
        for member in identity.get("members", []):
            if not member.get("confirmed"):
                out.append(f"{member['nation_name']} -> {identity['canonical_name']}")
    return out


def identity_lines(campaign_id: int, path=None) -> list[str]:
    rows = identities(campaign_id, include_unconfirmed=True, path=path)
    if not rows:
        return ["No diplomatic identities recorded."]
    lines = []
    for item in rows:
        state = "confirmed" if item["confirmed"] else "needs player confirmation"
        aliases = ", ".join(alias["alias"] for alias in item.get("aliases", [])) or "-"
        members = ", ".join(member["nation_name"] for member in item.get("members", [])) or "-"
        lines.append(f"{item['canonical_name']} ({item['kind']}, {item['role']}, {state}) "
                     f"| aliases: {aliases} | members: {members}")
    return lines


# ------------------------------------------------------------- classification

def _latest_diplomacy(campaign_id: int, names: set[str], path=None) -> dict | None:
    wanted = {_key(name) for name in names if _key(name)}
    if not wanted:
        return None
    for row in intel.records(campaign_id, kind="diplomacy", include_stale=False,
                             limit=1000, path=path):
        subject = _key(row.get("subject"))
        if subject in wanted or any(len(name) >= 3 and name in subject for name in wanted):
            return row
    return None


def _active_agreements(campaign_id: int, path=None) -> list[dict]:
    try:
        from . import command
        return [item for item in command.agreements(campaign_id, path=path)
                if item.get("status") == "active"]
    except Exception:                     # noqa: BLE001 - classification must still work
        return []


def classify_side(campaign_id: int, owner: str = "", relation: str = "",
                  path=None) -> tuple[str, str]:
    """Return (friendly|allied|neutral|hostile|unknown, basis)."""
    rel = _key(relation)
    if rel in ("self", "friendly", "own", "player"):
        return "friendly", "relation shown as friendly/own"
    if rel in ("ally", "allied", "alliance"):
        return "allied", "relation shown as allied"
    if rel in ("neutral", "peace"):
        return "neutral", f"relation shown as {rel}"
    if rel in ("enemy", "hostile", "war"):
        return "hostile", f"official relation shown as {rel}"
    name = _norm(owner)
    if not name:
        return "unknown", "no owner or relation is visible"
    resolved = resolve_name(campaign_id, name, path=path)
    if resolved["status"] == "confirmed":
        if resolved["role"] == "own":
            return "friendly", f"confirmed identity {resolved['canonical_name']}"
        if resolved["role"] == "partner":
            return "allied", f"confirmed partner identity {resolved['canonical_name']}"
        name = resolved["canonical_name"]
    names = {name} | identity_aliases(campaign_id, name, path=path)
    try:
        from . import command
        status = command.protection_status(campaign_id, name, path=path)
        if status.get("protected") and not status.get("verified_violation"):
            source = status.get("source") or {}
            return "allied", f"active player agreement with {source.get('counterparty', name)}"
    except Exception:                     # noqa: BLE001
        pass
    diplomacy = _latest_diplomacy(campaign_id, names, path=path)
    if diplomacy:
        value = _key(diplomacy.get("value"))
        if value in ("war", "enemy", "hostile"):
            return "hostile", f"official diplomacy record shows {value}"
        if value in ("alliance",):
            return "allied", "official diplomacy record shows alliance"
        if value in ("peace", "neutral", "right_of_way", "shared_map"):
            return "neutral", f"official diplomacy record shows {value}"
    return "unknown", "no confirmed relation; capability is not hostile intent"


# --------------------------------------------------------------- army memory

def _army_to_dict(row) -> dict:
    item = dict(row)
    unit_types = []
    try:
        unit_types = json.loads(item.get("unit_types") or "[]")
    except (json.JSONDecodeError, TypeError):
        unit_types = []
    item["unit_types"] = unit_types if isinstance(unit_types, list) else []
    try:
        stats = json.loads(item.get("combat_stats") or "{}")
    except (json.JSONDecodeError, TypeError):
        stats = {}
    item["combat_stats"] = stats if isinstance(stats, dict) else {}
    try:
        uncertain = json.loads(item.get("uncertain_fields") or "[]")
    except (json.JSONDecodeError, TypeError):
        uncertain = []
    item["uncertain_fields"] = [str(value) for value in uncertain] if isinstance(uncertain, list) else []
    item["ocr_notes"] = item.get("ocr_notes") or ""
    item["coalition"] = item.get("coalition") or ""
    item["terrain"] = item.get("terrain") or ""
    item["display_name"] = (f"#{item['army_id']} {item['name']}".strip()
                            if item.get("army_id") else (item.get("name") or "Unknown army"))
    item["last_known_location"] = item.get("location") or item.get("last_known_location") or ""
    item["not_destroyed"] = True
    item["missing_composition"] = not bool(item.get("unit_types")) and item.get(
        "source_kind") in ("army_panel", "vision", "manual", "army_detail")
    item["confirmed"] = bool(item.get("confirmed"))
    missing: list[str] = []
    if not item.get("owner"):
        missing.append("owner")
    if not item.get("coalition"):
        missing.append("coalition")
    if not item["unit_types"]:
        missing.append("composition")
    else:
        if any(not int(unit.get("count") or 0) for unit in item["unit_types"]):
            missing.append("unit quantities")
        if any(unit.get("level") is None for unit in item["unit_types"]):
            missing.append("unit levels")
    if item.get("health_percent") is None and item.get("health_current") is None:
        missing.append("health")
    if item.get("speed") is None:
        missing.append("speed")
    if not item.get("terrain"):
        missing.append("terrain")
    if not item.get("combat_stats"):
        missing.append("combat stats")
    item["missing_fields"] = missing
    item["detailed"] = bool(
        item["unit_types"]
        and all(int(unit.get("count") or 0) > 0 for unit in item["unit_types"])
        and all(unit.get("level") is not None for unit in item["unit_types"])
    )
    if item.get("confidence") is None:
        item["confidence_label"] = "Low"
    elif float(item["confidence"]) >= 0.8:
        item["confidence_label"] = "High"
    elif float(item["confidence"]) >= 0.55:
        item["confidence_label"] = "Moderate"
    else:
        item["confidence_label"] = "Low"
    return item


def _decorate_army(item: dict, now: datetime, stale_after_hours: float) -> dict:
    age = _age_hours(item.get("last_seen_at"), now)
    fresh = age is not None and age <= stale_after_hours and item.get("presence") == "visible"
    item["age_hours"] = round(age, 2) if age is not None else None
    item["freshness"] = "current" if fresh else "outdated"
    item["is_current"] = fresh
    if item.get("location"):
        item["last_known_location"] = item["location"]
    return item


def _history(conn, campaign_id: int, record_id: int, track_key: str, observed_at: str,
             action: str, changes: dict, snapshot: dict, confidence: float, source: str) -> None:
    conn.execute(
        "INSERT INTO military_history (campaign_id, army_record_id, track_key, observed_at, "
        "action, changes, snapshot, confidence, source) VALUES (?,?,?,?,?,?,?,?,?)",
        (int(campaign_id), int(record_id), track_key, observed_at, action,
         _json(changes), _json(snapshot), float(confidence or 0.5), source or ""))


def _unit_map(units: list[dict]) -> dict[str, float]:
    counts: dict[str, float] = {}
    for unit in units or []:
        if not isinstance(unit, dict):
            continue
        name = _norm(unit.get("type") or unit.get("name"))
        if not name:
            continue
        counts[name] = counts.get(name, 0.0) + float(_float(unit.get("count")) or 0.0)
    return counts


def _composition_events(old_units: list[dict], new_units: list[dict]) -> dict:
    """Classify a composition change from visible unit rows only."""
    old_counts = _unit_map(old_units)
    new_counts = _unit_map(new_units)
    if not old_counts and new_counts:
        return {"revealed": sorted(new_counts), "reinforcements": [], "losses": [],
                "removed": [], "level_changes": []}
    reinforcements, losses, added, removed = [], [], [], []
    for name in sorted(set(old_counts) | set(new_counts)):
        before = old_counts.get(name, 0.0)
        after = new_counts.get(name, 0.0)
        if after > before:
            entries = [{"type": name, "delta": after - before}]
            if before <= 0:
                added.append({"type": name, "count": after})
            reinforcements.extend(entries)
        elif after < before:
            entries = [{"type": name, "delta": before - after}]
            losses.extend(entries)
            if after <= 0:
                removed.append({"type": name, "was": before})
    level_changes = []
    old_levels = {_norm(u.get("type")): u.get("level") for u in old_units or []
                  if isinstance(u, dict)}
    for unit in new_units or []:
        if not isinstance(unit, dict):
            continue
        name = _norm(unit.get("type"))
        before = old_levels.get(name)
        after = unit.get("level")
        if before is not None and after is not None and before != after:
            level_changes.append({"type": name, "from": before, "to": after})
    return {"reinforcements": reinforcements, "losses": losses, "added": added,
            "removed": removed, "level_changes": level_changes, "revealed": []}


def _normalise_item(row: dict, campaign_id: int, defaults: dict) -> dict:
    army_id = re.sub(r"^[xX]\s*", "", _norm(row.get("army_id") or row.get("id")))[:30]
    name = _norm(row.get("name"))[:160]
    if not army_id and not name:
        return {}
    if not name:
        name = f"Army {army_id}"
    owner = _norm(row.get("owner"))[:120]
    coalition = _norm(row.get("coalition"))[:120]
    relation = _norm(row.get("relation") or row.get("classification") or "")
    side = _key(row.get("side"))
    side_basis = _norm(row.get("side_basis"))
    if side not in SIDES:
        side, side_basis = classify_side(campaign_id, owner, relation=relation)
    if not side_basis:
        side_basis = _norm(row.get("relation_basis"))
    owner_identity_id = None
    if owner:
        try:
            resolved = resolve_name(campaign_id, owner)
            if resolved.get("status") == "confirmed":
                owner_identity_id = resolved.get("identity_id")
                if not coalition and resolved.get("kind") == "coalition":
                    coalition = resolved.get("canonical_name") or ""
        except Exception:                 # noqa: BLE001 - classification must still work
            pass
    source_kind = _norm(row.get("source_kind") or defaults.get("source_kind") or "army_panel")
    track_key = _norm(row.get("track_key"))
    if not track_key:
        if source_kind == "map_counter":
            track_key = _norm(row.get("track_key"))
        elif army_id:
            track_key = f"panel:{army_id}"
        else:
            track_key = f"panel:name:{_key(owner)}:{_key(name)}"
    confirmed = bool(row.get("confirmed"))
    uncertain_fields = []
    if isinstance(row.get("uncertain_fields"), list):
        uncertain_fields.extend(_norm(item) for item in row["uncertain_fields"] if _norm(item))
    elif isinstance(row.get("uncertain_fields"), str):
        try:
            loaded = json.loads(row["uncertain_fields"])
            if isinstance(loaded, list):
                uncertain_fields.extend(_norm(item) for item in loaded if _norm(item))
        except (json.JSONDecodeError, TypeError):
            pass
    ocr_notes = []
    if row.get("ocr_notes"):
        ocr_notes.append(_norm(row["ocr_notes"])[:1200])
    unit_types = row.get("unit_types") or row.get("units") or []
    clean_units = []
    if isinstance(unit_types, list):
        for unit in unit_types:
            if not isinstance(unit, dict):
                continue
            unit_name = _norm(unit.get("type") or unit.get("name"))[:60]
            if not unit_name:
                continue
            canonical = validation.match_unit_name(unit_name) or unit_name
            count = _float(unit.get("count"))
            level = _float(unit.get("level"))
            hp_pct = _float(unit.get("hp_percent"))
            if hp_pct is not None and not (0 <= hp_pct <= 100):
                hp_pct = None
                if "unit_health" not in uncertain_fields:
                    uncertain_fields.append("unit_health")
            clean_units.append({
                "type": canonical,
                "count": int(count) if count is not None and count >= 0 else 0,
                "level": int(level) if level is not None and 1 <= level <= 10 else None,
                "hp_percent": hp_pct,
            })
    fraction = _norm(row.get("unit_fraction_text"))[:24]
    unit_count = _float(row.get("unit_count"))
    unit_capacity = _float(row.get("unit_capacity"))
    if fraction and "/" in fraction and unit_count is None:
        parts = fraction.split("/", 1)
        unit_count = _float(parts[0])
        unit_capacity = _float(parts[1])
    health_current = _float(row.get("health_current"))
    health_max = _float(row.get("health_max"))
    health_percent = _float(row.get("health_percent"))
    if health_current is not None or health_max is not None:
        health, health_note = validation.validate_health_pair(health_current, health_max)
        if health.get("health_max") is not None:
            health_current = health["health_current"]
            health_max = health["health_max"]
            health_percent = health["health_percent"]
        else:
            health_current = health_max = None
            if health_percent is None or not (0 <= health_percent <= 100):
                health_percent = None
            if health_note:
                ocr_notes.append(health_note)
                if "health" not in uncertain_fields:
                    uncertain_fields.append("health")
    elif health_percent is not None and not (0 <= health_percent <= 100):
        ocr_notes.append(f"health percent {health_percent:g} is outside 0-100; left blank")
        health_percent = None
        if "health" not in uncertain_fields:
            uncertain_fields.append("health")
    speed = _float(row.get("speed"))
    if speed is not None and not confirmed:
        checked_speed, speed_note = validation.validate_speed(speed)
        if checked_speed is None:
            if speed_note:
                ocr_notes.append(speed_note + "; left blank")
            if "speed" not in uncertain_fields:
                uncertain_fields.append("speed")
            speed = None
    arrival_text = _norm(row.get("arrival_text") or row.get("arrival_estimate"))[:40]
    arrival_seconds = row.get("arrival_seconds")
    if arrival_seconds is None and arrival_text:
        match = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", arrival_text)
        if match:
            arrival_seconds = (int(match.group(1)) * 3600 + int(match.group(2)) * 60
                               + int(match.group(3) or 0))
    if arrival_seconds is not None:
        try:
            arrival_seconds = int(arrival_seconds)
        except (TypeError, ValueError):
            arrival_seconds = None
    confidence = _float(row.get("confidence"))
    if confidence is None:
        confidence = 0.6
    evidence_class = _norm(row.get("evidence_class")) or ("manual" if confirmed else "observed")
    stats_source = row.get("combat_stats")
    combat_stats: dict = {}
    if isinstance(stats_source, str):
        try:
            stats_source = json.loads(stats_source)
        except (TypeError, json.JSONDecodeError):
            stats_source = {}
    if isinstance(stats_source, dict):
        for key, value in stats_source.items():
            clean_key = _norm(key).lower().replace(" ", "_")[:40]
            if not clean_key:
                continue
            number = _float(value)
            combat_stats[clean_key] = number if number is not None else _norm(value)[:60]
    terrain = _norm(row.get("terrain") or row.get("terrain_type"))[:60].lower()
    terrain_modifier = _float(row.get("terrain_modifier"))
    speed_modifier = _float(row.get("speed_modifier"))
    return {
        "track_key": track_key, "source_kind": source_kind, "army_id": army_id,
        "name": name, "owner": owner, "owner_identity_id": owner_identity_id,
        "coalition": coalition, "side": side, "side_basis": side_basis[:220],
        "status": _norm(row.get("status") or row.get("combat_status"))[:60],
        "location": _norm(row.get("location") or row.get("province"))[:120],
        "destination": _norm(row.get("destination"))[:120],
        "arrival_text": arrival_text, "arrival_seconds": arrival_seconds,
        "unit_fraction_text": fraction, "unit_count": unit_count,
        "unit_capacity": unit_capacity, "health_current": health_current,
        "health_max": health_max, "health_percent": health_percent,
        "speed": speed, "condition_percent": _float(row.get("condition_percent")),
        "strength_value": _float(row.get("strength_value")),
        "counter_count": _float(row.get("counter_count")),
        "terrain": terrain, "terrain_modifier": terrain_modifier,
        "speed_modifier": speed_modifier, "combat_stats": combat_stats,
        "unit_types": clean_units,
        "uncertain_fields": list(dict.fromkeys(uncertain_fields)),
        "ocr_notes": "; ".join(dict.fromkeys(note for note in ocr_notes if note))[:2000],
        "confidence": min(1.0, max(0.0, confidence)),
        "evidence_class": evidence_class, "confirmed": 1 if confirmed else 0,
        "notes": _norm(row.get("notes"))[:500],
    }


def _decode_json(value, fallback):
    try:
        loaded = json.loads(value) if isinstance(value, str) else value
        return loaded if isinstance(loaded, type(fallback)) else fallback
    except (json.JSONDecodeError, TypeError):
        return fallback


def _history_value(field, value):
    if field == "unit_types":
        return _decode_json(value, [])
    if field == "combat_stats":
        return _decode_json(value, {})
    if field == "uncertain_fields":
        return _decode_json(value, [])
    return value


def _upsert_armies(campaign_id: int, items: list[dict], observed_at: str, source: str,
                   screen: str, provenance: dict | None, path=None) -> dict:
    added = updated = unchanged = conflicts = 0
    records: list[dict] = []
    batch_ids: set[int] = set()
    pre_units: dict[int, list] = {}
    new_ids: list[int] = []
    with db.connect(path) as conn:
        for item in items:
            if not item:
                continue
            track_key = item["track_key"]
            existing = conn.execute(
                "SELECT * FROM military_army WHERE campaign_id = ? AND track_key = ?",
                (int(campaign_id), track_key)).fetchone()
            if existing is None and not item.get("army_id") and item.get("name"):
                candidates = conn.execute(
                    "SELECT * FROM military_army WHERE campaign_id = ? AND source_kind != 'map_counter'",
                    (int(campaign_id),)).fetchall()
                wanted_name = _key(item["name"])
                wanted_owner = _key(item.get("owner"))
                matches = []
                for candidate in candidates:
                    if _key(candidate["name"]) != wanted_name:
                        continue
                    if wanted_owner and candidate["owner"] and _key(candidate["owner"]) != wanted_owner:
                        continue
                    matches.append(candidate)
                if len(matches) == 1:
                    existing = matches[0]
                    track_key = existing["track_key"]
                    item["track_key"] = track_key
            values = {
                "army_id": item["army_id"], "name": item["name"], "owner": item["owner"],
                "owner_identity_id": item.get("owner_identity_id"),
                "coalition": item["coalition"], "side": item["side"],
                "side_basis": item["side_basis"], "status": item["status"],
                "location": item["location"], "destination": item["destination"],
                "arrival_text": item["arrival_text"], "arrival_seconds": item["arrival_seconds"],
                "unit_fraction_text": item["unit_fraction_text"],
                "unit_count": item["unit_count"], "unit_capacity": item["unit_capacity"],
                "health_current": item["health_current"], "health_max": item["health_max"],
                "health_percent": item["health_percent"], "speed": item["speed"],
                "condition_percent": item["condition_percent"],
                "strength_value": item["strength_value"],
                "counter_count": item["counter_count"], "terrain": item["terrain"],
                "terrain_modifier": item["terrain_modifier"],
                "speed_modifier": item["speed_modifier"],
                "combat_stats": _json(item["combat_stats"]),
                "unit_types": _json(item["unit_types"]),
                "uncertain_fields": _json(item["uncertain_fields"]),
                "ocr_notes": item["ocr_notes"], "confidence": item["confidence"],
                "evidence_class": item["evidence_class"], "confirmed": item["confirmed"],
                "notes": item["notes"],
            }
            if existing:
                old = dict(existing)
                if old.get("last_seen_at") and observed_at < old["last_seen_at"]:
                    # An older observation must not replace fresher intelligence.
                    unchanged += 1
                    records.append(_army_to_dict(existing))
                    continue
                kept_notes = []
                old_units = _decode_json(old.get("unit_types"), [])
                old_stats = _decode_json(old.get("combat_stats"), {})
                # A summary list or a partial panel must not erase detail that is
                # remembered from an earlier observation.
                if not item["unit_types"] and old_units:
                    values["unit_types"] = old.get("unit_types") or "[]"
                    item["unit_types"] = old_units
                    kept_notes.append("composition kept from previous detailed observation")
                if not item["combat_stats"] and old_stats:
                    values["combat_stats"] = old.get("combat_stats") or "{}"
                    item["combat_stats"] = old_stats
                    uncertain = set(item["uncertain_fields"])
                    uncertain.add("combat_stats")
                    item["uncertain_fields"] = sorted(uncertain)
                    kept_notes.append("combat stats kept from previous observation")
                canonical_fields = {
                    "health_current": "health", "health_max": "health",
                    "health_percent": "health", "speed": "speed",
                    "condition_percent": "condition", "terrain_modifier": "terrain_modifier",
                    "speed_modifier": "speed_modifier", "strength_value": "strength",
                    "terrain": "terrain",
                }
                for field in _PRESERVE_WHEN_BLANK:
                    if field in ("unit_types", "combat_stats"):
                        continue
                    incoming = values.get(field)
                    old_value = old.get(field)
                    if (incoming is None or incoming == "") and old_value not in (None, ""):
                        values[field] = old_value
                        if field == "owner":
                            values["owner_identity_id"] = old.get("owner_identity_id")
                        if field in canonical_fields:
                            uncertain = set(item["uncertain_fields"])
                            uncertain.add(canonical_fields[field])
                            item["uncertain_fields"] = sorted(uncertain)
                            kept_notes.append(f"{field} not visible; kept previous value")
                        else:
                            kept_notes.append(f"{field} kept from previous observation")
                if kept_notes:
                    item["confidence"] = round(max(0.2, float(item["confidence"]) - 0.05), 3)
                    values["confidence"] = item["confidence"]
                if item["uncertain_fields"]:
                    values["uncertain_fields"] = _json(item["uncertain_fields"])
                note_parts = [part for part in (item.get("ocr_notes"), "; ".join(kept_notes)) if part]
                if note_parts:
                    item["ocr_notes"] = "; ".join(note_parts)[:2000]
                    values["ocr_notes"] = item["ocr_notes"]
                changes = {}
                for field in _COMPARE_FIELDS:
                    before = old.get(field)
                    after = values.get(field) if field in values else old.get(field)
                    if field == "unit_types":
                        if (before or "[]") != (after or "[]"):
                            changes[field] = [_history_value(field, before),
                                              _history_value(field, after)]
                    elif before != after:
                        changes[field] = [_history_value(field, before),
                                          _history_value(field, after)]
                # Never silently overwrite a manually confirmed army record.
                if old.get("confirmed") and not item["confirmed"] and changes:
                    conn.execute(
                        "UPDATE military_army SET last_seen_at = ?, presence = 'visible', "
                        "updated_at = ? WHERE id = ?", (observed_at, _now(), old["id"]))
                    _history(conn, campaign_id, old["id"], track_key, observed_at,
                             "conflict_observed", changes, old, item["confidence"], source)
                    conflicts += 1
                    records.append(_army_to_dict(conn.execute(
                        "SELECT * FROM military_army WHERE id = ?", (old["id"],)).fetchone()))
                    continue
                if changes:
                    keys = set(changes)
                    if keys & {"location", "destination", "arrival_text", "arrival_seconds"}:
                        action = "moved"
                    elif keys & {"unit_fraction_text", "unit_count", "unit_capacity", "unit_types"}:
                        action = "composition_changed"
                    elif keys & {"health_current", "health_max", "health_percent",
                                   "condition_percent", "status"}:
                        action = "condition_changed"
                    else:
                        action = "updated"
                    assignments = ", ".join(f"{key} = ?" for key in values)
                    conn.execute(
                        f"UPDATE military_army SET {assignments}, last_seen_at = ?, "
                        "first_seen_at = first_seen_at, presence = 'visible', revision = revision + 1, "
                        "updated_at = ?, source = COALESCE(NULLIF(?, ''), source), screen = ? "
                        "WHERE id = ?",
                        (*values.values(), observed_at, _now(), source or "", screen or "",
                         old["id"]))
                    new = conn.execute("SELECT * FROM military_army WHERE id = ?",
                                       (old["id"],)).fetchone()
                    new_dict = _army_to_dict(new)
                    _history(conn, campaign_id, old["id"], track_key, observed_at,
                             action, changes, new_dict, item["confidence"], source)
                    if "unit_types" in changes:
                        events = _composition_events(old_units, item["unit_types"])
                        if any(events.get(key) for key in ("reinforcements", "losses", "added",
                                                                   "removed", "level_changes", "revealed")):
                            _history(conn, campaign_id, old["id"], track_key, observed_at,
                                     "composition_event", events, new_dict, item["confidence"],
                                     source)
                            pre_units[old["id"]] = old_units
                    updated += 1
                    records.append(new_dict)
                    batch_ids.add(old["id"])
                else:
                    conn.execute(
                        "UPDATE military_army SET last_seen_at = ?, presence = 'visible', "
                        "updated_at = ? WHERE id = ?", (observed_at, _now(), old["id"]))
                    unchanged += 1
                    records.append(_army_to_dict(conn.execute(
                        "SELECT * FROM military_army WHERE id = ?", (old["id"],)).fetchone()))
                    batch_ids.add(old["id"])
            else:
                now = _now()
                cur = conn.execute(
                    "INSERT INTO military_army (campaign_id, track_key, source_kind, army_id, "
                    "name, owner, owner_identity_id, coalition, side, side_basis, status, location, "
                    "destination, arrival_text, arrival_seconds, unit_fraction_text, unit_count, "
                    "unit_capacity, health_current, health_max, health_percent, speed, "
                    "condition_percent, strength_value, counter_count, terrain, terrain_modifier, "
                    "speed_modifier, combat_stats, unit_types, uncertain_fields, ocr_notes, "
                    "confidence, evidence_class, confirmed, presence, last_seen_at, first_seen_at, "
                    "source, screen, notes, provenance, revision, created_at, updated_at) VALUES "
                    "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, "
                    "'visible', ?,?,?,?,?,?,1,?,?)",
                    (int(campaign_id), track_key, item["source_kind"], item["army_id"],
                     item["name"], item["owner"], item.get("owner_identity_id"),
                     item["coalition"], item["side"], item["side_basis"], item["status"],
                     item["location"], item["destination"], item["arrival_text"],
                     item["arrival_seconds"], item["unit_fraction_text"], item["unit_count"],
                     item["unit_capacity"], item["health_current"], item["health_max"],
                     item["health_percent"], item["speed"], item["condition_percent"],
                     item["strength_value"], item["counter_count"], item["terrain"],
                     item["terrain_modifier"], item["speed_modifier"], values["combat_stats"],
                     values["unit_types"], values["uncertain_fields"], item["ocr_notes"],
                     item["confidence"], item["evidence_class"], item["confirmed"],
                     observed_at, observed_at, source or "", screen or "", item["notes"],
                     _json(provenance) if provenance else None, now, now))
                record_id = int(cur.lastrowid)
                new_dict = _army_to_dict(conn.execute(
                    "SELECT * FROM military_army WHERE id = ?", (record_id,)).fetchone())
                _history(conn, campaign_id, record_id, track_key, observed_at,
                         "confirmed" if item["confirmed"] else "observed", {},
                         new_dict, item["confidence"], source)
                if new_dict.get("unit_types"):
                    new_ids.append(record_id)
                added += 1
                records.append(new_dict)
                batch_ids.add(record_id)
        _detect_possible_split_merge(conn, campaign_id, observed_at, source, batch_ids,
                                     new_ids, pre_units, records)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (observed_at, campaign_id))
    return {"seen": len(items), "added": added, "updated": updated, "unchanged": unchanged,
            "conflicts": conflicts, "records": records}


def _detect_possible_split_merge(conn, campaign_id: int, observed_at: str, source: str,
                                 batch_ids: set[int], new_ids: list[int],
                                 pre_units: dict[int, list], records: list[dict]) -> None:
    """Emit conservative, evidence-only split/merge hints; never delete records."""
    if not batch_ids:
        return
    current = {int(record["id"]): record for record in records if record.get("id")}
    for record_id in new_ids:
        new_record = current.get(record_id)
        if not new_record or not new_record.get("unit_types"):
            continue
        new_types = {_norm(unit.get("type")).lower() for unit in new_record["unit_types"]
                     if _norm(unit.get("type"))}
        owner_key = _key(new_record.get("owner"))
        if not new_types or not owner_key:
            continue
        parent_candidates = []
        others = conn.execute(
            "SELECT * FROM military_army WHERE campaign_id = ? AND id != ? AND source_kind != 'map_counter'",
            (int(campaign_id), record_id)).fetchall()
        for row in others:
            if _key(row["owner"]) != owner_key:
                continue
            if row["presence"] not in (None, "", "visible"):
                continue
            other = _army_to_dict(row)
            other_types = {_norm(unit.get("type")).lower()
                           for unit in other.get("unit_types") or [] if _norm(unit.get("type"))}
            if not other_types:
                continue
            if new_types < other_types:
                parent_candidates.append((other, "possible_split",
                    f"New army shares owner {new_record.get('owner')} and only unit types "
                    f"already present in {other.get('display_name')}; this is a possible split, "
                    f"not confirmed."))
            elif other_types < new_types:
                parent_candidates.append((other, "possible_merge",
                    f"New army contains all visible unit types of {other.get('display_name')} "
                    f"({other.get('display_name')} may have merged into it); not confirmed."))
        if len(parent_candidates) == 1:
            other, action, reason = parent_candidates[0]
            evidence = {"possible": True, "other_army": other.get("display_name"),
                        "other_record_id": other.get("id"), "reason": reason}
            _history(conn, campaign_id, record_id, new_record.get("track_key"), observed_at,
                     action, evidence, new_record, new_record.get("confidence") or 0.5, source)
            _history(conn, campaign_id, int(other["id"]), other.get("track_key"), observed_at,
                     action, evidence, other, new_record.get("confidence") or 0.5, source)
    for record_id, old_units in pre_units.items():
        new_record = current.get(record_id)
        if not new_record or not new_record.get("unit_types"):
            continue
        old_counts = _unit_map(old_units)
        new_counts = _unit_map(new_record["unit_types"])
        if not old_counts or len(new_counts) <= 1 or len(old_counts) <= 1:
            continue
        lost = {name: old_counts[name] - new_counts.get(name, 0.0)
                for name in old_counts if old_counts[name] > new_counts.get(name, 0.0)}
        if not lost or any(new_counts.get(name, 0.0) > 0 for name in lost):
            continue
        owner_key = _key(new_record.get("owner"))
        new_for_owner = [other for other in current.values()
                         if int(other["id"]) in new_ids and other.get("owner")
                         and _key(other.get("owner")) == owner_key]
        if len(new_for_owner) == 1:
            child = new_for_owner[0]
            reason = (f"{new_record.get('display_name')} lost only unit types now present in "
                      f"{child.get('display_name')} (same owner); this is a possible split, "
                      f"not confirmed.")
            evidence = {"possible": True, "other_army": child.get("display_name"),
                        "other_record_id": child.get("id"), "reason": reason}
            _history(conn, campaign_id, record_id, new_record.get("track_key"), observed_at,
                     "possible_split", evidence, new_record, new_record.get("confidence") or 0.5, source)
            _history(conn, campaign_id, int(child["id"]), child.get("track_key"), observed_at,
                     "possible_split", evidence, child, new_record.get("confidence") or 0.5, source)
    # A merge needs evidence that the second army was not seen in this batch and
    # that both armies were visible before. It is still only a hint.
    unseen_new = [other for other in current.values()
                  if int(other["id"]) in new_ids and other.get("unit_types")]
    for child in unseen_new:
        if not child.get("owner"):
            continue
        old_others = conn.execute(
            "SELECT * FROM military_army WHERE campaign_id = ? AND id != ? AND presence = 'visible' "
            "AND source_kind != 'map_counter'", (int(campaign_id), int(child["id"]))).fetchall()
        candidates = []
        child_types = {_norm(u.get("type")).lower() for u in child["unit_types"]}
        for row in old_others:
            if int(row["id"]) in batch_ids:
                continue
            if _key(row["owner"]) != _key(child.get("owner")):
                continue
            other = _army_to_dict(row)
            other_types = {_norm(u.get("type")).lower() for u in other.get("unit_types") or []}
            if other_types and other_types <= child_types:
                candidates.append(other)
        if len(candidates) == 1:
            other = candidates[0]
            reason = (f"{child.get('display_name')} now contains all visible unit types of "
                      f"{other.get('display_name')}, which was not in this observation "
                      f"(same owner). Disappearance is not destruction; this is a possible merge, "
                      f"not confirmed.")
            evidence = {"possible": True, "other_army": other.get("display_name"),
                        "other_record_id": other.get("id"), "reason": reason}
            _history(conn, campaign_id, int(child["id"]), child.get("track_key"), observed_at,
                     "possible_merge", evidence, child, child.get("confidence") or 0.5, source)
            _history(conn, campaign_id, int(other["id"]), other.get("track_key"), observed_at,
                     "possible_merge", evidence, other, child.get("confidence") or 0.5, source)


def record_army_rows(campaign_id: int, rows: list[dict], observed_at: str | None = None,
                     source: str = "", screen: str = "army_info", path=None,
                     provenance: dict | None = None, default_side: str = "friendly",
                     side_basis: str = "Own ARMIES panel") -> dict:
    """Store rows read from an ARMIES list panel (or compatible caller data)."""
    stamp = observed_at or _now()
    items = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        prepared = dict(row)
        prepared.setdefault("source_kind", "army_panel")
        if not prepared.get("side"):
            prepared["side"] = default_side
            prepared["side_basis"] = side_basis
        if not prepared.get("side_basis"):
            prepared["side_basis"] = side_basis
        items.append(_normalise_item(prepared, campaign_id, {"source_kind": "army_panel"}))
    return _upsert_armies(campaign_id, [item for item in items if item], stamp, source,
                          screen, provenance, path=path)


def record_army_observation(campaign_id: int, army: dict, observed_at: str | None = None,
                            source: str = "", screen: str = "army_info", path=None,
                            provenance: dict | None = None) -> dict:
    """Record one army from a single-army panel or local vision result."""
    if not isinstance(army, dict):
        return {"seen": 0, "added": 0, "updated": 0, "unchanged": 0, "conflicts": 0,
                "records": []}
    prepared = dict(army)
    prepared.setdefault("source_kind", "vision")
    prepared.setdefault("location", army.get("province"))
    units = army.get("units") or army.get("unit_types") or []
    if units:
        prepared["unit_types"] = units
    if not prepared.get("track_key"):
        if prepared.get("army_id"):
            cleaned_id = re.sub(r"^[xX]\s*", "", _norm(prepared.get("army_id")))
            prepared["track_key"] = f"panel:{cleaned_id}"
        else:
            prepared["track_key"] = (f"army:{_key(army.get('owner'))}:"
                                     f"{_key(army.get('name') or army.get('province'))}")
    item = _normalise_item(prepared, campaign_id, {"source_kind": "vision"})
    if not item:
        return {"seen": 0, "added": 0, "updated": 0, "unchanged": 0, "conflicts": 0,
                "records": []}
    return _upsert_armies(campaign_id, [item], observed_at or _now(), source, screen,
                          provenance, path=path)


def record_map_counters(campaign_id: int, counters: list[dict],
                        observed_at: str | None = None, source: str = "",
                        screen: str = "strategic_map", path=None,
                        provenance: dict | None = None) -> dict:
    """Store visible map counters without double-counting across pans and zooms."""
    stamp = observed_at or _now()
    items = []
    used_keys: dict[str, int] = {}
    for counter in counters or []:
        count = _float(counter.get("count"))
        if count is None:
            continue
        province = _norm(counter.get("province"))[:120]
        nearest = _norm(counter.get("nearest_label"))[:120]
        if province:
            base_key = f"map:province:{_key(province)}:{int(count)}"
            location = province
        elif nearest:
            base_key = f"map:near:{_key(nearest)}:{int(count)}"
            location = ""
        else:
            box = counter.get("box") or [0, 0, 0, 0]
            cx = (box[0] + box[2] / 2.0) if len(box) == 4 else 0
            cy = (box[1] + box[3] / 2.0) if len(box) == 4 else 0
            base_key = f"map:unlocated:{int(count)}:{int(cx // 150)}:{int(cy // 150)}"
            location = ""
        # Two different counters with the same count in one view must not merge.
        ordinal = used_keys.get(base_key, 0) + 1
        used_keys[base_key] = ordinal
        track_key = base_key if ordinal == 1 else f"{base_key}#{ordinal}"
        notes = "visible map counter; owner, unit type and hostile intent are not shown"
        if province:
            notes += f"; associated province {province}"
        elif nearest:
            notes += f"; near label {nearest} but not associated"
        else:
            notes += "; no province label near it"
        prepared = {
            "track_key": track_key, "source_kind": "map_counter",
            "name": f"Map counter x{int(count)}" if count == int(count) else f"Map counter x{count:g}",
            "owner": "", "side": "unknown", "side_basis": "map counter; side is not visible",
            "location": location, "counter_count": count,
            "confidence": _float(counter.get("confidence")) or 0.5,
            "notes": notes, "unit_types": [], "evidence_class": "observed",
        }
        items.append(_normalise_item(prepared, campaign_id, {"source_kind": "map_counter"}))
    return _upsert_armies(campaign_id, [item for item in items if item], stamp, source,
                          screen, provenance, path=path)


def armies(campaign_id: int, include_outdated: bool = True, stale_after_hours: float = DEFAULT_STALE_HOURS,
           now: datetime | None = None, path=None, source_kind: str | None = None,
           side: str | None = None) -> list[dict]:
    """Return remembered armies for one campaign with current/outdated status."""
    moment = now or _now_dt()
    sql = "SELECT * FROM military_army WHERE campaign_id = ?"
    args: list = [int(campaign_id)]
    if source_kind:
        sql += " AND source_kind = ?"
        args.append(source_kind)
    if side:
        sql += " AND side = ?"
        args.append(side)
    sql += " ORDER BY CASE side WHEN 'hostile' THEN 0 WHEN 'unknown' THEN 1 WHEN 'neutral' THEN 2 ELSE 3 END, last_seen_at DESC, id DESC"
    with db.connect(path) as conn:
        rows = [_army_to_dict(row) for row in conn.execute(sql, args).fetchall()]
    out = []
    for item in rows:
        item = _decorate_army(item, moment, stale_after_hours)
        if include_outdated or item["freshness"] == "current":
            out.append(item)
    return out


def army_history(campaign_id: int, record_id: int | None = None, limit: int = 100,
                 path=None) -> list[dict]:
    sql = "SELECT * FROM military_history WHERE campaign_id = ?"
    args: list = [int(campaign_id)]
    if record_id is not None:
        sql += " AND army_record_id = ?"
        args.append(int(record_id))
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with db.connect(path) as conn:
        out = []
        for row in conn.execute(sql, args).fetchall():
            item = dict(row)
            for key in ("changes", "snapshot"):
                try:
                    item[key] = json.loads(item.get(key) or "{}")
                except (json.JSONDecodeError, TypeError):
                    item[key] = {}
            out.append(item)
        return out


def get_army(record_id: int, path=None) -> dict | None:
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM military_army WHERE id = ?",
                           (int(record_id),)).fetchone()
        if not row:
            return None
        return _decorate_army(_army_to_dict(row), _now_dt(), DEFAULT_STALE_HOURS)


def manual_add_army(campaign_id: int, fields: dict, path=None) -> dict:
    """Add a player-confirmed army view (for example from the individual army panel)."""
    fields = dict(fields or {})
    army_id = _norm(fields.get("army_id"))[:30]
    name = _norm(fields.get("name"))[:160]
    if not army_id and not name:
        raise ValueError("An army name or ID is required.")
    army_key = re.sub(r"^[xX]\s*", "", army_id)
    if not fields.get("track_key"):
        fields["track_key"] = (f"panel:{army_key}" if army_key
                               else f"manual:name:{_key(name)}")
    fields.update({"confirmed": True, "evidence_class": "manual", "source_kind":
                   fields.get("source_kind") or "manual"})
    if not fields.get("side"):
        side, basis = classify_side(campaign_id, fields.get("owner") or "",
                                    relation=fields.get("relation") or "", path=path)
        fields["side"] = side
        fields["side_basis"] = basis
    result = record_army_rows(campaign_id, [fields], source=fields.get("source") or "manual entry",
                              screen=fields.get("screen") or "manual", path=path,
                              default_side=fields["side"], side_basis=fields.get("side_basis") or "")
    return result["records"][0] if result["records"] else {}


def parse_composition_text(text: str) -> list[dict]:
    """Parse hand-entered composition lines such as 'Medium Tank x4 L2 85%'.

    Lines may also be separated by semicolons. Quantities and levels are only
    taken from the text; missing levels stay None instead of being guessed.
    """
    units: list[dict] = []
    for raw in re.split(r"[\n;]+", text or ""):
        line = raw.strip()
        if not line:
            continue
        count = None
        level = None
        hp_pct = None
        work = line
        hp_match = re.search(r"(\d+(?:\.\d+)?)\s*%\s*$", work)
        if hp_match:
            hp_pct = float(hp_match.group(1))
            work = work[:hp_match.start()].strip()
        level_match = re.search(r"(?:\bL(?:vl|evel)?\s*|\blevel\s*)(\d+)\b", work, re.I)
        if level_match:
            level = int(level_match.group(1))
            work = (work[:level_match.start()] + " " + work[level_match.end():]).strip()
        count_match = re.search(r"(?:\bx\s*(\d+)\b|(\d+)\s*x\b)\s*$", work, re.I)
        if count_match:
            count = int(count_match.group(1) or count_match.group(2))
            work = work[:count_match.start()].strip()
        else:
            # Also accept 'x4' in the middle of the line.
            count_match = re.search(r"\bx\s*(\d+)\b", work, re.I)
            if count_match:
                count = int(count_match.group(1))
                work = (work[:count_match.start()] + " " + work[count_match.end():]).strip()
        name = " ".join(work.replace(",", " ").split()).strip()
        if not name:
            continue
        canonical = validation.match_unit_name(name) or name
        units.append({"type": canonical, "count": count if count is not None else 0,
                      "level": level, "hp_percent": hp_pct})
    return units


def update_army(record_id: int, path=None, **fields) -> dict:
    """Edit an army record by hand; it becomes player-confirmed."""
    allowed = set(_UNIT_FIELDS) | {"track_key", "presence", "notes", "owner"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Unknown army fields: {sorted(unknown)}")
    existing = get_army(record_id, path=path)
    if existing is None:
        raise ValueError("Army record not found.")
    merged = {key: existing.get(key) for key in _UNIT_FIELDS}
    merged["track_key"] = existing["track_key"]
    merged["notes"] = existing.get("notes") or ""
    for key, value in fields.items():
        merged[key] = value
        if key == "unit_types":
            merged["unit_types"] = value
    if fields:
        merged["uncertain_fields"] = [name for name in (existing.get("uncertain_fields") or [])
                                      if name not in fields]
    merged["confirmed"] = True
    merged["evidence_class"] = "manual"
    merged["ocr_notes"] = "" if fields else (existing.get("ocr_notes") or "")
    if "side" in fields and "side_basis" not in fields:
        merged["side_basis"] = "player-confirmed"
    item = _normalise_item(merged, int(existing["campaign_id"]), {"source_kind":
                            existing.get("source_kind") or "manual"})
    if not item:
        raise ValueError("Army update would leave no name or ID.")
    item["confirmed"] = 1
    item["evidence_class"] = "manual"
    now = _now()
    with db.connect(path) as conn:
        old = conn.execute("SELECT * FROM military_army WHERE id = ?", (int(record_id),)).fetchone()
        values = {
            "army_id": item["army_id"], "name": item["name"], "owner": item["owner"],
            "owner_identity_id": item.get("owner_identity_id"),
            "coalition": item["coalition"], "side": item["side"],
            "side_basis": item["side_basis"], "status": item["status"],
            "location": item["location"], "destination": item["destination"],
            "arrival_text": item["arrival_text"], "arrival_seconds": item["arrival_seconds"],
            "unit_fraction_text": item["unit_fraction_text"], "unit_count": item["unit_count"],
            "unit_capacity": item["unit_capacity"], "health_current": item["health_current"],
            "health_max": item["health_max"], "health_percent": item["health_percent"],
            "speed": item["speed"], "condition_percent": item["condition_percent"],
            "strength_value": item["strength_value"], "counter_count": item["counter_count"],
            "terrain": item["terrain"], "terrain_modifier": item["terrain_modifier"],
            "speed_modifier": item["speed_modifier"],
            "combat_stats": _json(item["combat_stats"]),
            "uncertain_fields": _json(item["uncertain_fields"]),
            "ocr_notes": item["ocr_notes"],
            "unit_types": _json(item["unit_types"]), "confidence": max(item["confidence"], 0.9),
            "evidence_class": "manual", "confirmed": 1, "notes": item["notes"],
        }
        assignments = ", ".join(f"{key} = ?" for key in values)
        conn.execute(
            f"UPDATE military_army SET {assignments}, revision = revision + 1, updated_at = ? "
            "WHERE id = ?", (*values.values(), now, int(record_id)))
        new = _army_to_dict(conn.execute("SELECT * FROM military_army WHERE id = ?",
                                         (int(record_id),)).fetchone())
        _history(conn, int(existing["campaign_id"]), int(record_id), existing["track_key"],
                 now, "manual_edit", {}, new, new["confidence"], "manual edit")
    return new


def confirm_army(record_id: int, path=None) -> dict:
    now = _now()
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM military_army WHERE id = ?",
                           (int(record_id),)).fetchone()
        if row is None:
            raise ValueError("Army record not found.")
        conn.execute("UPDATE military_army SET confirmed = 1, evidence_class = 'manual', "
                     "revision = revision + 1, updated_at = ? WHERE id = ?",
                     (now, int(record_id)))
        new = _army_to_dict(conn.execute("SELECT * FROM military_army WHERE id = ?",
                                         (int(record_id),)).fetchone())
        _history(conn, int(row["campaign_id"]), int(record_id), row["track_key"], now,
                 "confirmed", {}, new, new["confidence"], "player confirmation")
    return new


# ----------------------------------------------------------------- threats

def _unit_table(campaign_id: int, path=None) -> tuple[str, list[dict]]:
    with db.connect(path) as conn:
        row = conn.execute("SELECT game FROM campaign WHERE id = ?",
                           (int(campaign_id),)).fetchone()
        game = row["game"] if row else "call_of_war"
    ruleset = "cow-2.0-2026.12" if game != "supremacy_1914" else "s1914-2026.12"
    try:
        return ruleset, db.units_for(ruleset, "Allies", path=path)
    except Exception:                     # noqa: BLE001
        return ruleset, []


def _capability(item: dict, campaign_id: int, path=None) -> dict:
    units = item.get("unit_types") or []
    combat_hp = None
    if units:
        _ruleset, table = _unit_table(campaign_id, path)
        index = {}
        for unit in table:
            index.setdefault((unit.get("generic_name") or "").casefold(), unit)
        total = 0.0
        matched = 0
        for unit in units:
            name = (unit.get("type") or "").casefold()
            found = index.get(name)
            if found is None:
                found = next((row for key, row in index.items()
                              if name and (name in key or key in name)), None)
            if found:
                count = float(unit.get("count") or 0)
                total += float(found.get("hitpoints") or 0) * count
                matched += 1
        if matched:
            combat_hp = round(total, 1)
    counter = item.get("counter_count")
    strength = item.get("strength_value")
    unit_count = item.get("unit_count")
    score = None
    basis = []
    if combat_hp is not None:
        score = combat_hp
        basis.append(f"rules hitpoints ~{combat_hp:g} from visible units")
    elif counter is not None:
        score = float(counter) * 10.0
        basis.append(f"visible map counter x{counter:g}")
    elif strength is not None:
        score = float(strength)
        basis.append(f"visible army-list value {strength:g}")
    elif unit_count is not None:
        score = float(unit_count) * 10.0
        basis.append(f"visible unit fraction {unit_count:g}")
    if score is None:
        level = "Unknown"
        label = "Unquantified"
    elif score >= 250:
        level, label = "High", f"High capability ({'; '.join(basis)})"
    elif score >= 80:
        level, label = "Medium", f"Medium capability ({'; '.join(basis)})"
    else:
        level, label = "Low", f"Low capability ({'; '.join(basis)})"
    return {"level": level, "score": score, "label": label, "combat_hp": combat_hp,
            "basis": basis}


def assess_threats(campaign_id: int, state: dict | None = None, path=None,
                   stale_after_hours: float = DEFAULT_STALE_HOURS,
                   now: datetime | None = None) -> dict:
    """Assess observed forces, keeping capability separate from hostile intent."""
    moment = now or _now_dt()
    forces = armies(campaign_id, path=path, stale_after_hours=stale_after_hours, now=moment)
    try:
        from . import command
    except Exception:                     # noqa: BLE001
        command = None
    threats = []
    for item in forces:
        if item.get("side") == "friendly":
            continue
        text = " ".join(part for part in (item.get("owner"), item.get("name"),
                                          item.get("location"), item.get("destination")) if part)
        protection = {"protected": False}
        if command is not None:
            try:
                protection = command.protection_status(campaign_id, text, state=state, path=path)
            except Exception:             # noqa: BLE001
                protection = {"protected": False}
        names = {item.get("owner") or "", item.get("name") or "", item.get("location") or ""}
        if item.get("owner"):
            names |= identity_aliases(campaign_id, item["owner"], path=path)
        diplomacy = _latest_diplomacy(campaign_id, names, path=path)
        relation = _key((diplomacy or {}).get("value"))
        alerts = []
        try:
            if command is not None:
                alerts = command.alerts(campaign_id, path=path)
        except Exception:                 # noqa: BLE001
            alerts = []
        violation_alerts = [alert for alert in alerts if alert.get("kind") == "violation"
                            and any(name and name.casefold() in (alert.get("title") or "").casefold()
                                    or name and name.casefold() in (alert.get("detail") or "").casefold()
                                    for name in (item.get("owner"), item.get("name"))
                                    if name)]
        verified = protection.get("verified_violation") or any(
            alert.get("verification") == "verified" for alert in violation_alerts)
        suspected_alert = any(alert.get("verification") == "suspected" for alert in violation_alerts)
        broad_sources = protection.get("broad_sources") or []
        broad_protected = bool(broad_sources) and not verified and not protection.get("protected")
        if protection.get("protected") and not verified:
            side = "allied"
            intent = "Constrained by active player agreement"
            intent_basis = f"agreement with {(protection.get('source') or {}).get('counterparty', 'partner')}"
            threat_level = "Monitor"
        elif broad_protected:
            side = "allied" if item.get("side") in ("allied", "friendly") else item.get("side", "unknown")
            intent = "May be covered by a coalition agreement; confirm identity first"
            intent_basis = (f"active agreement with "
                            f"{broad_sources[0].get('counterparty', 'a coalition')}; membership not confirmed")
            threat_level = "Monitor"
        elif verified:
            side = "hostile"
            intent = "Confirmed hostile (verified agreement violation / official war)"
            intent_basis = relation or "verified violation alert"
            threat_level = "High"
        elif item.get("side") == "hostile" or relation in ("war", "enemy", "hostile"):
            side = "hostile"
            intent = "Confirmed hostile (official relation)"
            intent_basis = f"diplomacy record: {relation}" if relation else "relation shown as enemy"
            threat_level = "High"
        elif item.get("side") == "allied" or relation == "alliance":
            side = "allied"
            intent = "Allied; monitor only"
            intent_basis = f"diplomacy record: {relation}" if relation else item.get("side_basis") or "allied"
            threat_level = "Monitor"
        elif suspected_alert:
            side = "neutral" if item.get("side") == "neutral" else "unknown"
            intent = "Suspected hostile (unconfirmed report)"
            intent_basis = "suspected violation alert; verify on the diplomacy screen"
            threat_level = "Watch"
        elif relation in ("peace", "neutral", "right_of_way", "shared_map"):
            side = "neutral"
            intent = "Neutral; intent not confirmed"
            intent_basis = f"diplomacy record: {relation}"
            threat_level = "Low"
        else:
            side = item.get("side") if item.get("side") in SIDES else "unknown"
            intent = "Intent unknown"
            intent_basis = item.get("side_basis") or "no confirmed relation"
            threat_level = "Watch" if side == "hostile" else "Unknown"
        capability = _capability(item, campaign_id, path=path)
        if threat_level == "High":
            if capability["level"] in ("High", "Medium", "Low"):
                threat_level = capability["level"]
            else:
                # Hostile intent is confirmed, but strength is not yet evaluated.
                threat_level = "Watch"
        if item.get("freshness") != "current":
            intent_basis += "; observation is outdated"
        threats.append({
            "record_id": item.get("id"), "display_name": item.get("display_name"),
            "owner": item.get("owner") or "Unknown owner", "army_id": item.get("army_id"),
            "side": side, "side_basis": item.get("side_basis"),
            "coalition": item.get("coalition") or "",
            "terrain": item.get("terrain") or "",
            "speed": item.get("speed"), "uncertain_fields": item.get("uncertain_fields") or [],
            "capability": capability["level"], "capability_label": capability["label"],
            "capability_score": capability["score"], "combat_hp": capability["combat_hp"],
            "intent": intent, "intent_basis": intent_basis,
            "threat_level": threat_level, "location": item.get("location") or "unknown",
            "destination": item.get("destination") or "",
            "status": item.get("status") or "",
            "freshness": item.get("freshness"), "age_hours": item.get("age_hours"),
            "confidence": item.get("confidence"), "confirmed": item.get("confirmed"),
            "source_kind": item.get("source_kind"),
            "missing_composition": item.get("missing_composition"),
            "protected": (bool(protection.get("protected")) or broad_protected) and not verified,
            "explicit_protected": bool(protection.get("protected")) and not verified,
            "broad_protected": broad_protected,
            "verified_violation": bool(verified),
        })
    rank = {"High": 0, "Medium": 1, "Watch": 2, "Low": 3, "Monitor": 4, "Unknown": 5}
    threats.sort(key=lambda row: (rank.get(row["threat_level"], 9),
                                  -(row.get("capability_score") or 0), row["display_name"] or ""))
    counts: dict[str, int] = {}
    for row in threats:
        counts[row["threat_level"]] = counts.get(row["threat_level"], 0) + 1
    return {"campaign_id": int(campaign_id), "threats": threats, "counts": counts,
            "total": len(threats)}


def information_requests(campaign_id: int, state: dict | None = None, path=None,
                         stale_after_hours: float = DEFAULT_STALE_HOURS,
                         now: datetime | None = None) -> list[dict]:
    """Say what is missing and which panel the player should open."""
    moment = now or _now_dt()
    requests: list[dict] = []
    for item in armies(campaign_id, path=path, stale_after_hours=stale_after_hours, now=moment):
        if item.get("missing_composition") and not item.get("confirmed"):
            label = item["display_name"]
            if item.get("source_kind") == "army_panel":
                requests.append({
                    "kind": "army_composition", "priority": "Medium" if item["side"] == "friendly" else "High",
                    "target": label, "record_id": item["id"],
                    "missing": "unit types, quantities and levels",
                    "panel_to_open": PANEL_ARMY,
                    "reason": (f"Open {label}'s army information panel so I can evaluate its "
                               "composition, unit levels and exact quantities. The ARMIES list only "
                               "shows the army summary."),
                })
            else:
                requests.append({
                    "kind": "army_composition", "priority": "Medium",
                    "target": label, "record_id": item["id"],
                    "missing": "visible composition and confirmed owner",
                    "panel_to_open": PANEL_ARMY,
                    "reason": (f"Open this army's information panel ({label}) so I can evaluate its "
                               "composition and side."),
                })
        if item.get("freshness") != "current":
            age = item.get("age_hours")
            requests.append({
                "kind": "outdated", "priority": "Medium", "target": item["display_name"],
                "record_id": item["id"], "missing": "fresh observation",
                "panel_to_open": PANEL_ARMIES if item.get("source_kind") == "army_panel" else PANEL_ARMY,
                "reason": (f"The last sighting of {item['display_name']} is "
                           f"{age:.1f} h old. Open the ARMIES panel or its army panel again. "
                           "It is kept as last known intelligence, not as destroyed."),
            })
        if item.get("source_kind") == "map_counter" and not item.get("confirmed"):
            if not item.get("owner") or not item.get("unit_types"):
                requests.append({
                    "kind": "map_counter_identity", "priority": "Medium",
                    "target": f"{item['display_name']} [{item['track_key']}]",
                    "record_id": item["id"],
                    "missing": "army identity, owner, unit types and levels",
                    "panel_to_open": PANEL_ARMY,
                    "reason": ("A map counter shows only a number. Open the army's information "
                               "panel or ARMIES panel to identify it and confirm whether it is "
                               "friendly, neutral or hostile."),
                })
        if (not item.get("confirmed") and not item.get("missing_composition")
                and item.get("source_kind") in ("army_detail", "army_panel", "vision")):
            gaps = []
            if not item.get("owner"):
                gaps.append("owner")
            if not item.get("coalition"):
                gaps.append("coalition affiliation")
            if item.get("unit_types"):
                if any(not int(unit.get("count") or 0) for unit in item["unit_types"]):
                    gaps.append("unit quantities")
                if any(unit.get("level") is None for unit in item["unit_types"]):
                    gaps.append("unit levels")
            if item.get("health_percent") is None and item.get("health_current") is None:
                gaps.append("army health")
            if item.get("speed") is None:
                gaps.append("movement speed")
            if not item.get("terrain"):
                gaps.append("terrain")
            if not item.get("combat_stats"):
                gaps.append("visible combat statistics")
            if gaps:
                panel = PANEL_ARMY
                display = label = item["display_name"]
                reason = (f"Open {display}'s Army Information panel ({label}) and keep the "
                          f"unit table, stats and map details visible so I can read: "
                          f"{', '.join(gaps)}. Existing values are kept; missing fields stay "
                          f"blank.")
                if gaps == ["coalition affiliation"]:
                    panel = PANEL_DIPLOMACY
                    reason = (f"Open the Diplomacy / Coalition panel to confirm the coalition "
                              f"of {display}.")
                if item.get("uncertain_fields"):
                    reason += (" Re-read the flagged fields: "
                               + ", ".join(item["uncertain_fields"]) + ".")
                requests.append({
                    "kind": "army_detail_fields",
                    "priority": "High" if item.get("side") == "hostile" else "Medium",
                    "target": item["display_name"], "record_id": item["id"],
                    "missing": ", ".join(gaps), "panel_to_open": panel, "reason": reason,
                    "uncertain_fields": item.get("uncertain_fields") or [],
                })
    for identity in identities(campaign_id, include_unconfirmed=True, path=path):
        if not identity.get("confirmed"):
            requests.append({
                "kind": "identity_confirmation", "priority": "Medium",
                "target": identity["canonical_name"], "missing": "player confirmation",
                "panel_to_open": PANEL_DIPLOMACY,
                "reason": (f"Confirm or reject the proposed identity '{identity['canonical_name']}' "
                           "before the advisor links it to agreements or armies."),
            })
        for alias in identity.get("aliases", []):
            if not alias.get("confirmed"):
                requests.append({
                    "kind": "identity_confirmation", "priority": "Medium",
                    "target": f"{alias['alias']} -> {identity['canonical_name']}",
                    "missing": "player confirmation", "panel_to_open": PANEL_DIPLOMACY,
                    "reason": (f"Confirm the alias '{alias['alias']}' for {identity['canonical_name']} "
                               "before it is used for threat classification."),
                })
        for member in identity.get("members", []):
            if not member.get("confirmed"):
                requests.append({
                    "kind": "identity_confirmation", "priority": "Medium",
                    "target": f"{member['nation_name']} -> {identity['canonical_name']}",
                    "missing": "player confirmation", "panel_to_open": PANEL_DIPLOMACY,
                    "reason": (f"Confirm that {member['nation_name']} is a member of "
                               f"{identity['canonical_name']} before linking it to the agreement."),
                })
    try:
        from . import command
        for alert in command.alerts(campaign_id, path=path):
            if alert.get("kind") != "information":
                continue
            title = alert.get("title") or ""
            if "official status" in title.lower():
                panel = PANEL_DIPLOMACY
            elif "objectives or instructions" in (alert.get("detail") or "").lower():
                panel = PANEL_ARMIES
            else:
                panel = PANEL_DIPLOMACY
            requests.append({
                "kind": "campaign_information", "priority": "Low", "target": title,
                "missing": title, "panel_to_open": panel,
                "reason": f"{alert.get('detail')} Open the {panel}.",
            })
    except Exception:                     # noqa: BLE001
        pass
    rank = {"High": 0, "Medium": 1, "Low": 2}
    requests.sort(key=lambda row: (rank.get(row["priority"], 9), row["kind"], row["target"]))
    # Deduplicate identical request lines.
    unique = []
    seen = set()
    for row in requests:
        key = (row["kind"], row["target"], row["panel_to_open"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


# ---------------------------------------------------------------- briefing

def _force_line(item: dict) -> str:
    source = "confirmed" if item.get("confirmed") else "provisional"
    if item.get("source_kind") == "map_counter":
        source = "map counter, side unknown"
    parts = [f"{item.get('display_name') or 'Unknown army'}"]
    if item.get("owner"):
        parts.append(f"owner {item['owner']}")
    if item.get("coalition"):
        parts.append(f"coalition {item['coalition']}")
    parts.append(item.get("side") or "unknown")
    loc = item.get("location") or "location unknown"
    if item.get("destination"):
        loc += f" -> {item['destination']}"
    if item.get("status"):
        loc += f" ({item['status']})"
    parts.append(loc)
    if item.get("health_current") is not None and item.get("health_max") is not None:
        parts.append(f"HP {item['health_current']:g}/{item['health_max']:g}")
    elif item.get("health_percent") is not None:
        parts.append(f"HP {item['health_percent']:g}%")
    if item.get("speed") is not None:
        parts.append(f"speed {item['speed']:g}")
    if item.get("terrain"):
        terrain_text = item["terrain"]
        if item.get("terrain_modifier") is not None:
            terrain_text += f" ({item['terrain_modifier']:+g}%)"
        parts.append(f"terrain {terrain_text}")
    if item.get("combat_stats"):
        parts.append("stats " + ", ".join(f"{key} {value}" for key, value in
                                           item["combat_stats"].items()))
    if item.get("uncertain_fields"):
        parts.append("uncertain: " + ", ".join(item["uncertain_fields"]))
    if item.get("counter_count") is not None:
        parts.append(f"count x{item['counter_count']:g}")
    if item.get("unit_fraction_text"):
        parts.append(f"units {item['unit_fraction_text']}")
    if item.get("unit_types"):
        units = ", ".join(f"{u.get('type')} x{u.get('count')}"
                          + (f" L{u.get('level')}" if u.get("level") else "")
                          for u in item["unit_types"])
        parts.append(units)
    else:
        parts.append("composition not visible")
    parts.append(f"{source}; last seen {str(item.get('last_seen_at') or '')[:16].replace('T', ' ')}")
    if item.get("freshness") != "current":
        parts.append("OUTDATED, last known only")
    return " | ".join(parts)


def _priority_list(campaign_id: int, profile: dict, agreements_list: list[dict],
                   threats: list[dict], requests: list[dict], changes: list[dict],
                   path=None) -> list[str]:
    priorities: list[str] = []
    try:
        from . import command
        open_alerts = command.alerts(campaign_id, path=path)
    except Exception:                     # noqa: BLE001
        open_alerts = []
    for alert in open_alerts:
        if alert.get("severity") in ("Critical", "High") or alert.get("kind") in (
                "violation", "objective", "strategy_conflict"):
            label = alert.get("title") or ""
            if alert.get("kind") == "violation" and alert.get("verification") == "verified":
                priorities.append(f"Review the verified violation: {label}. Decide the response; "
                                  "the agreement is not changed automatically.")
            elif alert.get("kind") == "violation":
                priorities.append(f"Confirm the suspected violation: {label}. Check the Diplomacy "
                                  "panel before any change.")
            else:
                priorities.append(f"Command Center alert: {label}.")
    for threat in threats:
        if threat["threat_level"] in ("High", "Medium"):
            if threat["protected"]:
                priorities.append(f"Keep the agreement with {threat['owner']}: monitor only, "
                                  "no hostile action.")
            else:
                priorities.append(f"Prepare a defensive answer to {threat['display_name']} "
                                  f"({threat['capability_label']}; {threat['intent'].lower()}).")
        elif threat["threat_level"] == "Watch":
            priorities.append(f"Verify {threat['display_name']}: suspected or unknown threat; "
                              "do not assume hostile intent.")
    if not priorities:
        finish = _norm(profile.get("desired_finish"))
        if finish:
            priorities.append(f"Protect the plan for {finish}: keep territorial defense and "
                              "economic stability.")
        if agreements_list:
            priorities.append("Maintain peaceful relations with active agreement partners; "
                              "avoid unnecessary aggression.")
    if requests and len(priorities) < 5:
        top = requests[0]
        priorities.append(f"Collect missing information: {top['reason']}")
    return priorities[:6]


def briefing(campaign_id: int, state: dict | None = None, path=None,
             stale_after_hours: float = DEFAULT_STALE_HOURS,
             now: datetime | None = None) -> dict:
    """Build one concise campaign briefing from Command Center and military memory."""
    moment = now or _now_dt()
    try:
        from . import command
        profile = command.get_profile(campaign_id, path=path)
        agreements_list = command.agreements(campaign_id, path=path)
        active_agreements = [item for item in agreements_list if item.get("status") == "active"]
    except Exception:                     # noqa: BLE001
        profile, agreements_list, active_agreements = {}, [], []
    forces = armies(campaign_id, path=path, stale_after_hours=stale_after_hours, now=moment)
    friendly = [item for item in forces if item.get("side") == "friendly"]
    hostile = [item for item in forces if item.get("side") == "hostile"]
    other = [item for item in forces if item.get("side") not in ("friendly", "hostile")]
    threat_data = assess_threats(campaign_id, state=state, path=path,
                                 stale_after_hours=stale_after_hours, now=moment)
    threats = threat_data["threats"]
    requests = information_requests(campaign_id, state=state, path=path,
                                    stale_after_hours=stale_after_hours, now=moment)
    history_rows = army_history(campaign_id, limit=20, path=path)
    changes = []
    cutoff = moment - timedelta(hours=24)
    for row in history_rows:
        stamp = _parse_iso(row.get("observed_at"))
        if stamp is None or stamp < cutoff:
            continue
        if row.get("action") == "observed" and len(changes) >= 3:
            continue
        if row.get("action") in ("observed", "updated", "composition_changed",
                                 "condition_changed", "moved", "confirmed", "manual_edit",
                                 "conflict_observed", "missing_from_list"):
            changes.append(row)
        if len(changes) >= 10:
            break
    priorities = _priority_list(campaign_id, profile, active_agreements, threats,
                                requests, changes, path=path)
    try:
        combat_reports = combat_assessments(campaign_id, state=state, path=path,
                                            runs=80, max_pairs=2, threats=threats, forces=forces)
    except Exception:                     # noqa: BLE001 - briefing must still build
        combat_reports = []
    objectives = {key: profile.get(key) or "" for key in (
        "desired_finish", "victory_conditions", "short_term_objectives",
        "long_term_objectives", "territorial_ambitions", "defensive_priorities",
        "economic_priorities", "military_priorities", "instructions")}
    lines = ["CAMPAIGN BRIEFING", "", "CURRENT STRATEGIC OBJECTIVES"]
    objective_lines = []
    labels = (("desired_finish", "Desired finish"), ("victory_conditions", "Victory conditions"),
              ("short_term_objectives", "Short-term"), ("long_term_objectives", "Long-term"),
              ("territorial_ambitions", "Territorial"), ("defensive_priorities", "Defense"),
              ("economic_priorities", "Economy"), ("military_priorities", "Military"))
    for key, label in labels:
        if objectives[key]:
            objective_lines.append(f"- {label}: {objectives[key]}")
    if objectives["instructions"]:
        snippet = " ".join(objectives["instructions"].split())
        if len(snippet) > 420:
            snippet = snippet[:417] + "..."
        objective_lines.append(f"- Instructions: {snippet}")
    lines.extend(objective_lines or ["- No objectives recorded yet."])
    lines.append("")
    lines.append("ACTIVE DIPLOMATIC AGREEMENTS")
    if active_agreements:
        for item in active_agreements:
            official = item.get("current_official_status") or item.get("official_status") or "unknown"
            detail = (f"- #{item['id']} {item.get('label') or item.get('kind')} with "
                      f"{item['counterparty']} [player-confirmed; official in-game: {official}]")
            if item.get("agreed_position"):
                detail += f"; finish: {item['agreed_position']}"
            if item.get("conditions_invalidate"):
                detail += f"; invalidated by: {item['conditions_invalidate']}"
            lines.append(detail)
    else:
        lines.append("- None recorded.")
    lines.append("")
    lines.append("KNOWN FRIENDLY FORCES")
    if friendly:
        for item in friendly[:8]:
            lines.append("- " + _force_line(item))
        if len(friendly) > 8:
            lines.append(f"- ... and {len(friendly) - 8} more.")
    else:
        lines.append("- None observed yet.")
    lines.append("")
    lines.append("KNOWN ENEMY / HOSTILE FORCES")
    if hostile:
        for item in hostile[:8]:
            lines.append("- " + _force_line(item))
        if len(hostile) > 8:
            lines.append(f"- ... and {len(hostile) - 8} more.")
    else:
        lines.append("- None confirmed.")
    if other:
        lines.append("Other / unconfirmed forces (neutral, allied, unknown side):")
        for item in other[:6]:
            lines.append("- " + _force_line(item))
        if len(other) > 6:
            lines.append(f"- ... and {len(other) - 6} more.")
    lines.append("")
    lines.append("POTENTIAL THREATS (capability is separate from intent)")
    if threats:
        for row in threats[:8]:
            lines.append(f"- [{row['threat_level']}] {row['display_name']} / {row['owner']}: "
                         f"{row['capability_label']}; intent: {row['intent']} ({row['intent_basis']})"
                         + ("; protected by active agreement" if row["protected"] else ""))
        if len(threats) > 8:
            lines.append(f"- ... and {len(threats) - 8} more.")
    else:
        lines.append("- No non-friendly forces observed in the military database.")
    lines.append("")
    lines.append("COMBAT ASSESSMENTS (complete compositions only; local sourced rules)")
    if combat_reports:
        for report in combat_reports:
            friendly_side = report.get("friendly") or {}
            opposing_side = report.get("opposing") or {}
            lines.append(
                f"- {friendly_side.get('display_name')} (defending) vs "
                f"{opposing_side.get('display_name')}: "
                + (f"friendly win chance {report['friendly_win_pct']:.0f}% over "
                   f"{report['runs']} runs; median {report['rounds_median']} rounds; "
                   f"terrain {report['friendly_terrain']} / {report['opposing_terrain']}; "
                   f"opposing armour {report.get('dominant_opposing_armor') or 'unknown'}; "
                   f"active counters {len(report.get('active_counters') or [])}; "
                   f"uncertainty items {len(report.get('uncertainty') or [])}. "
                   "See the Combat Assessment tab for details."
                   if report.get("ok") else report.get("error") or "incomplete composition"))
        lines.append("  Estimates use the active versioned ruleset and include random combat roll; "
                     "they do not predict one battle exactly.")
    else:
        lines.append("- None yet: at least one confirmed hostile and one friendly army need a "
                     "complete unit table (types, counts and levels) from the Army Information panel.")
    lines.append("")
    lines.append("IMPORTANT INTELLIGENCE CHANGES (last 24 hours)")
    if changes:
        for row in changes[:8]:
            changes_data = row.get("changes") or {}
            keys = ", ".join(changes_data) if isinstance(changes_data, dict) and changes_data else row.get("action")
            snapshot = row.get("snapshot") or {}
            target = snapshot.get("name") or row.get("track_key") or "army"
            lines.append(f"- {str(row.get('observed_at') or '')[:16].replace('T', ' ')} "
                         f"{row.get('action')}: {target} ({keys})")
    else:
        lines.append("- None recorded yet.")
    lines.append("")
    lines.append("MISSING INFORMATION")
    if requests:
        for row in requests[:8]:
            lines.append(f"- [{row['priority']}] {row['reason']} Open: {row['panel_to_open']}.")
        if len(requests) > 8:
            lines.append(f"- ... and {len(requests) - 8} more requests.")
    else:
        lines.append("- None requested.")
    lines.append("")
    lines.append("RECOMMENDED PRIORITIES")
    if priorities:
        for row in priorities:
            lines.append(f"- {row}")
    else:
        lines.append("- Maintain the current plan and collect fresh information.")
    lines.append("")
    lines.append("Advisory only. Confirmed, provisional and suspected items are labelled. "
                 "An army that leaves view is kept as last known, not destroyed. "
                 "Final decisions stay with the player.")
    text = "\n".join(lines)
    return {
        "campaign_id": int(campaign_id), "objectives": objectives,
        "agreements": active_agreements, "all_agreements": agreements_list,
        "friendly_forces": friendly, "enemy_forces": hostile, "other_forces": other,
        "threats": threats, "changes": changes, "missing_information": requests,
        "recommended_priorities": priorities, "combat_assessments": combat_reports,
        "text": text,
    }


def briefing_text(campaign_id: int, state: dict | None = None, path=None, **kwargs) -> str:
    return briefing(campaign_id, state=state, path=path, **kwargs)["text"]


def context_text(campaign_id: int, path=None, stale_after_hours: float = DEFAULT_STALE_HOURS) -> str:
    """Short context block for advisor chat."""
    forces = armies(campaign_id, path=path, stale_after_hours=stale_after_hours)
    if not forces and not identities(campaign_id, include_unconfirmed=True, path=path):
        return ""
    lines = ["MILITARY INTELLIGENCE (observed; capability is not hostile intent):"]
    if identities(campaign_id, path=path):
        lines.append("Identity links: " + "; ".join(identity_lines(campaign_id, path=path)))
    if forces:
        for item in forces[:12]:
            lines.append("  - " + _force_line(item))
    threat_data = assess_threats(campaign_id, path=path)
    if threat_data["threats"]:
        lines.append("Threat assessment: " + "; ".join(
            f"{row['display_name']} [{row['threat_level']}] {row['capability']} capability, "
            f"{row['intent']}" for row in threat_data["threats"][:6]))
    try:
        combat_reports = combat_assessments(campaign_id, path=path, runs=40, max_pairs=2,
                                            threats=threat_data["threats"], forces=forces)
    except Exception:                     # noqa: BLE001
        combat_reports = []
    if combat_reports:
        lines.append("Combat estimates (local rules; advisory only, capability is not intent):")
        for report in combat_reports:
            opposing = report.get("opposing") or {}
            if report.get("ok"):
                lines.append(
                    f"  - Defending {report['friendly']['display_name']} vs "
                    f"{opposing.get('display_name')}: friendly win chance "
                    f"{report['friendly_win_pct']:.0f}% ({report['runs']} runs), "
                    f"terrain {report['friendly_terrain']} / {report['opposing_terrain']}, "
                    f"counters {len(report.get('active_counters') or [])}, "
                    f"uncertainty items {len(report.get('uncertainty') or [])}.")
            else:
                lines.append(f"  - {report['friendly']['display_name']} vs "
                             f"{opposing.get('display_name')}: assessment unavailable "
                             f"(incomplete composition).")
    requests = information_requests(campaign_id, path=path, stale_after_hours=stale_after_hours)
    if requests:
        lines.append("Missing information (open the named panel manually):")
        for row in requests[:6]:
            lines.append(f"  - [{row['priority']}] {row['reason']} Open: {row['panel_to_open']}.")
    requests = information_requests(campaign_id, path=path)
    if requests:
        lines.append("Information requests: " + "; ".join(
            f"{row['reason']} ({row['panel_to_open']})" for row in requests[:4]))
    return "\n".join(lines)


def combat_assessments(campaign_id: int, state: dict | None = None, path=None,
                       runs: int = 80, max_pairs: int = 3,
                       threats: list[dict] | None = None,
                       forces: list[dict] | None = None) -> list[dict]:
    """Return defensive combat estimates for confirmed hostile armies."""
    from . import engagement
    if forces is None:
        forces = armies(campaign_id, path=path)
    if threats is None:
        threats = assess_threats(campaign_id, state=state, path=path)["threats"]
    friendly = [item for item in forces
                if item.get("side") == "friendly" and item.get("detailed")]
    if not friendly:
        return []
    reports = []
    for threat in threats:
        if len(reports) >= max_pairs:
            break
        if threat.get("side") != "hostile" or threat.get("protected"):
            continue
        record_id = threat.get("record_id")
        if record_id is None:
            continue
        hostile = next((item for item in forces if item.get("id") == record_id), None)
        if hostile is None:
            hostile = get_army(int(record_id), path=path)
        if not hostile or not hostile.get("detailed"):
            continue
        location = _key(hostile.get("location"))
        same = [item for item in friendly if location and _key(item.get("location")) == location]
        pool = same or friendly
        buddy = max(pool, key=lambda item: (sum(float(unit.get("count") or 0)
                                               for unit in item.get("unit_types") or []),
                                            float(item.get("confidence") or 0)))
        friendly_terrain = buddy.get("terrain") if buddy.get("terrain") in (
            "plains", "hills", "mountains", "forest", "urban", "sea", "enemy_territory") else "plains"
        opposing_terrain = hostile.get("terrain") if hostile.get("terrain") in (
            "plains", "hills", "mountains", "forest", "urban", "sea", "enemy_territory") else "plains"
        try:
            report = engagement.assess(
                int(campaign_id), int(buddy["id"]), int(hostile["id"]),
                friendly_attacks=False, friendly_terrain=friendly_terrain,
                opposing_terrain=opposing_terrain, runs=runs, path=path)
        except Exception:                 # noqa: BLE001
            continue
        report["friendly_record_id"] = buddy["id"]
        report["opposing_record_id"] = hostile["id"]
        reports.append(report)
    return reports


def assess_engagement(campaign_id: int, friendly_record_id: int, opposing_record_id: int,
                      path=None, **kwargs) -> dict:
    """Public wrapper for one friendly-versus-opposing comparison."""
    from . import engagement
    return engagement.assess(int(campaign_id), int(friendly_record_id),
                             int(opposing_record_id), path=path, **kwargs)


def engagement_text(report: dict) -> str:
    from . import engagement
    return engagement.assessment_text(report)


# Alias with a descriptive name for callers that display the report.
combat_assessment_text = engagement_text


def recommendations(campaign_id: int, state: dict | None = None, path=None,
                    stale_after_hours: float = DEFAULT_STALE_HOURS) -> list[dict]:
    """Recommendations from military memory, in the advisor recommendation format."""
    from . import command
    out = []
    threat_data = assess_threats(campaign_id, state=state, path=path,
                                 stale_after_hours=stale_after_hours)
    for row in threat_data["threats"]:
        if row["threat_level"] in ("High", "Medium") and not row["protected"]:
            priority = "High" if row["threat_level"] == "High" else "Medium"
            out.append({
                "priority": priority, "category": "Military",
                "title": f"Potential threat: {row['display_name']} ({row['capability'].lower()} capability)",
                "evidence": (f"{row['display_name']} / {row['owner']} at {row['location']}; "
                             f"{row['capability_label']}; intent: {row['intent']} "
                             f"({row['intent_basis']})."),
                "action": ("Keep defensive cover on the threatened border, confirm the owner and "
                           "composition on the army panel, and do not assume hostile intent without "
                           "confirmed diplomacy."),
                "benefit": "Defense stays ready while the advisor separates capability from intent.",
                "risk": "Acting on an unconfirmed threat can break an agreement or start a new war.",
                "confidence": "High" if row["confirmed"] else "Moderate",
                "stats": {"threat": row["capability"], "intent": row["intent"],
                          "record_id": row["record_id"]},
                "sources": [row["display_name"]],
                "missing": "unit composition and confirmed diplomatic relation",
            })
        elif row.get("explicit_protected"):
            out.append({
                "priority": "Low", "category": "Diplomacy",
                "title": f"Monitor agreement partner: {row['owner']}",
                "evidence": f"{row['display_name']} at {row['location']} is covered by an active agreement.",
                "action": "Monitor from a distance and keep defensive readiness. Do not plan hostile action.",
                "benefit": "Keeps the agreement and finishing position intact.",
                "risk": "Unnecessary aggression would jeopardize the agreement.",
                "confidence": "High", "stats": {"record_id": row["record_id"]},
                "sources": [row["display_name"]], "missing": "",
            })
    requests = information_requests(campaign_id, state=state, path=path,
                                    stale_after_hours=stale_after_hours)
    own_requests = [row for row in requests if row["kind"] == "army_composition"]
    if own_requests:
        preview = ", ".join(row["target"] for row in own_requests[:4])
        out.append({
            "priority": "Low", "category": "Intelligence",
            "title": "Army composition is not visible in the ARMIES list",
            "evidence": f"{len(own_requests)} army record(s) need the individual army panel: {preview}.",
            "action": "Open this army's information panel so I can evaluate its composition. "
                      "Unit types, levels and exact quantities are not shown in the list.",
            "benefit": "Exact composition makes combat calculations and threat assessment reliable.",
            "risk": "The list summary can hide anti-tank or other counters.",
            "confidence": "High", "stats": {"requests": len(own_requests)},
            "sources": [], "missing": "unit types, quantities and levels",
        })
    if requests and not own_requests and len(out) < 4:
        top = requests[0]
        out.append({
            "priority": "Low", "category": "Intelligence",
            "title": f"Information needed: {top['missing']}",
            "evidence": top["reason"],
            "action": f"Open the {top['panel_to_open']}.",
            "benefit": "Removes an assumption from the next decision.",
            "risk": "None; it is a read-only screen check.",
            "confidence": "High", "stats": {"request_kind": top["kind"]},
            "sources": [], "missing": top["missing"],
        })
    try:
        profile = command.get_profile(campaign_id, path=path)
        combat_reports = combat_assessments(campaign_id, state=state, path=path,
                                            runs=80, max_pairs=3, threats=threat_data["threats"])
    except Exception:                     # noqa: BLE001
        profile, combat_reports = {}, []
    for report in combat_reports:
        if not report.get("ok"):
            continue
        opposing = report.get("opposing") or {}
        friendly_side = report.get("friendly") or {}
        if opposing.get("side") in ("friendly", "allied"):
            continue
        win = float(report.get("friendly_win_pct") or 0.0)
        if win >= 60:
            priority = "Medium"
            posture = ("Favourable defensive estimate. Keep defensive cover and monitoring; "
                       "do not launch a pre-emptive attack from this estimate alone.")
        elif win < 45:
            priority = "High" if win < 35 else "Medium"
            posture = ("Unfavourable defensive estimate. Reinforce the defence, avoid attacking "
                       "into this force, and look for the listed counters.")
        else:
            priority = "Medium"
            posture = ("Balanced estimate with high uncertainty. Keep defensive readiness and "
                       "collect fresh panel evidence before deciding.")
        finish = (profile.get("desired_finish") or "").strip()
        objective_note = (f" Desired finish: {finish}." if finish else " Desired finish is not recorded.")
        active_counters = ", ".join(f"{item['type']} x{item['count']}"
                                     for item in report.get("active_counters") or []) or "none visible"
        uncertainty_count = len(report.get("uncertainty") or [])
        evidence = (
            f"Defending {friendly_side.get('display_name')} vs {opposing.get('display_name')} "
            f"at {report.get('friendly_terrain')}/{report.get('opposing_terrain')} terrain: "
            f"friendly win chance {win:.0f}% over {report.get('runs')} simulated battles "
            f"(median {report.get('rounds_median')} rounds). Opposing dominant armour: "
            f"{report.get('dominant_opposing_armor') or 'unknown'}; friendly counters: "
            f"{active_counters}; air support {len(report.get('air_support', {}).get('friendly') or [])} "
            f"friendly vs {len(report.get('air_support', {}).get('opposing') or [])} opposing; "
            f"artillery {len(report.get('artillery_support', {}).get('friendly') or [])} friendly vs "
            f"{len(report.get('artillery_support', {}).get('opposing') or [])} opposing; "
            f"{uncertainty_count} uncertainty item(s).")
        out.append({
            "priority": priority, "category": "Military",
            "title": (f"Combat estimate: {friendly_side.get('display_name')} defending vs "
                      f"{opposing.get('display_name')} ({win:.0f}% friendly win chance)"),
            "evidence": evidence,
            "action": posture + " Respect active agreements, protected members and the Command "
                      "Center objectives; a powerful army is not automatically hostile." + objective_note,
            "benefit": "Connects verified compositions to defensive planning with visible uncertainty.",
            "risk": "The estimate uses visible units only and a random combat roll; hidden "
                    "reinforcements or forts can change the outcome.",
            "confidence": "Moderate" if report.get("uncertainty") else "High",
            "stats": {"friendly_win_pct": win, "runs": report.get("runs"),
                      "rounds_median": report.get("rounds_median"),
                      "friendly_record_id": report.get("friendly_record_id"),
                      "opposing_record_id": report.get("opposing_record_id"),
                      "ruleset": (report.get("ruleset") or {}).get("id")},
            "sources": [f"ruleset {(report.get('ruleset') or {}).get('id')}",
                        friendly_side.get("display_name") or "friendly army",
                        opposing.get("display_name") or "opposing army"],
            "missing": "; ".join(report.get("uncertainty") or [])[:500],
        })
    return out
