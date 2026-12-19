"""Campaign Command Center: player intent, agreements, corrections and alerts.

This module stores what the player wants to achieve and what the player has
agreed with other nations. Automatic observations never overwrite this data.
All recommendations stay advisory: nothing here sends input to the game.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from . import db, intel

PROFILE_FIELDS = (
    "desired_finish", "victory_conditions", "short_term_objectives",
    "long_term_objectives", "territorial_ambitions", "defensive_priorities",
    "economic_priorities", "military_priorities", "instructions",
)
PROFILE_LABELS = {
    "desired_finish": "Desired finishing position",
    "victory_conditions": "Victory conditions",
    "short_term_objectives": "Short-term objectives",
    "long_term_objectives": "Long-term objectives",
    "territorial_ambitions": "Territorial ambitions",
    "defensive_priorities": "Defensive priorities",
    "economic_priorities": "Economic priorities",
    "military_priorities": "Military priorities",
    "instructions": "Campaign instructions",
}

AGREEMENT_KINDS = {
    "alliance": "Alliance",
    "non_aggression": "Non-aggression agreement",
    "ceasefire": "Ceasefire",
    "informal": "Informal diplomatic agreement",
    "coalition_partnership": "Coalition partnership",
    "territorial": "Territorial agreement",
    "finishing_position": "Agreed finishing position",
}
AGREEMENT_STATUSES = ("active", "expired", "revoked")
OFFICIAL_STATUSES = ("alliance", "peace", "neutral", "right_of_way", "war", "unknown")
RESOURCE_NAMES = ("food", "goods", "metal", "oil", "rare", "money", "manpower")
SEVERITIES = ("Critical", "High", "Medium", "Low")

# Alert verification values. Violations are clearly split into verified and suspected.
VERIFIED = "verified"
SUSPECTED = "suspected"
INFO = "info"

HOSTILE_RE = re.compile(
    r"\b(attack\w*|offensiv\w*|invad\w*|invasion|strike\w*|raid\w*|conquer\w*|annex\w*|"
    r"declare war|war on|capture\w*|take over|seiz\w*|destroy\w*|soft target\w*|"
    r"weak enemy stack|crush\w*|eliminat\w*|march on|push into)\b", re.I)
BORDER_OFFER_RE = re.compile(
    r"(no agreement|no right of way|open border|offer a\b.*\b(pact|right of way|peace)|"
    r"diplomatic proposal|non-aggression pact)", re.I)
PROHIBIT_RE = re.compile(
    r"\b(avoid|do not|don't|never|no unnecessary aggression|no aggression|without aggression|"
    r"not attack|stop attacking|no hostile|keep peace|stay peaceful|restrict)\b", re.I)
PRONOUN_RE = re.compile(
    r"\b(them|they|their|those|that coalition|the coalition|the agreement|it)\b", re.I)
HOSTILE_EVENT_RE = re.compile(
    r"\b(attack\w*|invad\w*|invasion|captur\w*|destroy\w*|bombard\w*|offensiv\w*|"
    r"declare war|declared war|seiz\w*|occup\w*|raid\w*|struck|combat|hostil\w*)\b", re.I)
OBJECTIVE_ACTION_RE = re.compile(
    r"\b(capture|take|seize|secure|recapture|hold|defend|protect|retain|keep|control)\b", re.I)


def _now() -> str:
    return db.now_iso()


def _parse_time(value: str | None, end_of_day: bool = False) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            stamp = datetime.fromisoformat(text)
            if end_of_day:
                stamp = stamp.replace(hour=23, minute=59, second=59)
        else:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _norm_text(value) -> str:
    return "" if value is None else str(value).strip()


def normalize_agreement_kind(value: str) -> str:
    raw = (value or "").strip()
    if raw in AGREEMENT_KINDS:
        return raw
    for key, label in AGREEMENT_KINDS.items():
        if raw.casefold() == label.casefold():
            return key
    for key, label in AGREEMENT_KINDS.items():
        if raw.casefold().replace(" ", "_") == key:
            return key
    raise ValueError(f"Unknown agreement kind: {value}")


def agreement_label(kind: str) -> str:
    return AGREEMENT_KINDS.get(kind, kind.replace("_", " ").capitalize())


def _fingerprint(*parts) -> str:
    text = "|".join(str(part) for part in parts)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


# ------------------------------------------------------------------ profile

def _default_profile(campaign_id: int) -> dict:
    profile = {key: "" for key in PROFILE_FIELDS}
    profile.update({
        "campaign_id": int(campaign_id), "instructions_revision": 0,
        "instructions_updated_at": None, "instructions_revoked": 0,
        "revision": 0, "created_at": None, "updated_at": None,
    })
    return profile


def _profile_from_row(row) -> dict:
    item = dict(row)
    item["instructions_revoked"] = int(item.get("instructions_revoked") or 0)
    return item


def _profile_in_conn(conn, campaign_id: int) -> dict:
    row = conn.execute("SELECT * FROM command_profile WHERE campaign_id = ?",
                       (int(campaign_id),)).fetchone()
    return _profile_from_row(row) if row else _default_profile(campaign_id)


def get_profile(campaign_id: int, path=None) -> dict:
    with db.connect(path) as conn:
        return _profile_in_conn(conn, campaign_id)


def profile_has_content(profile: dict | None) -> bool:
    if not profile:
        return False
    return any(_norm_text(profile.get(key)) for key in PROFILE_FIELDS)


def save_profile(campaign_id: int, fields: dict | None = None, note: str = "",
                 path=None) -> dict:
    """Save objectives or instructions. Every change adds a revision snapshot."""
    fields = fields or {}
    unknown = set(fields) - set(PROFILE_FIELDS)
    if unknown:
        raise ValueError(f"Unknown Command Center fields: {sorted(unknown)}")
    now = _now()
    with db.connect(path) as conn:
        old = _profile_in_conn(conn, campaign_id)
        merged = {key: _norm_text(fields.get(key, old.get(key))) for key in PROFILE_FIELDS}
        changed = [key for key in PROFILE_FIELDS if merged[key] != _norm_text(old.get(key))]
        if not changed:
            return old
        instructions_changed = "instructions" in changed
        revision = int(old.get("revision") or 0) + 1
        instructions_revision = int(old.get("instructions_revision") or 0) + (
            1 if instructions_changed else 0)
        instructions_updated_at = now if instructions_changed else old.get("instructions_updated_at")
        instructions_revoked = old.get("instructions_revoked") or 0
        if instructions_changed:
            instructions_revoked = 1 if merged["instructions"] == "" else 0
        conn.execute(
            """INSERT INTO command_profile
               (campaign_id, desired_finish, victory_conditions, short_term_objectives,
                long_term_objectives, territorial_ambitions, defensive_priorities,
                economic_priorities, military_priorities, instructions,
                instructions_revision, instructions_updated_at, instructions_revoked,
                revision, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(campaign_id) DO UPDATE SET
                 desired_finish=excluded.desired_finish,
                 victory_conditions=excluded.victory_conditions,
                 short_term_objectives=excluded.short_term_objectives,
                 long_term_objectives=excluded.long_term_objectives,
                 territorial_ambitions=excluded.territorial_ambitions,
                 defensive_priorities=excluded.defensive_priorities,
                 economic_priorities=excluded.economic_priorities,
                 military_priorities=excluded.military_priorities,
                 instructions=excluded.instructions,
                 instructions_revision=excluded.instructions_revision,
                 instructions_updated_at=excluded.instructions_updated_at,
                 instructions_revoked=excluded.instructions_revoked,
                 revision=excluded.revision, updated_at=excluded.updated_at""",
            (int(campaign_id), merged["desired_finish"], merged["victory_conditions"],
             merged["short_term_objectives"], merged["long_term_objectives"],
             merged["territorial_ambitions"], merged["defensive_priorities"],
             merged["economic_priorities"], merged["military_priorities"],
             merged["instructions"], instructions_revision, instructions_updated_at,
             instructions_revoked, revision, old.get("created_at") or now, now))
        profile = _profile_in_conn(conn, campaign_id)
        if changed == ["instructions"] and merged["instructions"] == "":
            action = "instructions_revoked"
            summary = note.strip() or "Campaign instructions revoked."
        elif changed == ["instructions"]:
            action = "instructions_revised"
            summary = note.strip() or f"Campaign instructions revised (revision {instructions_revision})."
        else:
            action = "profile_updated"
            labels = ", ".join(PROFILE_LABELS[key] for key in changed)
            summary = note.strip() or f"Campaign Command Center updated: {labels}."
        _add_history(conn, campaign_id, "profile", int(campaign_id), action, summary, profile, now)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
        return profile


def save_instructions(campaign_id: int, text: str, note: str = "", path=None) -> dict:
    return save_profile(campaign_id, {"instructions": text}, note=note, path=path)


def revoke_instructions(campaign_id: int, reason: str = "", path=None) -> dict:
    """Revoke the permanent instructions but keep their full revision history."""
    now = _now()
    with db.connect(path) as conn:
        old = _profile_in_conn(conn, campaign_id)
        if not _norm_text(old.get("instructions")):
            # Still record the revoke action so the history is complete.
            conn.execute(
                "UPDATE command_profile SET instructions_revoked = 1, revision = revision + 1, "
                "updated_at = ? WHERE campaign_id = ?", (now, campaign_id))
            profile = _profile_in_conn(conn, campaign_id)
            _add_history(conn, campaign_id, "profile", int(campaign_id), "instructions_revoked",
                         reason.strip() or "Campaign instructions revoked.", profile, now)
            return profile
        old_snapshot = old
        profile = save_profile(campaign_id, {"instructions": ""},
                               note=(reason.strip() or "Campaign instructions revoked."), path=path)
        return {**profile, "previous_instructions": old_snapshot.get("instructions", "")}


def _add_history(conn, campaign_id: int, entity_type: str, entity_id: int | None,
                 action: str, summary: str, snapshot: dict | None, stamp: str | None = None) -> int:
    cur = conn.execute(
        """INSERT INTO command_history (campaign_id, entity_type, entity_id, action, summary,
               snapshot, created_at) VALUES (?,?,?,?,?,?,?)""",
        (int(campaign_id), entity_type, entity_id, action, summary,
         json.dumps(snapshot or {}, ensure_ascii=False), stamp or _now()))
    return int(cur.lastrowid)


def history(campaign_id: int, limit: int = 100, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM command_history WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
            (int(campaign_id), int(limit))).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["snapshot"] = json.loads(item["snapshot"]) if item.get("snapshot") else {}
        except (json.JSONDecodeError, TypeError):
            item["snapshot"] = {}
        out.append(item)
    return out


def instruction_revisions(campaign_id: int, limit: int = 30, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM command_history WHERE campaign_id = ? AND entity_type = 'profile' "
            "AND action IN ('instructions_revised','instructions_revoked') "
            "ORDER BY id DESC LIMIT ?", (int(campaign_id), int(limit))).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["snapshot"] = json.loads(item["snapshot"]) if item.get("snapshot") else {}
        except (json.JSONDecodeError, TypeError):
            item["snapshot"] = {}
        out.append(item)
    return out


# ---------------------------------------------------------------- agreements

def _agreement_row_to_dict(row) -> dict:
    item = dict(row)
    item["label"] = agreement_label(item.get("kind") or "")
    item["player_confirmed"] = (item.get("confirmation") or "player_confirmed") == "player_confirmed"
    return item


def _agreement_in_conn(conn, agreement_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM command_agreement WHERE id = ?",
                       (int(agreement_id),)).fetchone()
    return _agreement_row_to_dict(row) if row else None


def _raw_agreements(campaign_id: int, path=None, status: str | None = None,
                    include_inactive: bool = True) -> list[dict]:
    sql = "SELECT * FROM command_agreement WHERE campaign_id = ?"
    args: list = [int(campaign_id)]
    if status:
        sql += " AND status = ?"
        args.append(status)
    elif not include_inactive:
        sql += " AND status = 'active'"
    sql += " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, id DESC"
    with db.connect(path) as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_agreement_row_to_dict(row) for row in rows]


def _official_map(campaign_id: int, state: dict | None = None, path=None) -> dict[str, dict]:
    """Latest official in-game diplomatic status by nation name (lower case key)."""
    out: dict[str, dict] = {}
    # records() returns newest first, so the first value seen for a subject wins.
    for row in intel.records(campaign_id, kind="diplomacy", include_stale=False,
                             limit=2000, path=path):
        subject = _norm_text(row.get("subject"))
        value = _norm_text(row.get("value"))
        if not subject or not value:
            continue
        key = subject.casefold()
        if key in out:
            continue
        out[key] = {
            "subject": subject, "value": value,
            "confidence": float(row.get("confidence") or 0.5),
            "confirmed": bool(row.get("confirmed")),
            "observed_at": row.get("observed_at"), "id": row.get("id"),
            "source": "in-game diplomacy observation",
        }
    for entry in (state or {}).get("diplomacy", []) or []:
        subject = _norm_text(entry.get("nation"))
        value = _norm_text(entry.get("relation"))
        if not subject or not value:
            continue
        key = subject.casefold()
        if key in out and out[key].get("confirmed"):
            # A player-confirmed diplomacy correction outranks a raw capture reading.
            continue
        out[key] = {
            "subject": subject, "value": value,
            "confidence": float(entry.get("confidence") or 0.5),
            "confirmed": False, "observed_at": (state or {}).get("observed_at"),
            "id": None, "source": "last capture diplomacy",
        }
    return out


def _match_official(counterparty: str, official_map: dict[str, dict],
                    aliases: set[str] | None = None) -> list[dict]:
    cp = counterparty.casefold().strip()
    if not cp:
        return []
    candidates = {cp} | {str(alias).casefold() for alias in (aliases or set()) if alias}
    matches = []
    for key, info in official_map.items():
        if not key:
            continue
        if any(len(alias) >= 3 and (key == alias or alias in key or key in alias)
               for alias in candidates):
            matches.append(info)
    return matches


def latest_official_status(campaign_id: int, counterparty: str, state: dict | None = None,
                           path=None) -> dict | None:
    aliases = _identity_aliases(campaign_id, counterparty)
    matches = _match_official(counterparty, _official_map(campaign_id, state=state, path=path),
                              aliases)
    return matches[0] if matches else None


def add_agreement(campaign_id: int, kind: str, counterparty: str, terms: str = "",
                  agreed_position: str = "", conditions_invalidate: str = "",
                  expires_at: str | None = None, official_status: str | None = None,
                  confirmation: str = "player_confirmed", path=None) -> int:
    kind_key = normalize_agreement_kind(kind)
    counterparty = _norm_text(counterparty)[:160]
    if not counterparty:
        raise ValueError("A counterparty is required.")
    now = _now()
    if official_status is None:
        official = latest_official_status(campaign_id, counterparty, path=path)
        official_status = (official or {}).get("value") or "unknown"
        official_seen_at = (official or {}).get("observed_at") or (now if official else None)
    else:
        official_status = _norm_text(official_status) or "unknown"
        official_seen_at = now if official_status != "unknown" else None
    expires = _norm_text(expires_at) or None
    with db.connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO command_agreement
               (campaign_id, kind, counterparty, terms, agreed_position, conditions_invalidate,
                official_status, official_seen_at, confirmation, status, expires_at,
                created_at, updated_at, revision)
               VALUES (?,?,?,?,?,?,?,?,?,'active',?,?,?,1)""",
            (int(campaign_id), kind_key, counterparty, _norm_text(terms),
             _norm_text(agreed_position), _norm_text(conditions_invalidate),
             official_status, official_seen_at, _norm_text(confirmation) or "player_confirmed",
             expires, now, now))
        agreement_id = int(cur.lastrowid)
        agreement = _agreement_in_conn(conn, agreement_id)
        _add_history(
            conn, campaign_id, "agreement", agreement_id, "created",
            f"Recorded player-confirmed {agreement_label(kind_key)} with {counterparty}.",
            agreement, now)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    return agreement_id


