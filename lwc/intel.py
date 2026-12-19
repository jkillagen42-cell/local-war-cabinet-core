"""Campaign intelligence store.

Every collection method writes here: live analysis, uploads, recordings. A new
observation never deletes an older one. The older row is marked stale instead, so
the history stays intact and two campaigns never mix.

Rows are small dictionaries:
    category   domestic | foreign | historical
    kind       province | army | resource | building | espionage | diplomacy |
               research | production | battle | report | economy | world
    subject    province name, country name, army label or "nation"
    attribute  morale | production | stockpile | unit | building | relation ...
    value      the text as read ("63", "Infantry Type 1940 x20")
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone

from . import db

# Evidence states shown to the user. Only a person can confirm a fact.
STATUS_CONFIRMED = "confirmed"
STATUS_PROVISIONAL = "provisional"
STATUS_ESTIMATED = "estimated"
STATUS_HYPOTHESIS = "hypothesis"
STATUS_STALE = "stale"
STATUS_UNKNOWN = "unknown"
STATUS_DISPUTED = "disputed"
STATUS_RETIRED = "retired"
STATUSES = (STATUS_CONFIRMED, STATUS_PROVISIONAL, STATUS_ESTIMATED,
            STATUS_HYPOTHESIS, STATUS_STALE, STATUS_UNKNOWN, STATUS_DISPUTED,
            STATUS_RETIRED)


def _default_status(record: dict, confirmed: int, confidence: float) -> str:
    if record.get("status"):
        return str(record["status"])
    if confirmed:
        return STATUS_CONFIRMED
    if record.get("evidence_class") == "inferred" or confidence < 0.5:
        return STATUS_HYPOTHESIS
    return STATUS_ESTIMATED


def display_status(row: dict) -> str:
    """State shown for one record: retired, disputed, stale, confirmed, then its own status."""
    status = row.get("status") or STATUS_UNKNOWN
    if status == STATUS_RETIRED:
        return STATUS_RETIRED
    if status == STATUS_DISPUTED:
        return STATUS_DISPUTED
    if row.get("stale"):
        return STATUS_STALE
    if row.get("confirmed"):
        return STATUS_CONFIRMED
    return status if status in STATUSES else STATUS_UNKNOWN


def _is_protected(row) -> bool:
    """Human-confirmed, manual, disputed or retired rows are never changed by live reads."""
    try:
        status = row["status"]
    except (KeyError, IndexError):
        status = None
    if status is None and isinstance(row, dict):
        status = row.get("status")
    return (bool(row["confirmed"]) or (row["evidence_class"] or "") == "manual"
            or status in (STATUS_DISPUTED, STATUS_RETIRED))


CATEGORIES = ("domestic", "foreign", "historical")

KIND_CATEGORY = {
    "province": "domestic", "resource": "domestic", "economy": "domestic",
    "building": "domestic", "production": "domestic", "research": "domestic",
    "army": "domestic", "morale": "domestic", "construction": "domestic",
    "country": "foreign", "formation": "foreign", "espionage": "foreign",
    "diplomacy": "foreign", "territory": "foreign", "capability": "foreign",
    "battle": "historical", "spy": "historical", "change": "historical",
    "assessment": "historical", "report": "historical", "world": "historical",
}

# What a complete picture of a campaign needs. Used for guided collection and for
# the completeness bar. The percentage is coverage of these groups, not a made-up
# accuracy score.
NEEDS = (
    ("province", "Owned provinces and their morale", "Open Province Administration"),
    ("resource", "Resource stockpiles", "Open your resource overview"),
    ("production", "Production per province", "Open Province Administration"),
    ("army", "Your armies and their composition", "Inspect your army formations"),
    ("building", "Buildings and levels", "Open a province, or Province Administration"),
    ("research", "Research progress", "Open the research tree"),
    ("diplomacy", "Relations and coalition", "Open diplomacy"),
    ("espionage", "Enemy provinces and buildings", "Scroll through espionage reports"),
    ("battle", "Combat reports", "Open the newspaper or battle reports"),
)


def _row_to_dict(row) -> dict:
    item = dict(row)
    if item.get("data"):
        try:
            item["data"] = json.loads(item["data"])
        except (json.JSONDecodeError, TypeError):
            item["data"] = {}
    if item.get("provenance"):
        try:
            item["provenance"] = json.loads(item["provenance"])
        except (json.JSONDecodeError, TypeError):
            item["provenance"] = {}
    return item


def _records_changed(campaign_id: int, kind: str = "intel") -> None:
    """Notify the attached event hub; a no-op when no hub is running."""
    try:
        from . import events
        events.publish(campaign_id, kind)
    except Exception:                                  # noqa: BLE001 - writes must not fail
        pass


def add(campaign_id: int, records: list[dict], session: str = "", source: str = "",
        commit: bool = True, path=None) -> dict:
    """Store observations. Returns {"added": n, "updated": n, "stale": n}.

    A record with the same subject and attribute but a different value marks the
    older row stale. The older row is kept for the history view.
    """
    added = updated = staled = 0
    now = db.now_iso()
    with db.connect(path) as conn:
        for record in records:
            kind = (record.get("kind") or "report").strip()
            subject = (record.get("subject") or "unknown").strip()[:120]
            attribute = (record.get("attribute") or "").strip()[:60]
            value = record.get("value")
            value_text = None if value is None else str(value)[:400]
            category = record.get("category") or KIND_CATEGORY.get(kind, "historical")
            observed = record.get("observed_at") or now
            confidence = float(record.get("confidence", 0.5) or 0.5)
            confidence = min(1.0, max(0.0, confidence))
            evidence = record.get("evidence_class") or "observed"
            data = record.get("data")
            # Keep the screenshot provenance: a record may carry its own source path.
            row_source = record.get("source") or source
            confirmed_flag = int(bool(record.get("confirmed")))
            status = _default_status(record, confirmed_flag, confidence)
            method = record.get("method")
            provenance = record.get("provenance")
            existing = conn.execute(
                "SELECT id, value FROM intel_record WHERE campaign_id = ? AND kind = ? "
                "AND subject = ? AND attribute = ? AND stale = 0",
                (campaign_id, kind, subject, attribute)).fetchall()
            same = [row for row in existing if (row["value"] or "") == (value_text or "")]
            if same:
                conn.execute(
                    "UPDATE intel_record SET observed_at = ?, confidence = MAX(confidence, ?), "
                    "confirmed = MAX(confirmed, ?), "
                    "status = CASE WHEN ? = 1 THEN 'confirmed' ELSE status END WHERE id = ?",
                    (observed, confidence, confirmed_flag, confirmed_flag, same[0]["id"]))
                updated += 1
                continue
            for row in existing:
                conn.execute("UPDATE intel_record SET stale = 1 WHERE id = ?", (row["id"],))
                staled += 1
            try:
                conn.execute(
                    "INSERT INTO intel_record (campaign_id, session, category, kind, subject, "
                    "attribute, value, numeric, confidence, evidence_class, confirmed, stale, "
                    "observed_at, report_date, source, screen, notes, data, status, method, "
                    "provenance) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (campaign_id, session, category, kind, subject, attribute, value_text,
                     record.get("numeric"), confidence, evidence, confirmed_flag,
                     int(bool(record.get("stale"))), observed, record.get("report_date"),
                     row_source, record.get("screen"), record.get("notes"),
                     json.dumps(data, ensure_ascii=False) if data else None, status, method,
                     json.dumps(provenance, ensure_ascii=False) if provenance else None))
                added += 1
            except Exception:            # duplicate key from a racing session
                updated += 1
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    _records_changed(campaign_id, "intel_added")
    return {"added": added, "updated": updated, "stale": staled}


def add_live(campaign_id: int, records: list[dict], session: str = "", source: str = "",
             method: str = "", provenance: dict | None = None, path=None) -> dict:
    """Store automatic live observations as provisional intelligence.

    Rules:
    - Never sets confirmed=1 and never changes a confirmed or manual row.
    - A different reading against a confirmed/manual row opens a conflict.
    - A different reading against a provisional row marks the old row stale.
    - The same value refreshes the provisional row; no duplicate row is made.
    """
    added = matched = staled = revived = conflicts_added = 0
    now = db.now_iso()
    with db.connect(path) as conn:
        for record in records:
            kind = (record.get("kind") or "report").strip()
            subject = (record.get("subject") or "unknown").strip()[:120]
            attribute = (record.get("attribute") or "").strip()[:60]
            value = record.get("value")
            value_text = None if value is None else str(value)[:400]
            category = record.get("category") or KIND_CATEGORY.get(kind, "historical")
            observed = record.get("observed_at") or now
            confidence = min(1.0, max(0.0, float(record.get("confidence", 0.5) or 0.5)))
            row_source = record.get("source") or source
            row_method = record.get("method") or method
            row_prov = record.get("provenance") or provenance
            prov_json = json.dumps(row_prov, ensure_ascii=False) if row_prov else None
            data = record.get("data")
            rows = conn.execute(
                "SELECT id, value, confirmed, evidence_class, status, stale FROM intel_record "
                "WHERE campaign_id = ? AND kind = ? AND subject = ? AND attribute = ?",
                (campaign_id, kind, subject, attribute)).fetchall()
            current = [row for row in rows if not row["stale"]]
            same_current = [row for row in current if (row["value"] or "") == (value_text or "")]
            if same_current:
                row = same_current[0]
                if not _is_protected(row):
                    conn.execute(
                        "UPDATE intel_record SET observed_at = ?, confidence = MAX(confidence, ?), "
                        "source = ?, method = ?, provenance = ?, status = 'provisional' WHERE id = ?",
                        (observed, confidence, row_source, row_method, prov_json, row["id"]))
                matched += 1
                continue
            protected = [row for row in current if _is_protected(row)]
            if protected:
                row = protected[0]
                payload = {
                    "category": category, "kind": kind, "subject": subject,
                    "attribute": attribute, "value": value_text, "numeric": record.get("numeric"),
                    "confidence": confidence, "source": row_source, "screen": record.get("screen"),
                    "method": row_method, "provenance": row_prov, "data": data,
                }
                cur = conn.execute(
                    "INSERT OR IGNORE INTO intel_conflict (campaign_id, kind, subject, attribute, "
                    "confirmed_record_id, confirmed_value, new_value, confidence, source, session, "
                    "payload, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,'open',?)",
                    (campaign_id, kind, subject, attribute, row["id"], row["value"], value_text,
                     confidence, row_source, session, json.dumps(payload, ensure_ascii=False), now))
                if cur.rowcount:
                    conflicts_added += 1
                continue
            for row in current:
                conn.execute("UPDATE intel_record SET stale = 1 WHERE id = ?", (row["id"],))
                staled += 1
            old_same = next((row for row in rows if (row["value"] or "") == (value_text or "")), None)
            if old_same is not None:
                if _is_protected(old_same):
                    # A manual, confirmed, disputed or retired row is never revived by OCR.
                    matched += 1
                    continue
                conn.execute(
                    "UPDATE intel_record SET stale = 0, observed_at = ?, confidence = MAX(confidence, ?), "
                    "source = ?, method = ?, provenance = ?, status = CASE WHEN confirmed = 1 OR "
                    "evidence_class = 'manual' THEN status ELSE 'provisional' END WHERE id = ?",
                    (observed, confidence, row_source, row_method, prov_json, old_same["id"]))
                revived += 1
                continue
            try:
                conn.execute(
                    "INSERT INTO intel_record (campaign_id, session, category, kind, subject, "
                    "attribute, value, numeric, confidence, evidence_class, confirmed, stale, "
                    "observed_at, report_date, source, screen, notes, data, status, method, "
                    "provenance) VALUES (?,?,?,?,?,?,?,?,?,?,0,0,?,?,?,?,?,?, 'provisional', ?, ?)",
                    (campaign_id, session, category, kind, subject, attribute, value_text,
                     record.get("numeric"), confidence, "observed", observed,
                     record.get("report_date"), row_source, record.get("screen"),
                     record.get("notes"), json.dumps(data, ensure_ascii=False) if data else None,
                     row_method, prov_json))
                added += 1
            except Exception:            # duplicate key from a racing write
                matched += 1
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    _records_changed(campaign_id, "intel_live")
    return {"added": added, "matched": matched, "staled": staled, "revived": revived,
            "conflicts": conflicts_added}


def log_screen(campaign_id: int, session: str, screen: str, status: str, method: str = "",
               seconds: float | None = None, source: str = "", frame: int | None = None,
               note: str = "", path=None) -> int:
    """Log one analysed live frame (including unsupported screens) for later work."""
    with db.connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO live_screen_log (campaign_id, session, observed_at, screen, status, "
            "method, seconds, source, frame, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (campaign_id, session, db.now_iso(), screen, status, method,
             None if seconds is None else float(seconds), source, frame, note))
        return int(cur.lastrowid)


def screen_log(campaign_id: int, limit: int = 100, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM live_screen_log WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
            (campaign_id, limit)).fetchall()
        return [dict(row) for row in rows]


def screen_summary(campaign_id: int, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT screen, status, COUNT(*) AS count FROM live_screen_log "
            "WHERE campaign_id = ? GROUP BY screen, status ORDER BY screen, status",
            (campaign_id,)).fetchall()
        return [dict(row) for row in rows]


def conflicts(campaign_id: int, include_resolved: bool = False, path=None) -> list[dict]:
    sql = "SELECT * FROM intel_conflict WHERE campaign_id = ?"
    if not include_resolved:
        sql += " AND status = 'open'"
    sql += " ORDER BY id DESC"
    with db.connect(path) as conn:
        out = []
        for row in conn.execute(sql, (campaign_id,)).fetchall():
            item = dict(row)
            if item.get("payload"):
                try:
                    item["payload"] = json.loads(item["payload"])
                except (json.JSONDecodeError, TypeError):
                    item["payload"] = {}
            out.append(item)
        return out


def open_conflict_count(campaign_id: int, path=None) -> int:
    with db.connect(path) as conn:
        return int(conn.execute(
            "SELECT COUNT(*) FROM intel_conflict WHERE campaign_id = ? AND status = 'open'",
            (campaign_id,)).fetchone()[0])


def provisional_count(campaign_id: int, path=None) -> int:
    with db.connect(path) as conn:
        return int(conn.execute(
            "SELECT COUNT(*) FROM intel_record WHERE campaign_id = ? AND stale = 0 "
            "AND confirmed = 0 AND status = 'provisional'", (campaign_id,)).fetchone()[0])


def resolve_conflict(conflict_id: int, accept_new: bool, path=None) -> dict:
    """Resolve one conflict. The user decides; only this path can confirm a new value."""
    now = db.now_iso()
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM intel_conflict WHERE id = ?",
                           (int(conflict_id),)).fetchone()
        if row is None:
            raise ValueError("Conflict not found.")
        if row["status"] != "open":
            raise ValueError("Conflict is already resolved.")
        if not accept_new:
            conn.execute(
                "UPDATE intel_conflict SET status = 'resolved', resolution = 'kept_confirmed', "
                "resolved_value = ?, resolved_at = ? WHERE id = ?",
                (row["confirmed_value"], now, row["id"]))
            _records_changed(int(row["campaign_id"]), "conflict_resolved")
            return {"resolved": "kept_confirmed", "conflict_id": row["id"],
                    "value": row["confirmed_value"]}
        payload: dict = {}
        if row["payload"]:
            try:
                payload = json.loads(row["payload"])
            except (json.JSONDecodeError, TypeError):
                payload = {}
        kind, subject, attribute = row["kind"], row["subject"], row["attribute"]
        value_text = row["new_value"]
        conn.execute("UPDATE intel_record SET stale = 1 WHERE id = ?",
                     (row["confirmed_record_id"],))
        existing = conn.execute(
            "SELECT id FROM intel_record WHERE campaign_id = ? AND kind = ? AND subject = ? "
            "AND attribute = ? AND value = ?",
            (row["campaign_id"], kind, subject, attribute, value_text)).fetchone()
        if existing:
            conn.execute(
                "UPDATE intel_record SET stale = 0, confirmed = 1, evidence_class = 'manual', "
                "status = 'confirmed', observed_at = ?, confidence = MAX(confidence, ?), "
                "source = COALESCE(?, source), method = 'manual conflict resolution' WHERE id = ?",
                (now, max(float(row["confidence"] or 0.8), 0.8), row["source"], existing["id"]))
        else:
            conn.execute(
                "INSERT INTO intel_record (campaign_id, session, category, kind, subject, "
                "attribute, value, numeric, confidence, evidence_class, confirmed, stale, "
                "observed_at, source, screen, notes, data, status, method, provenance) "
                "VALUES (?,?,?,?,?,?,?,?,?, 'manual', 1, 0, ?, ?, ?, ?, ?, 'confirmed', "
                "'manual conflict resolution', ?)",
                (row["campaign_id"], row["session"],
                 payload.get("category") or KIND_CATEGORY.get(kind, "historical"),
                 kind, subject, attribute, value_text, payload.get("numeric"),
                 max(float(row["confidence"] or 0.8), 0.8), now, row["source"],
                 payload.get("screen"), "accepted from conflict review",
                 json.dumps(payload.get("data"), ensure_ascii=False) if payload.get("data") else None,
                 json.dumps(payload.get("provenance"), ensure_ascii=False)
                 if payload.get("provenance") else None))
        conn.execute(
            "UPDATE intel_conflict SET status = 'resolved', resolution = 'accepted_new', "
            "resolved_value = ?, resolved_at = ? WHERE id = ?", (value_text, now, row["id"]))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, row["campaign_id"]))
        _records_changed(int(row["campaign_id"]), "conflict_resolved")
        return {"resolved": "accepted_new", "conflict_id": row["id"], "value": value_text}


def records(campaign_id: int, kind: str | None = None, category: str | None = None,
            include_stale: bool = True, limit: int = 500, path=None,
            since_id: int = 0) -> list[dict]:
    query = "SELECT * FROM intel_record WHERE campaign_id = ?"
    args: list = [campaign_id]
    if int(since_id or 0) > 0:
        query += " AND id > ?"
        args.append(int(since_id))
    if kind:
        query += " AND kind = ?"
        args.append(kind)
    if category:
        query += " AND category = ?"
        args.append(category)
    if not include_stale:
        query += " AND stale = 0"
    query += " ORDER BY observed_at DESC, id DESC LIMIT ?"
    args.append(limit)
    with db.connect(path) as conn:
        return [_row_to_dict(row) for row in conn.execute(query, args).fetchall()]


def province_roster(campaign_id: int, path=None) -> list[str]:
    """Known province names for one campaign, newest first, without duplicates."""
    names: list[str] = []
    seen: set[str] = set()
    for row in records(campaign_id, kind="province", include_stale=False, path=path):
        subject = (row.get("subject") or "").strip()
        key = subject.lower()
        if subject and key not in seen:
            seen.add(key)
            names.append(subject)
    return names


def latest(campaign_id: int, kind: str, path=None) -> dict[str, dict]:
    """Newest live record per subject for one kind."""
    out: dict[str, dict] = {}
    for item in records(campaign_id, kind=kind, include_stale=False, path=path):
        out.setdefault(item["subject"], item)
    return out


def history(campaign_id: int, subject: str, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM intel_record WHERE campaign_id = ? AND subject = ? "
            "ORDER BY observed_at DESC, id DESC", (campaign_id, subject)).fetchall()
        return [_row_to_dict(row) for row in rows]


def confirm(record_ids: list[int], confirmed: bool = True, path=None) -> int:
    if not record_ids:
        return 0
    marks = ",".join("?" for _ in record_ids)
    with db.connect(path) as conn:
        cur = conn.execute(
            f"UPDATE intel_record SET confirmed = ?, evidence_class = CASE WHEN ? THEN "
            f"'manual' ELSE evidence_class END, "
            f"status = CASE WHEN ? THEN 'confirmed' ELSE status END WHERE id IN ({marks})",
            [int(confirmed), int(confirmed), int(confirmed)] + list(record_ids))
        return cur.rowcount


def _append_note(existing: str | None, note: str) -> str:
    note = (note or "").strip()
    if not note:
        return existing or ""
    return f"{existing}\n{note}".strip() if existing else note


def manual_add(campaign_id: int, kind: str, subject: str, attribute: str = "",
               value: str = "", numeric: float | None = None, notes: str = "",
               path=None) -> int:
    """Add a player-confirmed intelligence correction. OCR cannot overwrite it later."""
    kind = (kind or "report").strip()[:40] or "report"
    subject = (subject or "").strip()[:120]
    if not subject:
        raise ValueError("A subject is required.")
    attribute = (attribute or "").strip()[:60]
    value_text = None if value is None or str(value).strip() == "" else str(value).strip()[:400]
    now = db.now_iso()
    category = KIND_CATEGORY.get(kind, "historical")
    with db.connect(path) as conn:
        same = conn.execute(
            "SELECT id FROM intel_record WHERE campaign_id = ? AND kind = ? AND subject = ? "
            "AND attribute = ? AND value IS ?",
            (campaign_id, kind, subject, attribute, value_text)).fetchone()
        if same:
            conn.execute(
                "UPDATE intel_record SET category = ?, numeric = COALESCE(?, numeric), "
                "confidence = 1.0, evidence_class = 'manual', confirmed = 1, stale = 0, "
                "observed_at = ?, notes = ?, status = 'confirmed', source = 'manual', "
                "method = 'manual entry', screen = COALESCE(screen, 'manual entry') WHERE id = ?",
                (category, numeric, now, notes or None, same["id"]))
            record_id = int(same["id"])
        else:
            # Keep the older readings for history but remove them from the active picture.
            conn.execute(
                "UPDATE intel_record SET stale = 1 WHERE campaign_id = ? AND kind = ? "
                "AND subject = ? AND attribute = ? AND stale = 0",
                (campaign_id, kind, subject, attribute))
            cur = conn.execute(
                "INSERT INTO intel_record (campaign_id, session, category, kind, subject, "
                "attribute, value, numeric, confidence, evidence_class, confirmed, stale, "
                "observed_at, source, screen, notes, status, method) "
                "VALUES (?, '', ?, ?, ?, ?, ?, ?, 1.0, 'manual', 1, 0, ?, 'manual', "
                "'manual entry', ?, 'confirmed', 'manual entry')",
                (campaign_id, category, kind, subject, attribute, value_text, numeric, now, notes or None))
            record_id = int(cur.lastrowid)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
    return record_id


def manual_edit(record_id: int, kind: str | None = None, subject: str | None = None,
                attribute: str | None = None, value: str | None = None,
                numeric: float | None = None, notes: str | None = None, path=None) -> dict:
    """Edit one intelligence record by hand and keep it player-confirmed."""
    now = db.now_iso()
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM intel_record WHERE id = ?", (int(record_id),)).fetchone()
        if row is None:
            raise ValueError("Intelligence record not found.")
        new_kind = (kind if kind is not None else row["kind"]).strip()[:40] or row["kind"]
        new_subject = (subject if subject is not None else row["subject"]).strip()[:120]
        if not new_subject:
            raise ValueError("A subject is required.")
        new_attribute = ((attribute if attribute is not None else row["attribute"]) or "").strip()[:60]
        raw_value = value if value is not None else row["value"]
        new_value = None if raw_value is None or str(raw_value).strip() == "" else str(raw_value).strip()[:400]
        new_notes = notes if notes is not None else row["notes"]
        new_numeric = numeric if numeric is not None else row["numeric"]
        category = KIND_CATEGORY.get(new_kind, row["category"] or "historical")
        duplicate = conn.execute(
            "SELECT id FROM intel_record WHERE campaign_id = ? AND kind = ? AND subject = ? "
            "AND attribute = ? AND value IS ? AND id != ?",
            (row["campaign_id"], new_kind, new_subject, new_attribute, new_value, row["id"])).fetchone()
        if duplicate:
            raise ValueError("Another record already has the same value.")
        conn.execute(
            "UPDATE intel_record SET category = ?, kind = ?, subject = ?, attribute = ?, "
            "value = ?, numeric = ?, notes = ?, confidence = 1.0, evidence_class = 'manual', "
            "confirmed = 1, stale = 0, observed_at = ?, status = 'confirmed', "
            "source = 'manual', method = 'manual edit', screen = COALESCE(screen, 'manual entry') "
            "WHERE id = ?",
            (category, new_kind, new_subject, new_attribute, new_value, new_numeric, new_notes,
             now, row["id"]))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, row["campaign_id"]))
        updated = conn.execute("SELECT * FROM intel_record WHERE id = ?", (row["id"],)).fetchone()
        return _row_to_dict(updated)


def dispute(record_id: int, note: str = "", path=None) -> dict:
    """Mark one record as disputed by the player. OCR cannot overwrite it."""
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM intel_record WHERE id = ?", (int(record_id),)).fetchone()
        if row is None:
            raise ValueError("Intelligence record not found.")
        conn.execute(
            "UPDATE intel_record SET confirmed = 0, evidence_class = 'manual', status = 'disputed', "
            "notes = ?, method = 'manual dispute' WHERE id = ?",
            (_append_note(row["notes"], note or "Disputed by the player."), row["id"]))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (db.now_iso(), row["campaign_id"]))
        updated = conn.execute("SELECT * FROM intel_record WHERE id = ?", (row["id"],)).fetchone()
        return _row_to_dict(updated)


def retire(record_id: int, reason: str = "", path=None) -> dict:
    """Retire one record from the active picture. History stays intact."""
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM intel_record WHERE id = ?", (int(record_id),)).fetchone()
        if row is None:
            raise ValueError("Intelligence record not found.")
        conn.execute(
            "UPDATE intel_record SET confirmed = 0, evidence_class = 'manual', stale = 1, "
            "status = 'retired', notes = ?, method = 'manual retirement' WHERE id = ?",
            (_append_note(row["notes"], reason or "Retired by the player."), row["id"]))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (db.now_iso(), row["campaign_id"]))
        updated = conn.execute("SELECT * FROM intel_record WHERE id = ?", (row["id"],)).fetchone()
        return _row_to_dict(updated)


def delete(record_ids: list[int], path=None) -> int:
    if not record_ids:
        return 0
    marks = ",".join("?" for _ in record_ids)
    with db.connect(path) as conn:
        cur = conn.execute(f"DELETE FROM intel_record WHERE id IN ({marks})", list(record_ids))
        return cur.rowcount


def mark_old_stale(campaign_id: int, older_than_days: float = 14, path=None) -> int:
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).replace(
        microsecond=0).isoformat()
    with db.connect(path) as conn:
        cur = conn.execute(
            "UPDATE intel_record SET stale = 1 WHERE campaign_id = ? AND stale = 0 "
            "AND observed_at < ?", (campaign_id, cutoff))
        return cur.rowcount


def sessions(campaign_id: int, path=None) -> list[dict]:
    """One row per collection session: frames, first and last time, record count."""
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT session, MIN(observed_at) AS started, MAX(observed_at) AS ended, "
            "COUNT(*) AS records, COUNT(DISTINCT source) AS screens FROM intel_record "
            "WHERE campaign_id = ? AND session != '' GROUP BY session "
            "ORDER BY started DESC LIMIT 50", (campaign_id,)).fetchall()
        return [dict(row) for row in rows]


def missing(campaign_id: int, path=None) -> list[dict]:
    """Guided collection: which information groups have no fresh record."""
    fresh = defaultdict(list)
    for item in records(campaign_id, include_stale=False, limit=4000, path=path):
        fresh[item["kind"]].append(item["observed_at"])
    out = []
    now = datetime.now(timezone.utc)
    for kind, label, action in NEEDS:
        stamps = fresh.get(kind, [])
        if not stamps:
            out.append({"kind": kind, "label": label, "action": action,
                        "last": None, "age_hours": None, "state": "missing"})
            continue
        newest = max(stamps)
        try:
            seen = datetime.fromisoformat(newest)
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            hours = (now - seen).total_seconds() / 3600
        except ValueError:
            hours = None
        state = "fresh" if hours is not None and hours < 24 else "outdated"
        out.append({"kind": kind, "label": label, "action": action, "last": newest,
                    "age_hours": hours, "state": state})
    return out


def completeness(campaign_id: int, path=None) -> dict:
    """How much of the NEEDS list is covered, with the basis shown to the user."""
    groups = missing(campaign_id, path=path)
    covered = [g for g in groups if g["state"] != "missing"]
    fresh = [g for g in groups if g["state"] == "fresh"]
    total = len(groups) or 1
    return {
        "groups": groups,
        "covered": len(covered),
        "fresh": len(fresh),
        "total": len(groups),
        "percent": round(100.0 * len(covered) / total),
        "basis": f"{len(covered)} of {len(groups)} information groups have at least one "
                 f"record; {len(fresh)} were updated in the last 24 hours.",
    }


def digest(campaign_id: int, path=None) -> str:
    """Short text used as context for the chat and the advisor."""
    lines: list[str] = []
    by_kind = defaultdict(list)
    for item in records(campaign_id, include_stale=False, limit=400, path=path):
        by_kind[item["kind"]].append(item)
    for kind, items in by_kind.items():
        lines.append(f"{kind.upper()} ({len(items)}):")
        for item in items[:12]:
            value = item["value"] or ""
            attribute = f" [{item['attribute']}]" if item["attribute"] else ""
            lines.append(f"  - {item['subject']}{attribute}: {value} "
                         f"({item['confidence']:.0%}, {item['observed_at'][:10]})")
    return "\n".join(lines) if lines else "No campaign intelligence has been collected yet."