def update_agreement(agreement_id: int, path=None, note: str = "", **fields) -> dict:
    allowed = {"kind", "counterparty", "terms", "agreed_position", "conditions_invalidate",
               "official_status", "official_seen_at", "confirmation", "status", "expires_at"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Unknown agreement fields: {sorted(unknown)}")
    now = _now()
    with db.connect(path) as conn:
        old = _agreement_in_conn(conn, agreement_id)
        if old is None:
            raise ValueError("Agreement not found.")
        updates = dict(fields)
        if "kind" in updates:
            updates["kind"] = normalize_agreement_kind(updates["kind"])
        for key in ("counterparty", "terms", "agreed_position", "conditions_invalidate",
                    "confirmation", "official_status"):
            if key in updates:
                updates[key] = _norm_text(updates[key])
        if "counterparty" in updates and not updates["counterparty"]:
            raise ValueError("A counterparty is required.")
        if "status" in updates and updates["status"] not in AGREEMENT_STATUSES:
            raise ValueError(f"Unknown agreement status: {updates['status']}")
        if "expires_at" in updates:
            updates["expires_at"] = _norm_text(updates["expires_at"]) or None
        changed = [key for key, value in updates.items() if old.get(key) != value]
        if not changed:
            return old
        assignments = ", ".join(f"{key} = ?" for key in changed)
        values = [updates[key] for key in changed]
        conn.execute(
            f"UPDATE command_agreement SET {assignments}, updated_at = ?, revision = revision + 1 "
            "WHERE id = ?", (*values, now, int(agreement_id)))
        new = _agreement_in_conn(conn, agreement_id)
        new_status = new.get("status")
        action = ("expired" if new_status == "expired" and old.get("status") != "expired"
                  else "revoked" if new_status == "revoked" and old.get("status") != "revoked"
                  else "updated")
        summary = note.strip() or (
            f"Agreement #{agreement_id} ({agreement_label(new['kind'])} with "
            f"{new['counterparty']}) {action}.")
        _add_history(conn, new["campaign_id"], "agreement", int(agreement_id), action,
                     summary, new, now)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?",
                     (now, new["campaign_id"]))
    return new


def set_agreement_status(agreement_id: int, status: str, reason: str = "", path=None) -> dict:
    if status not in AGREEMENT_STATUSES:
        raise ValueError(f"Unknown agreement status: {status}")
    return update_agreement(agreement_id, path=path, note=reason, status=status)


def expire_agreement(agreement_id: int, reason: str = "", path=None) -> dict:
    return set_agreement_status(agreement_id, "expired",
                                reason or "Agreement marked expired by the player.", path=path)


def revoke_agreement(agreement_id: int, reason: str = "", path=None) -> dict:
    return set_agreement_status(agreement_id, "revoked",
                                reason or "Agreement revoked by the player.", path=path)


def expire_due_agreements(campaign_id: int, now: datetime | None = None, path=None) -> list[int]:
    """Move active agreements past their end time to expired. History is kept."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    now_iso = current.replace(microsecond=0).isoformat()
    expired: list[int] = []
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM command_agreement WHERE campaign_id = ? AND status = 'active' "
            "AND expires_at IS NOT NULL AND expires_at != ''", (int(campaign_id),)).fetchall()
        for row in rows:
            end = _parse_time(row["expires_at"], end_of_day=True)
            if end is None or end > current:
                continue
            conn.execute(
                "UPDATE command_agreement SET status = 'expired', updated_at = ?, "
                "revision = revision + 1 WHERE id = ?", (now_iso, row["id"]))
            item = _agreement_in_conn(conn, int(row["id"]))
            _add_history(conn, campaign_id, "agreement", int(row["id"]), "expired",
                         f"Agreement #{row['id']} expired automatically at {row['expires_at']}.",
                         item, now_iso)
            expired.append(int(row["id"]))
    return expired


def agreements(campaign_id: int, status: str | None = None, include_inactive: bool = True,
               path=None, sync: bool = True) -> list[dict]:
    """Agreements enriched with the latest official in-game status (shown separately)."""
    if sync:
        expire_due_agreements(campaign_id, path=path)
    rows = _raw_agreements(campaign_id, path=path, status=status,
                           include_inactive=include_inactive)
    official_map = _official_map(campaign_id, path=path)
    for item in rows:
        aliases = _identity_aliases(campaign_id, item["counterparty"])
        matches = _match_official(item["counterparty"], official_map, aliases)
        current = matches[0] if matches else None
        item["current_official_status"] = (current or {}).get("value") or "unknown"
        item["current_official_seen_at"] = (current or {}).get("observed_at")
        item["current_official_record_id"] = (current or {}).get("id")
        item["official_status"] = item.get("official_status") or "unknown"
        item["official_status_recorded"] = item["official_status"]
    return rows


# ------------------------------------------------------------------ aliases

_GENERIC_NAMES = {
    "unknown", "enemy", "self", "nation", "army", "province", "report", "world",
    "diplomacy", "food", "goods", "metal", "oil", "rare", "money", "manpower",
    "player", "other", "foreign", "domestic", "historical",
}


def _aliases(text: str, known_names: list[str] | set[str] | None = None) -> set[str]:
    out: set[str] = set()
    raw = _norm_text(text).casefold()
    if not raw:
        return out
    out.add(raw)
    for part in re.split(r"[,/;()&]|\band\b|\+", raw):
        clean = part.strip(" .:-")
        if len(clean) >= 3:
            out.add(clean)
    for name in known_names or []:
        low = _norm_text(name).casefold()
        if len(low) >= 3 and low in raw:
            out.add(low)
    return out


def _identity_aliases(campaign_id: int, text: str,
                      known_names: list[str] | set[str] | None = None) -> set[str]:
    out = _aliases(text, known_names)
    try:
        from . import military
        out |= military.identity_aliases(campaign_id, text)
    except Exception:                     # noqa: BLE001 - identities are optional
        pass
    return out


def _known_names(campaign_id: int, state: dict | None, agreements_list: list[dict],
                 intel_rows: list[dict], official_map: dict[str, dict]) -> list[str]:
    names: set[str] = set()
    try:
        from . import military
        for identity in military.identities(campaign_id, include_unconfirmed=False):
            names.add(identity.get("canonical_name") or "")
            for alias in identity.get("aliases", []):
                if alias.get("confirmed"):
                    names.add(alias.get("alias") or "")
            for member in identity.get("members", []):
                if member.get("confirmed"):
                    names.add(member.get("nation_name") or "")
    except Exception:                     # noqa: BLE001
        pass
    for info in official_map.values():
        if info.get("subject"):
            names.add(info["subject"])
    for item in agreements_list:
        names.add(item.get("counterparty") or "")
        names.update(_aliases(item.get("counterparty") or ""))
    for row in intel_rows:
        if row.get("kind") in ("diplomacy", "army", "province", "country", "formation"):
            names.add(row.get("subject") or "")
            names.add(row.get("owner") or "")
    for army in (state or {}).get("armies", []) or []:
        names.add(army.get("owner") or "")
        names.add(army.get("province") or "")
    for province in (state or {}).get("provinces", []) or []:
        names.add(province.get("name") or "")
        names.add(province.get("owner") or "")
    for entry in (state or {}).get("diplomacy", []) or []:
        names.add(entry.get("nation") or "")
    clean = []
    seen = set()
    for name in names:
        name = _norm_text(name)
        low = name.casefold()
        if len(low) < 3 or low in _GENERIC_NAMES or low in seen:
            continue
        seen.add(low)
        clean.append(name)
    clean.sort(key=len, reverse=True)
    return clean


def _restriction_targets(profile: dict, active_agreements: list[dict],
                         known_names: list[str], campaign_id: int = 0) -> set[str]:
    """Target names the player has told us not to attack or provoke."""
    targets: set[str] = set()
    for item in active_agreements:
        targets |= _identity_aliases(campaign_id, item["counterparty"], known_names)
    text_parts = [profile.get("instructions") or ""]
    for key in ("short_term_objectives", "long_term_objectives", "military_priorities",
                "defensive_priorities", "territorial_ambitions"):
        text_parts.append(profile.get(key) or "")
    text = "\n".join(part for part in text_parts if part)
    if not text.strip():
        return targets
    active_cp = [item["counterparty"] for item in active_agreements]
    known_lower = [(name, name.casefold()) for name in known_names]
    last_names: list[str] = []
    sentences = re.split(r"(?<=[.!?;])\s+|\n+", text)
    for sentence in sentences:
        if not sentence.strip():
            continue
        low = sentence.casefold()
        found = [name for name, key in known_lower if key in low]
        if found:
            last_names = found
        if PROHIBIT_RE.search(low):
            chosen = list(found)
            if not chosen and PRONOUN_RE.search(low):
                chosen = last_names or active_cp
            if not chosen:
                chosen = active_cp
            for name in chosen:
                targets |= _identity_aliases(campaign_id, name, known_names)
    return targets


# ------------------------------------------------------------------- alerts

def _alert(kind: str, severity: str, verification: str, title: str, detail: str,
           fingerprint: str) -> dict:
    return {
        "fingerprint": fingerprint, "kind": kind, "severity": severity,
        "verification": verification, "title": title, "detail": detail,
        "status": "open",
    }


def _objective_alerts(profile: dict, state: dict | None, intel_rows: list[dict],
                      agreements_list: list[dict], recommendations: list[dict] | None,
                      path=None) -> list[dict]:
    alerts: list[dict] = []
    text_fields = [("short_term_objectives", profile.get("short_term_objectives") or ""),
                   ("long_term_objectives", profile.get("long_term_objectives") or ""),
                   ("territorial_ambitions", profile.get("territorial_ambitions") or ""),
                   ("economic_priorities", profile.get("economic_priorities") or ""),
                   ("defensive_priorities", profile.get("defensive_priorities") or ""),
                   ("military_priorities", profile.get("military_priorities") or "")]
    state = state or {}
    province_map: dict[str, dict] = {}
    for province in state.get("provinces", []) or []:
        name = _norm_text(province.get("name") or province.get("province"))
        if name:
            province_map[name.casefold()] = {
                "name": name, "relation": (province.get("relation") or "").casefold(),
                "owner": _norm_text(province.get("owner")),
            }
    for row in intel_rows:
        if row.get("kind") != "province":
            continue
        name = _norm_text(row.get("subject"))
        if name and name.casefold() not in province_map:
            province_map[name.casefold()] = {
                "name": name, "relation": _norm_text(row.get("owner")).casefold(),
                "owner": _norm_text(row.get("owner")),
            }
    resources = dict(state.get("resources") or {})
    for row in intel_rows:
        if row.get("kind") == "resource" and row.get("numeric") is not None:
            resources.setdefault(_norm_text(row.get("subject")).casefold(), row.get("numeric"))

    risky_provinces: set[str] = set()
    for rec in recommendations or []:
        title = _norm_text(rec.get("title"))
        priority = _norm_text(rec.get("priority"))
        if priority not in ("Critical", "High"):
            continue
        for key, info in province_map.items():
            if key in title.casefold() or key in _norm_text(rec.get("evidence")).casefold():
                if any(word in title.casefold() for word in
                       ("exposed", "uprising", "low-morale", "weak", "lost", "at risk")):
                    risky_provinces.add(key)

    for field, raw in text_fields:
        for raw_line in re.split(r"\n+|;\s*", raw):
            line = re.sub(r"^\s*[-*\u2022\d.)]+\s*", "", raw_line).strip()
            if not line:
                continue
            low = line.casefold()
            wants_province = bool(OBJECTIVE_ACTION_RE.search(low))
            for key, info in province_map.items():
                if key not in low:
                    continue
                relation = (info.get("relation") or "").casefold()
                owner = (info.get("owner") or "").casefold()
                enemy_held = relation in ("enemy", "hostile", "foreign") or (
                    owner and owner not in ("self", "player", "you", "") and relation not in ("self", "ally"))
                if wants_province and enemy_held:
                    alerts.append(_alert(
                        "objective", "High", VERIFIED,
                        f"Objective may be difficult: {info['name']} is not under your control",
                        f"Your {PROFILE_LABELS[field].lower()} says: \"{line}\". The latest picture "
                        f"shows {info['name']} as {relation or owner or 'not yours'}.",
                        _fingerprint("objective", field, key, "enemy", line)))
                elif wants_province and key in risky_provinces:
                    alerts.append(_alert(
                        "objective", "High", VERIFIED,
                        f"Objective at risk: {info['name']} needs attention",
                        f"Your {PROFILE_LABELS[field].lower()} says: \"{line}\". A current "
                        f"recommendation marks {info['name']} as exposed or unstable.",
                        _fingerprint("objective", field, key, "risky", line)))
            if field in ("economic_priorities", "short_term_objectives", "long_term_objectives"):
                for resource in RESOURCE_NAMES:
                    if not re.search(rf"\b{resource}\b", low):
                        continue
                    value = resources.get(resource)
                    if value is None or value == "":
                        continue
                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        continue
                    if number <= 0 and field == "economic_priorities" or (
                            number <= 0 and any(word in low for word in
                                                ("stock", "stockpile", "save", "build", "produce",
                                                 "keep", "enough", "surplus", "priority", "resource"))):
                        alerts.append(_alert(
                            "objective", "High", VERIFIED,
                            f"Economic objective at risk: {resource.capitalize()} is at zero",
                            f"Your {PROFILE_LABELS[field].lower()} says: \"{line}\". "
                            f"The latest stockpile for {resource} is {number:g}.",
                            _fingerprint("objective", field, resource, "zero", line)))

    # Information needed when objectives exist but the campaign has no fresh intelligence.
    if profile_has_content(profile) and not intel_rows:
        alerts.append(_alert(
            "information", "Low", INFO, "Additional information required",
            "You have Command Center objectives or instructions, but there is no fresh "
            "campaign intelligence yet. Collect screens or run LiveRecon so the advisor can "
            "measure progress against them.",
            _fingerprint("information", "no-intel")))

    # Known but stale names mentioned in objectives.
    stale_subjects: dict[str, str] = {}
    if path is not None or True:
        try:
            stale_rows = intel.records(profile.get("campaign_id", 0) or 0, include_stale=True,
                                       limit=2000, path=path)
        except Exception:                     # noqa: BLE001
            stale_rows = []
    fresh_keys = {(_norm_text(row.get("subject")).casefold()) for row in intel_rows}
    for row in stale_rows:
        if row.get("stale") and row.get("subject"):
            key = _norm_text(row["subject"]).casefold()
            if key not in fresh_keys and len(key) >= 4:
                stale_subjects.setdefault(key, row["subject"])
    for field in ("short_term_objectives", "long_term_objectives", "territorial_ambitions",
                  "defensive_priorities"):
        raw = profile.get(field) or ""
        low = raw.casefold()
        for key, subject in stale_subjects.items():
            if key in low:
                alerts.append(_alert(
                    "information", "Low", INFO, f"Additional information required: {subject}",
                    f"Your {PROFILE_LABELS[field].lower()} mentions {subject}, but the latest "
                    f"intelligence about it is old. Collect a fresh screen before you rely on it.",
                    _fingerprint("information", field, key)))
    return alerts


def _violation_scan(profile: dict, agreements_list: list[dict], official_map: dict[str, dict],
                    intel_rows: list[dict], state: dict | None) -> tuple[list[dict], set[str]]:
    """Return violation alerts and aliases with a verified violation."""
    alerts: list[dict] = []
    verified_aliases: set[str] = set()
    campaign_id = int(profile.get("campaign_id") or 0)
    known_names = _known_names(campaign_id, state, agreements_list,
                               intel_rows, official_map)
    for item in agreements_list:
        if item.get("status") != "active":
            continue
        cp = item.get("counterparty") or ""
        aliases = _identity_aliases(campaign_id, cp, known_names)
        matches = _match_official(cp, official_map, aliases)
        war_matches = [match for match in matches
                       if _norm_text(match.get("value")).casefold() in ("war", "enemy")]
        if war_matches:
            match = war_matches[0]
            confidence = float(match.get("confidence") or 0.5)
            verified = bool(match.get("confirmed")) or confidence >= 0.6
            verification = VERIFIED if verified else SUSPECTED
            label = "Verified violation" if verified else "Suspected violation"
            detail = (
                f"Official in-game relation with {match.get('subject') or cp} is "
                f"'{match.get('value')}' ({match.get('source', 'diplomacy observation')}, "
                f"confidence {confidence:.0%}). Your player-confirmed "
                f"{agreement_label(item.get('kind') or '').lower()} #{item.get('id')} with "
                f"{cp} is active.")
            if item.get("conditions_invalidate"):
                detail += f" Recorded invalidation condition: {item['conditions_invalidate']}."
            alerts.append(_alert(
                "violation", "High", verification,
                f"{label}: {agreement_label(item.get('kind') or '')} with {cp}",
                detail,
                _fingerprint("violation", item.get("id"), "war",
                             match.get("subject"), match.get("value"))))
            if verified:
                verified_aliases |= aliases
            continue
        # Non-official evidence: hostile records that mention the counterparty.
        suspect_added = False
        for row in intel_rows:
            if row.get("kind") in ("diplomacy", "province", "resource"):
                continue
            haystack = " ".join(_norm_text(row.get(key)) for key in
                                ("subject", "attribute", "value", "notes", "owner", "screen"))
            low = haystack.casefold()
            if not HOSTILE_EVENT_RE.search(low):
                continue
            if not any(alias in low for alias in aliases):
                continue
            alerts.append(_alert(
                "violation", "Medium", SUSPECTED,
                f"Suspected violation: {agreement_label(item.get('kind') or '')} with {cp}",
                f"Reported event appears hostile: {haystack.strip()[:300]}. This is suspected, "
                f"not verified. Check the official diplomacy screen before you act.",
                _fingerprint("violation", item.get("id"), "event", row.get("id"),
                             row.get("value"))))
            suspect_added = True
            break
        if suspect_added:
            continue
        if state:
            for army in state.get("armies", []) or []:
                relation = (army.get("relation") or "").casefold()
                owner = _norm_text(army.get("owner")).casefold()
                if relation not in ("enemy", "hostile"):
                    continue
                if not any(alias in owner for alias in aliases):
                    continue
                alerts.append(_alert(
                    "violation", "Medium", SUSPECTED,
                    f"Suspected violation: {agreement_label(item.get('kind') or '')} with {cp}",
                    f"A force of {army.get('owner')} is marked enemy at "
                    f"{army.get('province') or 'an unknown province'}. This is suspected, not "
                    f"verified. Confirm the official diplomacy status.",
                    _fingerprint("violation", item.get("id"), "enemy-army",
                                 owner, army.get("province"))))
                break
    return alerts, verified_aliases


def _protected_map(profile: dict, agreements_list: list[dict], known_names: list[str],
                   verified_aliases: set[str]
                   ) -> tuple[dict[str, dict], set[str], list[dict]]:
    """Map target aliases to the agreement/instruction that protects them.

    A coalition agreement can name a whole coalition (for example "Western
    coalition") when its member nations are not known. Such a rule is marked
    broad: hostile advice against any unnamed nation is set aside until the
    player lists the members in the counterparty field.
    """
    protected: dict[str, dict] = {}
    broad: list[dict] = []
    campaign_id = int(profile.get("campaign_id") or 0)
    active = [item for item in agreements_list if item.get("status") == "active"]
    for item in active:
        cp = item.get("counterparty") or ""
        aliases = _identity_aliases(campaign_id, cp, known_names)
        if aliases & verified_aliases:
            continue
        source = {
            "counterparty": item.get("counterparty"), "agreement_id": item.get("id"),
            "kind": item.get("kind"), "label": agreement_label(item.get("kind") or ""),
            "source": "agreement",
        }
        for alias in aliases:
            protected.setdefault(alias, source)
        resolved_members: list[str] = []
        try:
            from . import military
            resolved = military.resolve_name(campaign_id, cp)
            if resolved.get("status") == "confirmed":
                resolved_members = resolved.get("members") or []
        except Exception:                 # noqa: BLE001
            resolved_members = []
        cp_low = cp.casefold()
        if (any(word in cp_low for word in ("coalition", "alliance", "bloc", "pact"))
                and not resolved_members):
            member_named = any(
                len(name) >= 4 and name.casefold() != cp_low
                and not any(word in name.casefold() for word in ("coalition", "alliance", "bloc", "pact"))
                and name.casefold() in cp_low for name in known_names)
            if not member_named:
                broad.append(source)
    instruction_targets = _restriction_targets(profile, active, known_names, campaign_id)
    for alias in instruction_targets:
        if alias in verified_aliases:
            continue
        display = next((name for name in known_names if name.casefold() == alias), alias)
        protected.setdefault(alias, {
            "counterparty": display, "agreement_id": None, "kind": "instruction",
            "label": "player instruction", "source": "instruction",
        })
    return protected, instruction_targets, broad


def _target_in_text(text: str, protected: dict[str, dict]) -> tuple[str, dict] | None:
    low = text.casefold()
    for alias in sorted(protected, key=len, reverse=True):
        if len(alias) >= 3 and alias in low:
            return alias, protected[alias]
    return None


def _profile_conflicts(profile: dict, protected: dict[str, dict],
                       broad: list[dict] | None = None) -> list[dict]:
    alerts: list[dict] = []
    for field in ("military_priorities", "territorial_ambitions", "short_term_objectives",
                  "long_term_objectives"):
        raw = profile.get(field) or ""
        for line in re.split(r"\n+|;\s*", raw):
            line = re.sub(r"^\s*[-*\u2022\d.)]+\s*", "", line).strip()
            if not line:
                continue
            hit = _target_in_text(line, protected)
            source = hit[1] if hit else (broad[0] if (broad and HOSTILE_RE.search(line)) else None)
            if source and HOSTILE_RE.search(line):
                alias = hit[0] if hit else source["counterparty"].casefold()
                alerts.append(_alert(
                    "strategy_conflict", "Medium", VERIFIED,
                    f"Campaign priority conflicts with agreement with {source['counterparty']}",
                    f"Your {PROFILE_LABELS[field].lower()} says \"{line}\", but an active "
                    f"agreement or instruction protects {source['counterparty']}. Revise one "
                    f"of them if your intent has changed.",
                    _fingerprint("profile-conflict", field, alias, line)))
    return alerts


def protection_status(campaign_id: int, text: str, state: dict | None = None,
                      path=None) -> dict:
    """Return whether text is covered by an active agreement/instruction."""
    expire_due_agreements(campaign_id, path=path)
    profile = get_profile(campaign_id, path=path)
    agreements_list = _raw_agreements(campaign_id, path=path)
    intel_rows = intel.records(campaign_id, include_stale=False, limit=3000, path=path)
    official_map = _official_map(campaign_id, state=state, path=path)
    known_names = _known_names(campaign_id, state, agreements_list, intel_rows, official_map)
    _violations, verified_aliases = _violation_scan(profile, agreements_list, official_map,
                                                    intel_rows, state)
    protected, _targets, broad = _protected_map(profile, agreements_list, known_names,
                                                verified_aliases)
    hit = _target_in_text(text or "", protected)
    aliases = _identity_aliases(campaign_id, text or "", known_names)
    verified_match = bool(aliases & verified_aliases)
    return {
        "protected": bool(hit),
        "matched_alias": hit[0] if hit else None,
        "source": hit[1] if hit else None,
        "verified_violation": verified_match,
        "broad_sources": broad,
    }


def _guard_recommendations(recommendations: list[dict] | None, protected: dict[str, dict],
                           broad: list[dict] | None = None
                           ) -> tuple[list[dict], list[dict]]:
    """Set aside draft advice that conflicts with a player-confirmed agreement/instruction."""
    guarded: list[dict] = []
    conflicts: list[dict] = []
    for original in recommendations or []:
        rec = dict(original)
        rec["stats"] = dict(rec.get("stats") or {})
        text = " ".join(_norm_text(rec.get(key)) for key in
                        ("title", "evidence", "action", "benefit", "risk"))
        hit = _target_in_text(text, protected)
        hostile = bool(HOSTILE_RE.search(text))
        border_offer = bool(BORDER_OFFER_RE.search(text))
        if not hit and hostile and broad:
            source = broad[0]
            hit = (source["counterparty"].casefold(), source)
        if hit and (hostile or border_offer):
            alias, source = hit
            cp = source["counterparty"]
            orig_title = rec.get("title") or "draft advice"
            new_rec = {
                **rec,
                "priority": "Low",
                "category": "Diplomacy",
                "title": f"Keep your agreement with {cp}",
                "evidence": "Automatic draft advice conflicted with your player-confirmed "
                            "agreement or instruction. The draft was set aside.",
                "action": f"Respect the active {source['label']} with {cp}. Keep only defensive "
                          "plans on that border while the agreement is active.",
                "benefit": "Keeps your diplomatic agreement and finishing plan intact.",
                "risk": "Ignoring a player-confirmed agreement can break trust with that side.",
                "confidence": "High",
                "stats": {
                    **rec.get("stats", {}),
                    "command_guarded": True,
                    "guarded_target": cp,
                    "guarded_reason": source["source"],
                    "original_title": orig_title,
                    "original_category": original.get("category"),
                },
                "missing": "",
                "command_note": "Adjusted by the Campaign Command Center.",
            }
            if original.get("sources"):
                new_rec["sources"] = original["sources"]
            guarded.append(new_rec)
            conflicts.append(_alert(
                "strategy_conflict", "Medium", VERIFIED,
                f"Strategy conflict: draft advice about {cp} was set aside",
                f"Draft advice '{orig_title}' conflicted with your "
                f"{'active ' + source['label'] if source['source'] == 'agreement' else 'instruction'}"
                f" about {cp}. It was replaced with agreement-safe advice.",
                _fingerprint("strategy-conflict", source["source"], source.get("agreement_id"),
                             alias, orig_title)))
            continue
        guarded.append(rec)
    return guarded, conflicts


def evaluate_alerts(campaign_id: int, state: dict | None = None,
                    recommendations: list[dict] | None = None,
                    extra_conflicts: list[dict] | None = None,
                    persist: bool = True, path=None) -> dict:
    """Evaluate agreements, objectives and instructions. Return and store open alerts."""
    expire_due_agreements(campaign_id, path=path)
    profile = get_profile(campaign_id, path=path)
    agreements_list = _raw_agreements(campaign_id, path=path)
    intel_rows = intel.records(campaign_id, include_stale=False, limit=3000, path=path)
    official_map = _official_map(campaign_id, state=state, path=path)
    known_names = _known_names(campaign_id, state, agreements_list, intel_rows, official_map)

    violations, verified_aliases = _violation_scan(profile, agreements_list, official_map,
                                                   intel_rows, state)
    alerts: list[dict] = list(violations)

    # Official in-game status vs the status recorded with each player agreement.
    now = _now()
    for item in agreements_list:
        aliases = _identity_aliases(campaign_id, item.get("counterparty") or "", known_names)
        matches = _match_official(item.get("counterparty") or "", official_map, aliases)
        current = matches[0] if matches else None
        stored = _norm_text(item.get("official_status")).casefold() or "unknown"
        if current:
            value = _norm_text(current.get("value"))
            confidence = float(current.get("confidence") or 0.5)
            if stored not in ("", "unknown") and value.casefold() != stored:
                if value.casefold() not in ("war", "enemy"):
                    verification = VERIFIED if (current.get("confirmed") or confidence >= 0.6) else SUSPECTED
                    alerts.append(_alert(
                        "diplomacy_change", "Medium", verification,
                        f"Diplomatic circumstances changed with {item['counterparty']}",
                        f"Official in-game status was recorded as '{stored}' and is now "
                        f"'{value}' ({current.get('source', 'diplomacy observation')}, "
                        f"confidence {confidence:.0%}). Check your agreement terms.",
                        _fingerprint("diplomacy", item["id"], stored, value.casefold())))
                if persist:
                    with db.connect(path) as conn:
                        conn.execute(
                            "UPDATE command_agreement SET official_status = ?, official_seen_at = ? "
                            "WHERE id = ?", (value, current.get("observed_at") or now, item["id"]))
                item["official_status"] = value
            elif stored == "unknown" and persist:
                with db.connect(path) as conn:
                    conn.execute(
                        "UPDATE command_agreement SET official_status = ?, official_seen_at = ? "
                        "WHERE id = ?", (value, current.get("observed_at") or now, item["id"]))
                item["official_status"] = value
        elif item.get("status") == "active" and stored == "unknown":
            alerts.append(_alert(
                "information", "Low", INFO,
                f"Additional information required: official status with {item['counterparty']}",
                f"Your player-confirmed {agreement_label(item.get('kind') or '').lower()} with "
                f"{item['counterparty']} is active, but no official in-game diplomatic status "
                f"has been observed for that side. Open Diplomacy and collect intelligence.",
                _fingerprint("information", "official-status", item["id"])))

    alerts.extend(_objective_alerts(profile, state, intel_rows, agreements_list,
                                    recommendations, path=path))

    protected, _instruction_targets, broad = _protected_map(
        profile, agreements_list, known_names, verified_aliases)
    alerts.extend(_profile_conflicts(profile, protected, broad))
    if extra_conflicts:
        alerts.extend(extra_conflicts)
    elif recommendations:
        _guarded, detected = _guard_recommendations(recommendations, protected, broad)
        alerts.extend(detected)

    # Deduplicate by fingerprint, keeping the most severe copy.
    by_fingerprint: dict[str, dict] = {}
    for alert in alerts:
        key = alert["fingerprint"]
        existing = by_fingerprint.get(key)
        if existing is None:
            by_fingerprint[key] = alert
        elif SEVERITIES.index(alert["severity"]) < SEVERITIES.index(existing["severity"]):
            by_fingerprint[key] = alert

    if persist:
        computed_keys = set(by_fingerprint)
        with db.connect(path) as conn:
            existing_rows = conn.execute(
                "SELECT * FROM command_alert WHERE campaign_id = ?", (int(campaign_id),)).fetchall()
            existing = {row["fingerprint"]: dict(row) for row in existing_rows}
            for key, alert in by_fingerprint.items():
                old = existing.get(key)
                if old:
                    status = old.get("status") or "open"
                    if status == "resolved":
                        status = "open"          # the condition came back: alert again
                    conn.execute(
                        "UPDATE command_alert SET kind = ?, severity = ?, verification = ?, "
                        "title = ?, detail = ?, status = ?, updated_at = ?, resolved_at = NULL "
                        "WHERE id = ?",
                        (alert["kind"], alert["severity"], alert["verification"],
                         alert["title"], alert["detail"], status, now, old["id"]))
                    alert["id"] = old["id"]
                    alert["status"] = status
                    alert["created_at"] = old.get("created_at")
                    alert["updated_at"] = now
                else:
                    cur = conn.execute(
                        "INSERT INTO command_alert (campaign_id, fingerprint, kind, severity, "
                        "verification, title, detail, status, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,'open',?,?)",
                        (int(campaign_id), key, alert["kind"], alert["severity"],
                         alert["verification"], alert["title"], alert["detail"], now, now))
                    alert["id"] = int(cur.lastrowid)
                    alert["status"] = "open"
                    alert["created_at"] = now
                    alert["updated_at"] = now
            for key, old in existing.items():
                if key not in computed_keys and old.get("status") == "open":
                    conn.execute(
                        "UPDATE command_alert SET status = 'resolved', updated_at = ?, "
                        "resolved_at = ? WHERE id = ?", (now, now, old["id"]))
            conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    else:
        for alert in by_fingerprint.values():
            alert.setdefault("id", None)
            alert.setdefault("status", "open")
            alert.setdefault("created_at", now)
            alert.setdefault("updated_at", now)

    ordered = sorted(by_fingerprint.values(),
                     key=lambda item: (item.get("status") != "open",
                                       SEVERITIES.index(item["severity"]),
                                       item.get("id") or 0))
    return {
        "campaign_id": int(campaign_id),
        "profile": profile,
        "alerts": ordered,
        "open_alerts": [item for item in ordered if item.get("status") == "open"],
        "verified_violations": [item for item in ordered if item["kind"] == "violation"
                                and item["verification"] == VERIFIED],
        "suspected_violations": [item for item in ordered if item["kind"] == "violation"
                                 and item["verification"] == SUSPECTED],
        "verified_targets": sorted(verified_aliases),
        "open_count": sum(1 for item in ordered if item.get("status") == "open"),
    }


# ---------------------------------------------------------------- advisor use

def guard_recommendations(campaign_id: int, recommendations: list[dict] | None,
                          state: dict | None = None, path=None,
                          return_conflicts: bool = False):
    """Return advice that respects active player agreements and instructions."""
    expire_due_agreements(campaign_id, path=path)
    profile = get_profile(campaign_id, path=path)
    agreements_list = _raw_agreements(campaign_id, path=path)
    intel_rows = intel.records(campaign_id, include_stale=False, limit=3000, path=path)
    official_map = _official_map(campaign_id, state=state, path=path)
    _violations, verified_aliases = _violation_scan(profile, agreements_list, official_map,
                                                    intel_rows, state)
    known_names = _known_names(campaign_id, state, agreements_list, intel_rows, official_map)
    protected, _targets, broad = _protected_map(profile, agreements_list, known_names,
                                                verified_aliases)
    guarded, conflicts = _guard_recommendations(recommendations, protected, broad)
    if return_conflicts:
        return guarded, conflicts
    return guarded


def apply_command_context(campaign_id: int, recommendations: list[dict] | None,
                          state: dict | None = None, path=None) -> list[dict]:
    """Guard recommendations and refresh alerts. Used by the advisor and app."""
    guarded, conflicts = guard_recommendations(
        campaign_id, recommendations, state=state, path=path, return_conflicts=True)
    evaluate_alerts(campaign_id, state=state, recommendations=guarded,
                    extra_conflicts=conflicts, path=path)
    return guarded


def alerts(campaign_id: int, include_resolved: bool = False, path=None) -> list[dict]:
    sql = "SELECT * FROM command_alert WHERE campaign_id = ?"
    if not include_resolved:
        sql += " AND status = 'open'"
    sql += " ORDER BY CASE severity WHEN 'Critical' THEN 0 WHEN 'High' THEN 1 " \
           "WHEN 'Medium' THEN 2 ELSE 3 END, id DESC"
    with db.connect(path) as conn:
        rows = conn.execute(sql, (int(campaign_id),)).fetchall()
    return [dict(row) for row in rows]


def dismiss_alert(alert_id: int, path=None) -> None:
    with db.connect(path) as conn:
        conn.execute("UPDATE command_alert SET status = 'dismissed', updated_at = ? "
                     "WHERE id = ?", (_now(), int(alert_id)))


def log_history(campaign_id: int, entity_type: str, entity_id: int | None, action: str,
                summary: str, snapshot: dict | None = None, path=None) -> int:
    """Record a player action (for example an intelligence correction) in history."""
    now = _now()
    with db.connect(path) as conn:
        row_id = _add_history(conn, campaign_id, entity_type, entity_id, action, summary,
                              snapshot, now)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    return row_id


def alert_label(alert: dict) -> str:
    """Readable label that separates verified and suspected violations."""
    if alert.get("kind") == "violation":
        return ("VERIFIED VIOLATION" if alert.get("verification") == VERIFIED
                else "SUSPECTED VIOLATION")
    return {
        "objective": "OBJECTIVE AT RISK",
        "strategy_conflict": "STRATEGY CONFLICT",
        "diplomacy_change": "DIPLOMATIC CHANGE",
        "information": "INFORMATION NEEDED",
    }.get(alert.get("kind") or "", (alert.get("kind") or "ALERT").upper().replace("_", " "))


# --------------------------------------------------------------- text output

def profile_lines(profile: dict | None, only_filled: bool = True) -> list[str]:
    if not profile:
        return []
    lines = []
    for key in PROFILE_FIELDS:
        value = _norm_text(profile.get(key))
        if not value and only_filled:
            continue
        if key == "instructions":
            continue
        lines.append(f"{PROFILE_LABELS[key]}: {value or '(not set)'}")
    return lines


def agreement_lines(agreements_list: list[dict], include_inactive: bool = True) -> list[str]:
    lines = []
    for item in agreements_list:
        if not include_inactive and item.get("status") != "active":
            continue
        official = item.get("current_official_status") or item.get("official_status") or "unknown"
        status = item.get("status") or "active"
        parts = [
            f"#{item['id']} {agreement_label(item.get('kind') or '')} with "
            f"{item.get('counterparty')} [{status}]",
            "player-confirmed" if item.get("player_confirmed", True) else "not player-confirmed",
            f"official in-game status: {official}",
        ]
        if item.get("terms"):
            parts.append(f"terms: {item['terms']}")
        if item.get("agreed_position"):
            parts.append(f"agreed finishing position: {item['agreed_position']}")
        if item.get("conditions_invalidate"):
            parts.append(f"invalidated by: {item['conditions_invalidate']}")
        if item.get("expires_at"):
            parts.append(f"expires: {item['expires_at']}")
        lines.append(" | ".join(parts))
    return lines


def context_text(campaign_id: int, state: dict | None = None, path=None) -> str:
    """Text injected into the advisor chat so it follows the player's intent."""
    profile = get_profile(campaign_id, path=path)
    agreements_list = agreements(campaign_id, path=path)
    open_alerts = evaluate_alerts(campaign_id, state=state, persist=True, path=path)["alerts"]
    open_alerts = [item for item in open_alerts if item.get("status") == "open"]
    has_any = profile_has_content(profile) or bool(agreements_list)
    if not has_any and not open_alerts:
        return ""
    lines = ["CAMPAIGN COMMAND CENTER (player-confirmed intent; follow it unless the player revises it):"]
    lines.extend(profile_lines(profile))
    instructions = _norm_text(profile.get("instructions"))
    if instructions:
        lines.append(f"Campaign instructions (revision {profile.get('instructions_revision', 0)}): "
                     f"{instructions}")
    elif profile.get("instructions_revoked"):
        lines.append("Campaign instructions: revoked by the player.")
    active = [item for item in agreements_list if item.get("status") == "active"]
    if agreements_list:
        lines.append("Player-confirmed diplomatic agreements (separate from official in-game status):")
        if active:
            lines += [f"  - {line}" for line in agreement_lines(active)]
        inactive = [item for item in agreements_list if item.get("status") != "active"]
        if inactive:
            lines += [f"  - {line}" for line in agreement_lines(inactive[:6])]
    if open_alerts:
        lines.append("Strategic alerts:")
        for item in open_alerts[:12]:
            lines.append(f"  - [{alert_label(item)}] {item['title']}: {item['detail']}")
    lines.append("Advisory rules: never recommend hostile action against an active agreement "
                 "or instruction unless a violation is verified. If information is missing, "
                 "say what to check next.")
    return "\n".join(lines)


def advisor_summary(campaign_id: int, path=None) -> str:
    """Short one-line summary for the dashboard and sidebar."""
    profile = get_profile(campaign_id, path=path)
    agreements_list = agreements(campaign_id, path=path)
    active = [item for item in agreements_list if item.get("status") == "active"]
    open_alerts = alerts(campaign_id, path=path)
    verified = [a for a in open_alerts if a.get("kind") == "violation"
                and a.get("verification") == VERIFIED]
    suspected = [a for a in open_alerts if a.get("kind") == "violation"
                 and a.get("verification") == SUSPECTED]
    parts = []
    finish = _norm_text(profile.get("desired_finish"))
    parts.append(f"finish: {finish}" if finish else "finish: not set")
    parts.append(f"active agreements: {len(active)}")
    parts.append(f"alerts: {len(open_alerts)} ({len(verified)} verified violation(s), "
                 f"{len(suspected)} suspected violation(s))")
    return "  |  ".join(parts)


def diplomacy_lines(campaign_id: int, path=None) -> list[str]:
    agreements_list = agreements(campaign_id, path=path)
    lines = ["YOUR AGREEMENTS (player-confirmed) AND OFFICIAL IN-GAME STATUS"]
    if not agreements_list:
        lines.append("  No player-confirmed agreements recorded. Add them in the Campaign Command Center.")
    else:
        for item in agreements_list:
            if item.get("status") != "active":
                continue
            lines.append("  " + agreement_lines([item])[0])
        inactive = [item for item in agreements_list if item.get("status") != "active"]
        if inactive:
            lines.append("  Inactive agreements kept for history:")
            for item in inactive[:8]:
                lines.append("    " + agreement_lines([item])[0])
    open_alerts = alerts(campaign_id, path=path)
    if open_alerts:
        lines.append("")
        lines.append("DIPLOMATIC ALERTS")
        for item in open_alerts:
            if item.get("kind") in ("violation", "diplomacy_change", "information"):
                lines.append(f"  [{alert_label(item)}] {item['title']}: {item['detail']}")
    return lines


def economy_lines(campaign_id: int, path=None) -> list[str]:
    profile = get_profile(campaign_id, path=path)
    lines = ["CAMPAIGN ECONOMIC CONTEXT"]
    economic = _norm_text(profile.get("economic_priorities"))
    victory = _norm_text(profile.get("victory_conditions"))
    if economic:
        lines.append(f"  Economic priorities: {economic}")
    if victory:
        lines.append(f"  Victory conditions: {victory}")
    if not economic and not victory:
        lines.append("  No economic priorities recorded in the Campaign Command Center.")
    open_alerts = alerts(campaign_id, path=path)
    relevant = [item for item in open_alerts if item.get("kind") == "objective"]
    if relevant:
        lines.append("  Objective alerts:")
        for item in relevant:
            lines.append(f"    [{alert_label(item)}] {item['title']}: {item['detail']}")
    return lines


def summary_for_campaign(campaign_id: int, path=None) -> dict:
    """Bundle used by UI refresh (does not run a new alert evaluation)."""
    return {
        "profile": get_profile(campaign_id, path=path),
        "agreements": agreements(campaign_id, path=path),
        "alerts": alerts(campaign_id, path=path),
        "history": history(campaign_id, limit=60, path=path),
        "summary": advisor_summary(campaign_id, path=path),
    }
