"""Persistent strategic map memory for one campaign.

This module stores only what was observed or manually confirmed:

* provinces, cities and landmarks with owner, coalition, side, victory points,
  resource production, infrastructure, fortifications and timestamps;
* relative map relationships learned when two province labels are visible in
  the same map view. Positions are normalised by label height, so camera pans
  and zoom changes do not create new world coordinates;
* map-counter sightings and ownership changes;
* coverage gaps and advisory strategic planning.

Raw screenshot coordinates are never treated as permanent world coordinates.
Unidentified armies are never merged only because their unit counts match.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import re
from datetime import datetime, timezone

from . import db

STALE_HOURS = 72.0
SIDES = ("friendly", "allied", "protected", "neutral", "hostile", "unknown")
TERRITORY_STATUSES = ("friendly", "protected", "neutral", "hostile", "unknown")
FIELD_NAMES = ("owner", "coalition", "side", "victory_points", "resource", "production",
               "infrastructure", "fortifications", "fortification_note", "city",
               "importance", "kind", "notes")
PROTECTED_FIELDS = ("owner", "coalition", "side", "victory_points", "resource",
                    "production", "infrastructure", "fortifications", "city",
                    "importance")


def _now() -> str:
    return db.now_iso()


def _norm(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def _key(name) -> str:
    return _norm(name).casefold()


def _geo_key(name) -> str:
    return f"province:{_key(name)}"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value, default):
    if value in (None, ""):
        return default
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _number(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _numbers(value) -> list[float]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            number = _number(item)
            if number is not None:
                out.append(number)
        return out
    return [number for number in (_number(part) for part in re.split(r"[,;/\s]+", str(value)))
            if number is not None]


def _names(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [_norm(item) for item in value if _norm(item)]
    return [_norm(part) for part in re.split(r"[,;]+", str(value)) if _norm(part)]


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


def _age_hours(value, now: datetime | None = None) -> float | None:
    stamp = _parse_time(value)
    if stamp is None:
        return None
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (moment - stamp).total_seconds() / 3600.0)


def _later(a: str | None, b: str | None) -> str:
    if not a:
        return b or ""
    if not b:
        return a
    return a if a >= b else b


def _row_dict(row) -> dict:
    item = dict(row)
    item["production"] = _loads(item.get("production"), [])
    item["infrastructure"] = _loads(item.get("infrastructure"), [])
    item["data"] = _loads(item.get("data"), {})
    item["confirmed"] = bool(item.get("confirmed"))
    return item


def _is_protected(campaign_id: int, name: str, owner: str = "", path=None) -> bool:
    try:
        from . import command
    except Exception:                         # noqa: BLE001
        return False
    for text in (name, owner):
        if not text:
            continue
        try:
            status = command.protection_status(campaign_id, text, path=path)
            if status.get("protected"):
                return True
        except Exception:                     # noqa: BLE001
            continue
    return False


def _decorate_province(item: dict, now: datetime | None, protected: bool = False) -> dict:
    age = _age_hours(item.get("last_observed_at"), now)
    outdated = age is not None and age > STALE_HOURS
    item["age_hours"] = round(age, 2) if age is not None else None
    item["freshness"] = "outdated" if outdated else "current"
    if outdated:
        status = "outdated"
    elif item.get("confirmed"):
        status = "confirmed"
    else:
        status = "provisional"
    item["status"] = status
    item["display_status"] = status
    item["protected"] = bool(protected)
    side = (item.get("side") or "unknown").lower()
    if protected or side == "protected":
        territory = "protected"
    elif side in ("friendly", "allied"):
        territory = "friendly"
    elif side == "hostile":
        territory = "hostile"
    elif side == "neutral":
        territory = "neutral"
    else:
        territory = "unknown"
    item["territory"] = territory
    item["has_owner"] = bool(item.get("owner"))
    item["has_victory_points"] = item.get("victory_points") is not None
    item["has_production"] = bool(item.get("production"))
    item["has_infrastructure"] = bool(item.get("infrastructure"))
    item["has_fortifications"] = item.get("fortifications") is not None
    return item


# --------------------------------------------------------------- name identity

def _resolve_name_conn(conn, campaign_id: int, name: str) -> tuple[str, str, bool]:
    """Return (canonical_name, geo_key, matched_existing)."""
    clean = _norm(name)
    if not clean:
        return "", "", False
    key = _geo_key(clean)
    row = conn.execute("SELECT name, geo_key FROM geo_province WHERE campaign_id = ? AND geo_key = ?",
                       (int(campaign_id), key)).fetchone()
    if row:
        return row["name"], row["geo_key"], True
    # Exact match against known intelligence province names.
    known = conn.execute(
        "SELECT DISTINCT subject FROM intel_record WHERE campaign_id = ? AND kind = 'province' "
        "AND stale = 0", (int(campaign_id),)).fetchall()
    candidates = [row["subject"] for row in known if _norm(row["subject"])]
    candidates += [row["name"] for row in conn.execute(
        "SELECT name FROM geo_province WHERE campaign_id = ?", (int(campaign_id),)).fetchall()]
    seen: set[str] = set()
    for candidate in candidates:
        low = _key(candidate)
        if low in seen:
            continue
        seen.add(low)
        if low == _key(clean):
            return candidate, _geo_key(candidate), True
    # Conservative fuzzy match for OCR variants. Only one clear best match is used.
    if len(clean) >= 4:
        scored = []
        for candidate in seen:
            if abs(len(candidate) - len(clean)) > 3:
                continue
            ratio = difflib.SequenceMatcher(None, _key(clean), candidate).ratio()
            if ratio >= 0.90:
                scored.append((ratio, candidate))
        scored.sort(reverse=True)
        if scored and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.04):
            canonical = next((c for c in candidates if _key(c) == scored[0][1]), scored[0][1])
            return canonical, _geo_key(canonical), True
    return clean, key, False


def resolve_name(campaign_id: int, name: str, path=None) -> dict:
    with db.connect(path) as conn:
        canonical, key, matched = _resolve_name_conn(conn, campaign_id, name)
    return {"name": canonical, "geo_key": key, "matched": matched}


def _ensure_province(conn, campaign_id: int, name: str, observed_at: str,
                     source: str = "", confidence: float = 0.5,
                     confirmed: bool = False, evidence_class: str | None = None,
                     kind: str = "province") -> tuple[dict, bool]:
    canonical, key, matched = _resolve_name_conn(conn, campaign_id, name)
    if not canonical:
        return {}, False
    now = _now()
    row = conn.execute("SELECT * FROM geo_province WHERE campaign_id = ? AND geo_key = ?",
                       (int(campaign_id), key)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO geo_province (campaign_id, geo_key, name, kind, confidence, "
            "evidence_class, confirmed, status, first_seen_at, last_observed_at, source, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(campaign_id), key, canonical, kind or "province",
             min(1.0, max(0.0, float(confidence or 0.5))),
             evidence_class or ("manual" if confirmed else "observed"),
             int(bool(confirmed)), "confirmed" if confirmed else "provisional",
             observed_at, observed_at, source, now, now))
        row = conn.execute("SELECT * FROM geo_province WHERE campaign_id = ? AND geo_key = ?",
                           (int(campaign_id), key)).fetchone()
        return _row_dict(row), True
    item = _row_dict(row)
    updates = {"last_observed_at": _later(item.get("last_observed_at"), observed_at),
               "confidence": max(float(item.get("confidence") or 0.5),
                                 min(1.0, max(0.0, float(confidence or 0.5))))}
    if confirmed and not item.get("confirmed"):
        updates.update({"confirmed": 1, "evidence_class": "manual", "status": "confirmed"})
    if source and not item.get("source"):
        updates["source"] = source
    if updates:
        sets = ", ".join(f"{key_name} = ?" for key_name in updates)
        conn.execute(f"UPDATE geo_province SET {sets}, updated_at = ? WHERE id = ?",
                     list(updates.values()) + [now, item["id"]])
    refreshed = conn.execute("SELECT * FROM geo_province WHERE id = ?", (item["id"],)).fetchone()
    return _row_dict(refreshed), False


# ------------------------------------------------------------- province memory

def record_province(campaign_id: int, name: str, fields: dict | None = None,
                    observed_at: str | None = None, source: str = "",
                    screen: str = "", confirmed: bool = False,
                    evidence_class: str | None = None, confidence: float | None = None,
                    path=None) -> dict:
    """Record one province observation. Only supplied fields are changed."""
    clean = _norm(name)
    if len(clean) < 2:
        return {"ok": False, "reason": "province name is empty", "province": None}
    fields = dict(fields or {})
    stamp = observed_at or _now()
    now = _now()
    conflicts: list[str] = []
    ownership_changed = False
    with db.connect(path) as conn:
        province, created = _ensure_province(
            conn, campaign_id, clean, stamp, source=source,
            confidence=confidence if confidence is not None else 0.6,
            confirmed=confirmed, evidence_class=evidence_class)
        if not province:
            return {"ok": False, "reason": "province name is empty", "province": None}
        old = dict(province)
        updates: dict = {}
        data = dict(old.get("data") or {})

        def provided(key_name: str) -> bool:
            if key_name not in fields:
                return False
            value = fields.get(key_name)
            if value is None:
                return False
            if isinstance(value, str) and not value.strip() and not confirmed:
                return False
            return True

        # Explicit owner / coalition / side.
        for key_name in ("owner", "coalition", "resource", "importance", "kind",
                         "fortification_note", "notes"):
            if provided(key_name):
                value = _norm(fields.get(key_name))
                if key_name == "kind" and value not in ("province", "city", "landmark"):
                    value = "province"
                updates[key_name] = value
        if provided("side"):
            side = _norm(fields.get("side")).lower()
            updates["side"] = side if side in SIDES else "unknown"
        elif provided("owner") and not old.get("confirmed"):
            owner = _norm(fields.get("owner"))
            if owner:
                try:
                    from . import military
                    side, _basis = military.classify_side(campaign_id, owner, path=path)
                except Exception:                 # noqa: BLE001
                    side = "unknown"
                updates["side"] = side if side in SIDES else "unknown"
        if provided("victory_points"):
            updates["victory_points"] = _number(fields.get("victory_points"))
        if provided("fortifications"):
            updates["fortifications"] = _number(fields.get("fortifications"))
        if provided("city"):
            value = fields.get("city")
            updates["city"] = int(bool(value)) if not isinstance(value, (int, float)) else int(value)
        if provided("production"):
            updates["production"] = _numbers(fields.get("production"))
        if provided("infrastructure"):
            updates["infrastructure"] = _names(fields.get("infrastructure"))
        for extra in ("morale", "level", "owner_source", "victory_point_note",
                      "fortification_note", "city_note", "terrain", "capital",
                      "is_capital"):
            if extra in fields and fields.get(extra) is not None:
                data[extra] = fields.get(extra)
        if provided("notes"):
            updates["notes"] = _norm(fields.get("notes"))
        if confidence is not None:
            updates["confidence"] = min(1.0, max(0.0, float(confidence)))
        if confirmed:
            updates.update({"confirmed": 1, "evidence_class": "manual", "status": "confirmed"})
        elif not old.get("confirmed"):
            updates.update({"evidence_class": evidence_class or "observed",
                            "status": "provisional"})
        updates["last_observed_at"] = _later(old.get("last_observed_at"), stamp)

        # Confirmed rows are protected from automatic overwrite.
        if old.get("confirmed") and not confirmed:
            for key_name in PROTECTED_FIELDS:
                if key_name in updates and updates[key_name] != old.get(key_name):
                    conflicts.append(key_name)
                    updates.pop(key_name, None)
            if "confidence" in updates:
                updates["confidence"] = old.get("confidence") or 0.5

        # Ownership / affiliation change history.
        old_owner = _norm(old.get("owner"))
        new_owner = _norm(updates.get("owner", old_owner))
        old_side = _norm(old.get("side")) or "unknown"
        new_side = _norm(updates.get("side", old_side)) or "unknown"
        old_coalition = _norm(old.get("coalition"))
        new_coalition = _norm(updates.get("coalition", old_coalition))
        if not created and (
                (old_owner and new_owner and _key(old_owner) != _key(new_owner))
                or (old_side != new_side and (old_owner or new_owner))
                or (old_coalition and new_coalition
                    and _key(old_coalition) != _key(new_coalition))):
            ownership_changed = True
            conn.execute(
                "INSERT INTO geo_ownership_history (campaign_id, geo_key, province_name, "
                "previous_owner, new_owner, previous_side, new_side, previous_coalition, "
                "new_coalition, observed_at, source, confidence, confirmed, note) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(campaign_id), old["geo_key"], old["name"], old_owner, new_owner,
                 old_side, new_side, old_coalition, new_coalition, stamp, source,
                 float(updates.get("confidence", old.get("confidence") or 0.5)),
                 int(bool(confirmed)),
                 "ownership/affiliation change observed" if not confirmed else "manual update"))

        for key_name in ("production", "infrastructure"):
            if key_name in updates and isinstance(updates[key_name], list):
                updates[key_name] = _json(updates[key_name])
        if updates:
            sets = ", ".join(f"{key_name} = ?" for key_name in updates)
            conn.execute(f"UPDATE geo_province SET {sets}, data = ?, updated_at = ? WHERE id = ?",
                         list(updates.values()) + [_json(data), now, old["id"]])
        elif data != (old.get("data") or {}):
            conn.execute("UPDATE geo_province SET data = ?, updated_at = ? WHERE id = ?",
                         (_json(data), now, old["id"]))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
        row = conn.execute("SELECT * FROM geo_province WHERE id = ?", (old["id"],)).fetchone()
        item = _row_dict(row)
    protected = _is_protected(campaign_id, item.get("name") or "", item.get("owner") or "",
                              path=path)
    item = _decorate_province(item, datetime.now(timezone.utc), protected=protected)
    return {"ok": True, "province": item, "created": created,
            "ownership_changed": ownership_changed, "conflicts": conflicts}


def update_province(campaign_id: int, geo_key_or_name: str, fields: dict,
                    confirmed: bool = True, source: str = "manual entry",
                    path=None) -> dict:
    with db.connect(path) as conn:
        row = conn.execute(
            "SELECT name FROM geo_province WHERE campaign_id = ? AND (geo_key = ? OR name = ?)",
            (int(campaign_id), geo_key_or_name, geo_key_or_name)).fetchone()
    name = row["name"] if row else geo_key_or_name
    return record_province(campaign_id, name, fields, source=source, screen="manual entry",
                           confirmed=confirmed, evidence_class="manual" if confirmed else None,
                           confidence=1.0 if confirmed else None, path=path)


def confirm_province(campaign_id: int, geo_key: str, path=None) -> dict | None:
    now = _now()
    with db.connect(path) as conn:
        row = conn.execute("SELECT * FROM geo_province WHERE campaign_id = ? AND geo_key = ?",
                           (int(campaign_id), geo_key)).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE geo_province SET confirmed = 1, evidence_class = 'manual', "
            "status = 'confirmed', confidence = 1.0, updated_at = ? WHERE id = ?",
            (now, row["id"]))
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now, campaign_id))
        updated = conn.execute("SELECT * FROM geo_province WHERE id = ?", (row["id"],)).fetchone()
    return _row_dict(updated)


# --------------------------------------------------------------- map ingestion

def _label_center(label: dict) -> tuple[float, float, float, float]:
    box = label.get("box") or [0, 0, 0, 0]
    if len(box) != 4:
        box = [0, 0, 0, 0]
    x, y, w, h = [float(v) for v in box]
    return x + w / 2.0, y + h / 2.0, max(1.0, h), max(1.0, w)


def _view_fingerprint(entries: list[dict], zoom_bucket: str) -> str:
    if not entries:
        return hashlib.sha1(f"empty:{zoom_bucket}".encode()).hexdigest()[:20]
    x0, y0 = entries[0]["cx"], entries[0]["cy"]
    h = entries[0]["height"]
    payload = [(entry["key"], round((entry["cx"] - x0) / h, 1),
                round((entry["cy"] - y0) / h, 1)) for entry in entries]
    payload.sort()
    text = f"{zoom_bucket}|" + json.dumps(payload, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


def observe_map(campaign_id: int, visual: dict, observed_at: str | None = None,
                source: str = "", screen: str = "strategic_map", path=None,
                provenance: dict | None = None) -> dict:
    """Store one map read: labels, relative layout and counter sightings."""
    visual = visual or {}
    labels = visual.get("labels") or []
    counters = visual.get("counters") or []
    if not labels and not counters:
        return {"labels": 0, "new_provinces": 0, "matched_provinces": 0,
                "relations_new": 0, "relations_updated": 0, "duplicate_view": False,
                "counters_new": 0, "counters_matched": 0}
    stamp = observed_at or _now()
    zoom = visual.get("zoom") or {}
    zoom_bucket = str(zoom.get("bucket") or "unknown")
    viewport = visual.get("viewport") or {}
    entries: list[dict] = []
    new_provinces = matched_provinces = 0
    with db.connect(path) as conn:
        for label in labels:
            name = _norm(label.get("name"))
            if len(name) < 2:
                continue
            canonical, key, matched = _resolve_name_conn(conn, campaign_id, name)
            province, created = _ensure_province(
                conn, campaign_id, canonical or name, stamp, source=source,
                confidence=float(label.get("confidence") or 0.5),
                evidence_class="observed")
            if created:
                new_provinces += 1
            else:
                matched_provinces += 1
            cx, cy, height, width = _label_center(label)
            entries.append({"key": key, "name": province.get("name") or canonical or name,
                            "cx": cx, "cy": cy, "height": height, "width": width,
                            "confidence": float(label.get("confidence") or 0.5),
                            "box": label.get("box")})
        heights = sorted(entry["height"] for entry in entries)
        median_h = float(zoom.get("median_label_height") or
                         (heights[len(heights) // 2] if heights else 14.0))
        median_h = max(1.0, median_h)
        fingerprint = _view_fingerprint(entries, zoom_bucket)
        existing = conn.execute(
            "SELECT id, repeat_count FROM geo_observation WHERE campaign_id = ? AND fingerprint = ?",
            (int(campaign_id), fingerprint)).fetchone()
        duplicate_view = existing is not None
        if existing is not None:
            conn.execute(
                "UPDATE geo_observation SET observed_at = ?, repeat_count = repeat_count + 1, "
                "source = COALESCE(?, source) WHERE id = ?",
                (stamp, source, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO geo_observation (campaign_id, observed_at, source, screen, "
                "zoom_bucket, viewport, label_count, counter_count, fingerprint, data) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (int(campaign_id), stamp, source, screen, zoom_bucket,
                 _json(viewport.get("box") if isinstance(viewport, dict) else viewport),
                 len(entries), len(counters), fingerprint,
                 _json({"labels": [{"name": e["name"], "key": e["key"], "box": e["box"],
                                    "confidence": e["confidence"]} for e in entries],
                        "zoom": zoom, "provenance": provenance or {}})))

        relations_new = relations_updated = 0
        if not duplicate_view and len(entries) >= 2:
            # Limit pair growth on very large views; keep the strongest labels.
            ordered = sorted(entries, key=lambda e: (-e["confidence"], e["key"]))[:40]
            for i in range(len(ordered)):
                for j in range(i + 1, len(ordered)):
                    a, b = ordered[i], ordered[j]
                    if a["key"] == b["key"]:
                        continue
                    dx = (b["cx"] - a["cx"]) / median_h
                    dy = (b["cy"] - a["cy"]) / median_h
                    if a["key"] > b["key"]:
                        a, b = b, a
                        dx, dy = -dx, -dy
                    distance = math.hypot(dx, dy)
                    bearing = math.degrees(math.atan2(dy, dx))
                    confidence = min(0.95, max(0.3, (a["confidence"] + b["confidence"]) / 2.0))
                    row = conn.execute(
                        "SELECT * FROM geo_relation WHERE campaign_id = ? AND from_key = ? "
                        "AND to_key = ?", (int(campaign_id), a["key"], b["key"])).fetchone()
                    if row is None:
                        conn.execute(
                            "INSERT INTO geo_relation (campaign_id, from_key, to_key, dx, dy, "
                            "distance, bearing, zoom_bucket, observations, confidence, "
                            "evidence_class, first_seen_at, last_observed_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (int(campaign_id), a["key"], b["key"], dx, dy, distance,
                             bearing, zoom_bucket, 1, confidence, "observed", stamp, stamp))
                        relations_new += 1
                    else:
                        obs = int(row["observations"] or 1)
                        new_obs = obs + 1
                        new_dx = (float(row["dx"]) * obs + dx) / new_obs
                        new_dy = (float(row["dy"]) * obs + dy) / new_obs
                        new_conf = min(0.97, max(float(row["confidence"] or 0.5), confidence)
                                       + 0.02 * min(new_obs, 5))
                        conn.execute(
                            "UPDATE geo_relation SET dx = ?, dy = ?, distance = ?, bearing = ?, "
                            "observations = ?, confidence = ?, zoom_bucket = ?, "
                            "last_observed_at = ? WHERE id = ?",
                            (new_dx, new_dy, math.hypot(new_dx, new_dy),
                             math.degrees(math.atan2(new_dy, new_dx)), new_obs,
                             new_conf, zoom_bucket, stamp, row["id"]))
                        relations_updated += 1
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now := _now(), campaign_id))
    counter_result = record_map_counters_geo(
        campaign_id, counters, labels=labels, observed_at=stamp, source=source,
        screen=screen, path=path, view_fingerprint=fingerprint)
    return {"labels": len(entries), "new_provinces": new_provinces,
            "matched_provinces": matched_provinces, "relations_new": relations_new,
            "relations_updated": relations_updated, "duplicate_view": duplicate_view,
            "counters_new": counter_result.get("new", 0),
            "counters_matched": counter_result.get("matched", 0),
            "fingerprint": fingerprint}


def record_map_counters_geo(campaign_id: int, counters: list[dict], labels: list[dict] | None = None,
                            observed_at: str | None = None, source: str = "",
                            screen: str = "strategic_map", path=None,
                            view_fingerprint: str = "") -> dict:
    """Store map-counter sightings without merging different counters by count."""
    stamp = observed_at or _now()
    labels = labels or []
    label_info: dict[str, dict] = {}
    heights: list[float] = []
    for label in labels:
        name = _norm(label.get("name"))
        if not name:
            continue
        cx, cy, height, _width = _label_center(label)
        label_info[_key(name)] = {"cx": cx, "cy": cy, "height": height, "name": name}
        heights.append(height)
    median_h = max(1.0, sorted(heights)[len(heights) // 2] if heights else 14.0)
    new = matched = 0
    used_keys: dict[str, int] = {}
    with db.connect(path) as conn:
        for index, counter in enumerate(counters or []):
            count = _number(counter.get("count"))
            if count is None:
                continue
            box = counter.get("box") or [0, 0, 0, 0]
            if len(box) != 4:
                box = [0, 0, 0, 0]
            x, y, w, h = [float(v) for v in box]
            cx, cy = x + w / 2.0, y + h / 2.0
            province = _norm(counter.get("province"))
            nearest = _norm(counter.get("nearest_label"))
            anchor_name = province or nearest
            anchor = label_info.get(_key(anchor_name)) if anchor_name else None
            if anchor is not None:
                ox = round(((cx - anchor["cx"]) / median_h) * 2.0) / 2.0
                oy = round(((cy - anchor["cy"]) / median_h) * 2.0) / 2.0
                canonical_anchor, anchor_key, _anchor_matched = _resolve_name_conn(
                    conn, campaign_id, anchor["name"])
                if not anchor_key:
                    anchor_key = _geo_key(canonical_anchor or anchor["name"])
                base_key = f"map:{anchor_key}:{ox:+.1f}:{oy:+.1f}"
                offset = {"dx_labels": ox, "dy_labels": oy}
            else:
                # No anchor: keep the sighting separate per view and position bucket.
                region_x = int(cx // 150)
                region_y = int(cy // 150)
                base_key = f"map:unlocated:{view_fingerprint or 'view'}:{region_x}:{region_y}"
                offset = {"region": [region_x, region_y]}
            ordinal = used_keys.get(base_key, 0) + 1
            used_keys[base_key] = ordinal
            sighting_key = base_key if ordinal == 1 else f"{base_key}#{ordinal}"
            province_key = ""
            province_name = ""
            if province:
                canonical, province_key, _matched = _resolve_name_conn(conn, campaign_id, province)
                province_name = canonical or province
            confidence = float(counter.get("confidence") or 0.5)
            notes = "visible map counter; owner, unit type and hostile intent are not shown"
            if province:
                notes += f"; associated province {province_name}"
            elif nearest:
                notes += f"; near label {nearest} but not associated"
            else:
                notes += "; no province label near it"
            row = conn.execute(
                "SELECT * FROM geo_sighting WHERE campaign_id = ? AND sighting_key = ?",
                (int(campaign_id), sighting_key)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO geo_sighting (campaign_id, sighting_key, province_key, "
                    "province_name, nearest_label, count, side, owner, source_kind, confidence, "
                    "observed_at, first_seen_at, last_seen_at, source, notes, data) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (int(campaign_id), sighting_key, province_key, province_name, nearest,
                     count, "unknown", "", "map_counter", confidence, stamp, stamp, stamp,
                     source, notes, _json({"box": box, "offset": offset,
                                           "association_confidence":
                                               counter.get("association_confidence", 0.0)})))
                new += 1
            else:
                conn.execute(
                    "UPDATE geo_sighting SET count = ?, confidence = MAX(confidence, ?), "
                    "last_seen_at = ?, source = COALESCE(?, source), notes = ?, "
                    "province_key = CASE WHEN ? != '' THEN ? ELSE province_key END, "
                    "province_name = CASE WHEN ? != '' THEN ? ELSE province_name END "
                    "WHERE id = ?",
                    (count, confidence, _later(row["last_seen_at"], stamp), source, notes,
                     province_key, province_key, province_name, province_name, row["id"]))
                matched += 1
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (_now(), campaign_id))
    return {"new": new, "matched": matched}


def record_province_panel(campaign_id: int, rows: list[dict], owner: str = "",
                          source: str = "", observed_at: str | None = None,
                          path=None) -> dict:
    """Store Province Administration rows in geographic memory."""
    stamp = observed_at or _now()
    added = updated = 0
    for row in rows or []:
        name = _norm(row.get("name"))
        if len(name) < 2:
            continue
        fields: dict = {}
        if row.get("production"):
            fields["production"] = row.get("production")
        if row.get("resource"):
            fields["resource"] = row.get("resource")
        if row.get("buildings"):
            fields["infrastructure"] = row.get("buildings")
        if owner:
            fields["owner"] = owner
        for key_name in ("victory_points", "fortifications", "city", "coalition", "side",
                         "importance"):
            if row.get(key_name) is not None:
                fields[key_name] = row.get(key_name)
        data_fields = {}
        if row.get("morale") is not None:
            data_fields["morale"] = row.get("morale")
        if row.get("level") is not None:
            data_fields["level"] = row.get("level")
        if row.get("raw"):
            data_fields["raw"] = row.get("raw")
        fields.update(data_fields)
        result = record_province(
            campaign_id, name, fields, observed_at=stamp, source=source,
            screen="province_admin", confirmed=False, evidence_class="observed",
            confidence=float(row.get("confidence") or 0.55), path=path)
        if result.get("created"):
            added += 1
        elif result.get("ok"):
            updated += 1
    return {"added": added, "updated": updated}


# --------------------------------------------------------------- intel bridge

def sync_from_intel(campaign_id: int, path=None) -> dict:
    """Bring new campaign intelligence rows into geographic memory.

    Only rows added since the previous sync are read. This keeps the hot snapshot
    and live-observation paths cheap even after thousands of observations.
    """
    meta_key = f"geo_synced_intel:{int(campaign_id)}"
    try:
        with db.connect(path) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (meta_key,)).fetchone()
            since_id = int(row["value"]) if row and str(row["value"]).isdigit() else 0
    except Exception:                         # noqa: BLE001
        since_id = 0
    try:
        from . import intel
        rows = intel.records(campaign_id, include_stale=False, limit=4000, path=path,
                             since_id=since_id)
    except Exception:                         # noqa: BLE001
        return {"synced": 0}
    synced = 0
    highest = since_id
    for row in rows:
        try:
            highest = max(highest, int(row.get("id") or 0))
        except (TypeError, ValueError):
            pass
        kind = row.get("kind")
        subject = _norm(row.get("subject"))
        if not subject:
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        observed = row.get("observed_at")
        source = row.get("source") or ""
        confidence = float(row.get("confidence") or 0.5)
        fields: dict = {}
        if kind == "province":
            attribute = (row.get("attribute") or "").lower()
            if attribute == "owner":
                fields["owner"] = row.get("value")
            elif attribute in ("victory_points", "victory points", "vp"):
                fields["victory_points"] = row.get("value")
            elif attribute in ("fortifications", "fortification"):
                fields["fortifications"] = row.get("value")
            elif attribute in ("city", "capital"):
                fields["city"] = row.get("value")
            elif attribute == "resource":
                fields["resource"] = row.get("value")
            elif attribute == "coalition":
                fields["coalition"] = row.get("value")
            elif attribute == "side":
                fields["side"] = row.get("value")
            elif attribute == "morale":
                fields["morale"] = row.get("numeric")
            if data.get("owner"):
                fields["owner"] = data.get("owner")
            if data.get("coalition"):
                fields["coalition"] = data.get("coalition")
            if data.get("victory_points") is not None:
                fields["victory_points"] = data.get("victory_points")
            if data.get("fortifications") is not None:
                fields["fortifications"] = data.get("fortifications")
            if data.get("city") is not None:
                fields["city"] = data.get("city")
            if data.get("resource"):
                fields["resource"] = data.get("resource")
            if data.get("side"):
                fields["side"] = data.get("side")
        elif kind == "production":
            fields["production"] = row.get("numeric") if row.get("numeric") is not None else row.get("value")
            if data.get("owner"):
                fields["owner"] = data.get("owner")
        elif kind == "building":
            fields["infrastructure"] = row.get("value")
            if data.get("fortifications") is not None:
                fields["fortifications"] = data.get("fortifications")
        elif kind == "territory":
            attribute = (row.get("attribute") or "").lower()
            if attribute in ("owner", "controller", "captured_by"):
                fields["owner"] = row.get("value")
            if data.get("owner"):
                fields["owner"] = data.get("owner")
        elif kind == "diplomacy":
            # A diplomacy row can classify provinces already owned by that nation.
            relation = row.get("value")
            if relation:
                try:
                    from . import military
                    side, _basis = military.classify_side(campaign_id, subject, relation=relation,
                                                          path=path)
                except Exception:             # noqa: BLE001
                    side = "unknown"
                with db.connect(path) as conn:
                    owned = conn.execute(
                        "SELECT name FROM geo_province WHERE campaign_id = ? AND "
                        "lower(owner) = ? AND confirmed = 0",
                        (int(campaign_id), _key(subject))).fetchall()
                for owned_row in owned:
                    record_province(campaign_id, owned_row["name"], {"side": side},
                                    observed_at=observed, source=source, confidence=confidence,
                                    path=path)
                    synced += 1
            continue
        else:
            continue
        if not fields and kind == "province":
            # A map label or province row with no extra fields still records the name.
            fields = {}
        result = record_province(
            campaign_id, subject, fields, observed_at=observed, source=source,
            screen=row.get("screen") or "", confirmed=False, evidence_class="observed",
            confidence=confidence, path=path)
        if result.get("ok"):
            synced += 1
    if highest > since_id:
        try:
            with db.connect(path) as conn:
                db._set_meta(conn, meta_key, str(highest))
        except Exception:                      # noqa: BLE001
            pass
    return {"synced": synced}


# ------------------------------------------------------------------- queries

def provinces(campaign_id: int, path=None, now: datetime | None = None,
              sync: bool = True) -> list[dict]:
    if sync:
        sync_from_intel(campaign_id, path=path)
    moment = now or datetime.now(timezone.utc)
    try:
        from . import command
    except Exception:                         # noqa: BLE001
        command = None
    with db.connect(path) as conn:
        rows = [_row_dict(row) for row in conn.execute(
            "SELECT * FROM geo_province WHERE campaign_id = ? ORDER BY name COLLATE NOCASE",
            (int(campaign_id),)).fetchall()]
    out = []
    for item in rows:
        protected = _is_protected(campaign_id, item["name"], item.get("owner") or "", path=path)
        out.append(_decorate_province(item, moment, protected=protected))
    return out


def relations(campaign_id: int, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT r.*, a.name AS from_name, b.name AS to_name FROM geo_relation r "
            "LEFT JOIN geo_province a ON a.campaign_id = r.campaign_id AND a.geo_key = r.from_key "
            "LEFT JOIN geo_province b ON b.campaign_id = r.campaign_id AND b.geo_key = r.to_key "
            "WHERE r.campaign_id = ? ORDER BY r.observations DESC, r.id",
            (int(campaign_id),)).fetchall()
    return [dict(row) for row in rows]


def layout(campaign_id: int, path=None) -> dict[str, dict]:
    """Relative layout from co-visible labels. Not world coordinates."""
    with db.connect(path) as conn:
        province_rows = conn.execute(
            "SELECT geo_key, name FROM geo_province WHERE campaign_id = ?",
            (int(campaign_id),)).fetchall()
        relation_rows = conn.execute(
            "SELECT * FROM geo_relation WHERE campaign_id = ?", (int(campaign_id),)).fetchall()
    nodes = {row["geo_key"]: row["name"] for row in province_rows}
    adjacency: dict[str, list[tuple[str, float, float, int, float]]] = {key: [] for key in nodes}
    edges: list[tuple[str, str, float, float, int, float]] = []
    for row in relation_rows:
        a, b = row["from_key"], row["to_key"]
        if a not in nodes or b not in nodes:
            continue
        dx, dy = float(row["dx"]), float(row["dy"])
        obs = int(row["observations"] or 1)
        conf = float(row["confidence"] or 0.5)
        adjacency[a].append((b, dx, dy, obs, conf))
        adjacency[b].append((a, -dx, -dy, obs, conf))
        edges.append((a, b, dx, dy, obs, conf))
    positions: dict[str, dict] = {}
    roots: dict[str, str] = {}
    component_index = 0
    for start in sorted(nodes):
        if start in positions:
            continue
        if not adjacency.get(start):
            positions[start] = {"x": 0.0, "y": 0.0, "placed": False, "confidence": 0.0,
                                "observations": 0, "component": None}
            continue
        root = start
        roots[root] = root
        positions[root] = {"x": component_index * 12.0, "y": 0.0, "placed": True,
                           "confidence": 1.0, "observations": 0, "component": component_index}
        queue = [root]
        while queue:
            current = queue.pop(0)
            for neighbor, dx, dy, obs, conf in adjacency.get(current, []):
                if neighbor in positions:
                    continue
                base = positions[current]
                positions[neighbor] = {
                    "x": base["x"] + dx, "y": base["y"] + dy, "placed": True,
                    "confidence": conf, "observations": obs, "component": component_index,
                }
                queue.append(neighbor)
        component_index += 1
    # Relax each component so repeated co-visibility averages out pan/zoom noise.
    for _ in range(30):
        for a, b, dx, dy, obs, conf in edges:
            if a not in positions or b not in positions:
                continue
            if not positions[a].get("placed") or not positions[b].get("placed"):
                continue
            if positions[a].get("component") != positions[b].get("component"):
                continue
            root_a = next((key for key, pos in positions.items()
                           if pos.get("component") == positions[a].get("component")
                           and pos.get("observations") == 0 and key in roots), None)
            weight = 0.12
            target_bx = positions[a]["x"] + dx
            target_by = positions[a]["y"] + dy
            target_ax = positions[b]["x"] - dx
            target_ay = positions[b]["y"] - dy
            if b != root_a:
                positions[b]["x"] += weight * (target_bx - positions[b]["x"])
                positions[b]["y"] += weight * (target_by - positions[b]["y"])
            if a != root_a:
                positions[a]["x"] += weight * (target_ax - positions[a]["x"])
                positions[a]["y"] += weight * (target_ay - positions[a]["y"])
    for key, pos in positions.items():
        pos["name"] = nodes.get(key, "")
        pos["position_source"] = "relative map co-visibility" if pos.get("placed") else "not established"
        pos["uncertainty"] = ("relative only; not world coordinates" if pos.get("placed")
                              else "not enough co-visible labels to place this province")
    return positions


def ownership_history(campaign_id: int, limit: int = 100, path=None) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM geo_ownership_history WHERE campaign_id = ? "
            "ORDER BY observed_at DESC, id DESC LIMIT ?",
            (int(campaign_id), int(limit))).fetchall()
    return [dict(row) for row in rows]


def _decorate_sighting(item: dict, now: datetime | None) -> dict:
    age = _age_hours(item.get("last_seen_at"), now)
    outdated = age is not None and age > STALE_HOURS
    item["age_hours"] = round(age, 2) if age is not None else None
    item["freshness"] = "outdated" if outdated else "current"
    if outdated:
        item["status"] = "outdated"
    elif item.get("confirmed"):
        item["status"] = "confirmed"
    else:
        item["status"] = "provisional"
    item["located"] = bool(item.get("province_name") or item.get("location"))
    return item


def sightings(campaign_id: int, path=None, now: datetime | None = None) -> list[dict]:
    moment = now or datetime.now(timezone.utc)
    with db.connect(path) as conn:
        geo_rows = [dict(row) for row in conn.execute(
            "SELECT * FROM geo_sighting WHERE campaign_id = ? ORDER BY last_seen_at DESC, id DESC",
            (int(campaign_id),)).fetchall()]
    out: list[dict] = []
    for row in geo_rows:
        row["data"] = _loads(row.get("data"), {})
        row["kind"] = "map_counter"
        row["name"] = (f"Map counter x{row['count']:g}" if row.get("count") is not None
                       else "Map counter")
        row["location"] = row.get("province_name") or ""
        row["uncertainty"] = ("associated province" if row.get("province_name")
                              else ("near label only; province not confirmed"
                                    if row.get("nearest_label") else "no province label near"))
        out.append(_decorate_sighting(row, moment))
    try:
        from . import military
        armies = military.armies(campaign_id, path=path)
    except Exception:                         # noqa: BLE001
        armies = []
    for army in armies:
        if army.get("source_kind") == "map_counter" and geo_rows:
            continue
        location = _norm(army.get("location") or army.get("last_known_location"))
        item = {
            "id": None, "army_record_id": army.get("id"), "army_id": army.get("army_id") or "",
            "name": army.get("display_name") or army.get("name") or "Unknown army",
            "kind": "map_counter" if army.get("source_kind") == "map_counter" else "army",
            "source_kind": army.get("source_kind") or "",
            "province_name": location, "location": location,
            "nearest_label": "", "count": army.get("counter_count"),
            "side": army.get("side") or "unknown", "owner": army.get("owner") or "",
            "coalition": army.get("coalition") or "",
            "confidence": army.get("confidence"), "last_seen_at": army.get("last_seen_at"),
            "first_seen_at": army.get("first_seen_at"), "source": army.get("source") or "",
            "confirmed": bool(army.get("confirmed")),
            "uncertainty": ("location observed" if location
                            else "no province location recorded; not merged by unit count"),
            "notes": army.get("notes") or "",
        }
        out.append(_decorate_sighting(item, moment))
    out.sort(key=lambda item: (
        0 if item.get("side") == "hostile" else 1 if item.get("side") == "unknown" else 2,
        0 if item.get("freshness") == "current" else 1,
        str(item.get("last_seen_at") or "")))
    return out


# ------------------------------------------------------------------ coverage

def coverage(campaign_id: int, path=None, now: datetime | None = None,
             province_rows: list[dict] | None = None,
             sighting_rows: list[dict] | None = None,
             relation_rows: list[dict] | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    if province_rows is None:
        province_rows = provinces(campaign_id, path=path, now=moment)
    if sighting_rows is None:
        sighting_rows = sightings(campaign_id, path=path, now=moment)
    if relation_rows is None:
        relation_rows = relations(campaign_id, path=path)
    with db.connect(path) as conn:
        observation_count = int(conn.execute(
            "SELECT COUNT(*) FROM geo_observation WHERE campaign_id = ?",
            (int(campaign_id),)).fetchone()[0])
        repeat_count = int(conn.execute(
            "SELECT COALESCE(SUM(repeat_count - 1), 0) FROM geo_observation WHERE campaign_id = ?",
            (int(campaign_id),)).fetchone()[0])
    sighting_by_province: dict[str, int] = {}
    for sighting in sighting_rows:
        key = _key(sighting.get("province_name"))
        if key:
            sighting_by_province[key] = sighting_by_province.get(key, 0) + 1
    areas = []
    gaps = []
    field_total = field_known = 0
    for province in province_rows:
        missing = []
        if not province.get("owner"):
            missing.append("owner")
        if province.get("victory_points") is None:
            missing.append("victory points")
        if not province.get("production"):
            missing.append("resource production")
        if not province.get("infrastructure") and province.get("fortifications") is None:
            missing.append("infrastructure / fortifications")
        if province.get("fortifications") is None:
            missing.append("fortifications")
        count = sighting_by_province.get(_key(province["name"]), 0)
        if not count:
            missing.append("military sightings")
        fields = ("owner", "victory_points", "production", "infrastructure/fortifications",
                  "sightings")
        known = sum(1 for field in fields if field not in missing)
        field_total += len(fields)
        field_known += known
        if missing:
            if "owner" in missing:
                recommendation = (f"Open the province panel or diplomacy for {province['name']} "
                                  "to confirm ownership.")
            elif "victory points" in missing:
                recommendation = (f"Open the province panel for {province['name']} to check "
                                  "victory points.")
            elif "resource production" in missing or "infrastructure / fortifications" in missing:
                recommendation = (f"Open Province Administration or the province panel for "
                                  f"{province['name']} to read production and infrastructure.")
            elif "fortifications" in missing:
                recommendation = (f"Open the province panel for {province['name']} to check "
                                  "fortifications.")
            else:
                recommendation = (f"Inspect armies near {province['name']} or open an Army "
                                  "Information panel for map counters.")
        else:
            recommendation = f"No geographic gap recorded for {province['name']}."
        area = {
            "geo_key": province["geo_key"], "name": province["name"],
            "observed": True, "last_observed_at": province.get("last_observed_at"),
            "freshness": province.get("freshness"), "status": province.get("status"),
            "territory": province.get("territory"), "missing": missing,
            "fields_known": known, "fields_total": len(fields),
            "sightings": count, "recommendation": recommendation,
        }
        areas.append(area)
        if missing:
            gaps.append(area)
    recommendations: list[dict] = []
    if not province_rows:
        recommendations.append({
            "area": "Strategic map", "priority": "High",
            "action": "Open the strategic map and pan across visible regions, or open Province Administration.",
            "reason": "No province names have been observed yet.",
        })
    elif not relation_rows:
        recommendations.append({
            "area": "Relative map positions", "priority": "Medium",
            "action": "Observe a map view with at least two province labels visible together.",
            "reason": "Relative positions need co-visible province labels; raw screenshot coordinates are not used.",
        })
    if not any(p.get("victory_points") is not None for p in province_rows):
        recommendations.append({
            "area": "Victory points", "priority": "Medium",
            "action": "Open a province panel or the victory-point screen and confirm victory-point locations manually.",
            "reason": "No victory-point values are recorded yet.",
        })
    if not any(p.get("production") for p in province_rows):
        recommendations.append({
            "area": "Resource provinces", "priority": "Medium",
            "action": "Open Province Administration to read production per province.",
            "reason": "No resource-producing provinces are recorded yet.",
        })
    if not any(p.get("fortifications") is not None for p in province_rows):
        recommendations.append({
            "area": "Fortifications", "priority": "Low",
            "action": "Open a province panel and confirm fortification levels manually.",
            "reason": "No fortification values are recorded yet.",
        })
    if not sighting_rows:
        recommendations.append({
            "area": "Military sightings", "priority": "Medium",
            "action": "Open the strategic map or an Army Information panel to record military positions.",
            "reason": "No military sightings are recorded yet.",
        })
    if not any(p.get("owner") for p in province_rows) and province_rows:
        recommendations.append({
            "area": "Ownership and coalition", "priority": "High",
            "action": "Open the province panel or diplomacy screen and confirm owners and coalitions.",
            "reason": "Province names are known, but ownership is not recorded yet.",
        })
    for area in gaps[:12]:
        recommendations.append({
            "area": area["name"], "priority": "Medium" if "owner" in area["missing"] else "Low",
            "action": area["recommendation"],
            "reason": "Missing: " + ", ".join(area["missing"]) + ".",
        })
    percent = round(100.0 * field_known / field_total) if field_total else 0
    return {
        "areas": areas, "gaps": gaps, "recommendations": recommendations,
        "percent": percent, "basis": "geographic fields recorded for known provinces",
        "total_provinces": len(province_rows),
        "observed_provinces": len(province_rows),
        "fresh_provinces": sum(1 for p in province_rows if p.get("freshness") == "current"),
        "outdated_provinces": sum(1 for p in province_rows if p.get("freshness") == "outdated"),
        "confirmed_provinces": sum(1 for p in province_rows if p.get("confirmed")),
        "provisional_provinces": sum(1 for p in province_rows
                                     if p.get("status") == "provisional"),
        "relation_count": len(relation_rows),
        "observation_count": observation_count,
        "duplicate_views": repeat_count,
        "sighting_count": len(sighting_rows),
    }


def coverage_text(campaign_id: int, path=None, data: dict | None = None) -> str:
    data = data or coverage(campaign_id, path=path)
    lines = ["STRATEGIC MAP COVERAGE",
             f"Known provinces: {data['total_provinces']}  |  Geographic fields covered: "
             f"{data['percent']}% ({data['basis']})",
             f"Confirmed: {data['confirmed_provinces']}  |  Provisional: "
             f"{data['provisional_provinces']}  |  Outdated: {data['outdated_provinces']}  |  "
             f"Relative relations: {data['relation_count']}  |  Map views: "
             f"{data['observation_count']} ({data['duplicate_views']} repeat view(s) deduplicated)",
             f"Military sightings: {data['sighting_count']}", ""]
    lines.append("RECOMMENDED MANUAL CHECKS")
    if data["recommendations"]:
        for rec in data["recommendations"][:20]:
            lines.append(f"  [{rec['priority']}] {rec['area']}: {rec['action']} ({rec['reason']})")
    else:
        lines.append("  No geographic gaps recorded. Refresh after the game state changes.")
    lines.append("")
    lines.append("PROVINCE COVERAGE")
    if not data["areas"]:
        lines.append("  No provinces observed yet. Nothing is invented.")
    for area in data["areas"]:
        missing = ", ".join(area["missing"]) if area["missing"] else "none"
        lines.append(f"  {area['name']} [{area['status']}, {area['territory']}] "
                     f"last seen {str(area['last_observed_at'] or '')[:16].replace('T', ' ')}  |  "
                     f"missing: {missing}")
    return "\n".join(lines)


# ------------------------------------------------------------------ planning

def _neighbors(relation_rows: list[dict]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for row in relation_rows:
        a, b = row.get("from_key"), row.get("to_key")
        if a and b:
            out.setdefault(a, set()).add(b)
            out.setdefault(b, set()).add(a)
    return out


def planning(campaign_id: int, state: dict | None = None, path=None,
             now: datetime | None = None,
             province_rows: list[dict] | None = None,
             sighting_rows: list[dict] | None = None,
             relation_rows: list[dict] | None = None,
             coverage_data: dict | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    if province_rows is None:
        province_rows = provinces(campaign_id, path=path, now=moment)
    by_key = {p["geo_key"]: p for p in province_rows}
    if relation_rows is None:
        relation_rows = relations(campaign_id, path=path)
    neighbors = _neighbors(relation_rows)
    if sighting_rows is None:
        sighting_rows = sightings(campaign_id, path=path, now=moment)
    if coverage_data is None:
        coverage_data = coverage(campaign_id, path=path, now=moment,
                                 province_rows=province_rows, sighting_rows=sighting_rows,
                                 relation_rows=relation_rows)
    try:
        from . import command, military
        profile = command.get_profile(campaign_id, path=path)
        agreements_list = command.agreements(campaign_id, path=path)
        armies = military.armies(campaign_id, path=path)
    except Exception:                         # noqa: BLE001
        command = None
        profile = {}
        agreements_list = []
        armies = []
    active_agreements = [item for item in agreements_list if item.get("status") == "active"]
    sighting_by_province: dict[str, list[dict]] = {}
    for sighting in sighting_rows:
        key = _geo_key(sighting.get("province_name")) if sighting.get("province_name") else ""
        if key:
            sighting_by_province.setdefault(key, []).append(sighting)
    friendly_armies = [a for a in armies if a.get("side") in ("friendly", "allied")
                       and a.get("freshness") == "current"]
    friendly_at: dict[str, list[dict]] = {}
    for army in friendly_armies:
        location = _norm(army.get("location") or army.get("last_known_location"))
        if location:
            friendly_at.setdefault(_geo_key(location), []).append(army)
    observed_threats = []
    for sighting in sighting_rows:
        if sighting.get("side") == "hostile" and sighting.get("freshness") == "current":
            observed_threats.append({
                "province": sighting.get("province_name") or "",
                "name": sighting.get("name") or "Hostile army",
                "count": sighting.get("count"), "army_record_id": sighting.get("army_record_id"),
                "last_seen_at": sighting.get("last_seen_at"),
                "basis": "observed",
                "note": "Hostile side comes from a confirmed identity or diplomacy record.",
            })
    hostile_provinces = {key for key, p in by_key.items() if p.get("territory") == "hostile"}
    friendly_provinces = {key for key, p in by_key.items()
                          if p.get("territory") in ("friendly", "protected")}

    vulnerable_borders = []
    defensive_gaps = []
    for key in sorted(friendly_provinces):
        province = by_key[key]
        hostile_neighbors = sorted(neighbors.get(key, set()) & hostile_provinces)
        hostile_sightings = [s for s in sighting_by_province.get(key, [])
                             if s.get("side") == "hostile" and s.get("freshness") == "current"]
        unknown_neighbors = sorted(n for n in neighbors.get(key, set())
                                   if by_key.get(n, {}).get("territory") == "unknown")
        if hostile_neighbors or hostile_sightings:
            reasons = []
            if hostile_neighbors:
                reasons.append("hostile neighbour(s): " + ", ".join(
                    by_key[n]["name"] for n in hostile_neighbors))
            if hostile_sightings:
                reasons.append(f"{len(hostile_sightings)} hostile sighting(s) at this province")
            vulnerable_borders.append({
                "geo_key": key, "province": province["name"],
                "territory": province["territory"], "reasons": reasons,
                "hostile_neighbors": [by_key[n]["name"] for n in hostile_neighbors],
                "hostile_sightings": len(hostile_sightings),
                "basis": "observed", "confidence": province.get("confidence"),
                "status": province.get("status"),
            })
        garrison = friendly_at.get(key, [])
        if not garrison and (hostile_neighbors or hostile_sightings or unknown_neighbors):
            observed = bool(hostile_neighbors or hostile_sightings)
            reasons = []
            if not garrison:
                reasons.append("no friendly army sighting recorded at this province")
            if hostile_neighbors:
                reasons.append("hostile neighbour(s) observed")
            elif hostile_sightings:
                reasons.append("hostile sighting observed at this province")
            elif unknown_neighbors:
                reasons.append("neighbouring territory is not identified")
            defensive_gaps.append({
                "geo_key": key, "province": province["name"],
                "territory": province["territory"], "reasons": reasons,
                "basis": "observed" if observed else "hypothetical",
                "confidence": province.get("confidence"),
                "status": province.get("status"),
                "note": ("Observed hostile presence or hostile neighbour." if observed
                         else "Hypothetical: no hostile presence observed, but the border is unidentified."),
            })

    potential_reinforcements = []
    vulnerable_keys = {item["geo_key"] for item in vulnerable_borders}
    for army in friendly_armies:
        location = _norm(army.get("location") or army.get("last_known_location"))
        if not location:
            continue
        location_key = _geo_key(location)
        for target_key in sorted(vulnerable_keys):
            if target_key == location_key:
                continue
            potential_reinforcements.append({
                "army": army.get("display_name") or army.get("name") or "Friendly army",
                "army_record_id": army.get("id"), "from": location,
                "to": by_key[target_key]["name"], "basis": "hypothetical",
                "note": "Potential only: movement, path and arrival are not observed.",
            })
    potential_reinforcements = potential_reinforcements[:20]

    strategic_infrastructure = []
    victory_point_locations = []
    for province in province_rows:
        if (province.get("infrastructure") or province.get("fortifications") is not None
                or province.get("production") or province.get("victory_points") is not None):
            strategic_infrastructure.append({
                "geo_key": province["geo_key"], "province": province["name"],
                "territory": province["territory"], "status": province["status"],
                "infrastructure": province.get("infrastructure") or [],
                "fortifications": province.get("fortifications"),
                "production": province.get("production") or [],
                "resource": province.get("resource") or "",
                "victory_points": province.get("victory_points"),
                "basis": "observed",
            })
        if province.get("victory_points") is not None:
            victory_point_locations.append({
                "geo_key": province["geo_key"], "province": province["name"],
                "territory": province["territory"], "victory_points": province["victory_points"],
                "status": province["status"], "basis": "observed",
            })

    objective_text = " ".join(str(profile.get(field) or "") for field in (
        "desired_finish", "victory_conditions", "short_term_objectives",
        "long_term_objectives", "territorial_ambitions", "defensive_priorities",
        "military_priorities"))
    objective_low = objective_text.casefold()
    territorial_priorities = []
    for province in province_rows:
        mentioned = province["name"].casefold() in objective_low
        strategic = (province.get("victory_points") is not None
                     or bool(province.get("production")) or mentioned
                     or province.get("protected"))
        if not strategic:
            continue
        if province.get("protected"):
            action = ("Respect the active agreement or instruction; keep only defensive plans "
                      "on this province while it is protected.")
            basis = "observed"
        elif province.get("territory") == "hostile":
            action = ("Advisory priority only: compare with the desired finishing position and "
                      "confirm enemy forces before any offensive plan.")
            basis = "hypothetical"
        elif province.get("territory") == "neutral":
            action = "Diplomatic options first; no attack while an agreement protects this side."
            basis = "hypothetical"
        else:
            action = "Hold and secure; confirm ownership and garrison before relying on it."
            basis = "observed"
        territorial_priorities.append({
            "geo_key": province["geo_key"], "province": province["name"],
            "territory": province["territory"], "protected": province.get("protected"),
            "victory_points": province.get("victory_points"),
            "production": province.get("production") or [],
            "mentioned_in_objectives": mentioned, "action": action, "basis": basis,
        })

    risks_to_finish = []
    desired_finish = _norm(profile.get("desired_finish"))
    if not desired_finish:
        risks_to_finish.append({
            "risk": "Desired finishing position is not set in the Campaign Command Center.",
            "basis": "information gap",
        })
    else:
        for province in province_rows:
            if province["name"].casefold() in desired_finish.casefold():
                if province.get("protected"):
                    risks_to_finish.append({
                        "risk": f"Desired finish mentions {province['name']}, which is protected by an active agreement or instruction.",
                        "basis": "observed",
                    })
                elif province.get("territory") == "hostile":
                    risks_to_finish.append({
                        "risk": f"Desired finish mentions {province['name']}, which is observed as hostile territory.",
                        "basis": "observed",
                    })
    for border in vulnerable_borders:
        risks_to_finish.append({
            "risk": f"Vulnerable border at {border['province']}: " + "; ".join(border["reasons"]),
            "basis": "observed",
        })
    for gap in defensive_gaps:
        if gap["basis"] == "observed":
            risks_to_finish.append({
                "risk": f"Defensive gap at {gap['province']}: " + "; ".join(gap["reasons"]),
                "basis": "observed",
            })
    if not victory_point_locations:
        risks_to_finish.append({
            "risk": "No victory-point locations are recorded; progress against the desired finish cannot be measured geographically.",
            "basis": "information gap",
        })

    hypothetical_scenarios = []
    for gap in defensive_gaps:
        if gap["basis"] == "hypothetical":
            hypothetical_scenarios.append({
                "scenario": f"Unidentified border near {gap['province']} could hide a threat.",
                "basis": "hypothetical",
                "note": "No hostile presence is observed; this is a planning scenario only.",
            })
    for reinforcement in potential_reinforcements:
        hypothetical_scenarios.append({
            "scenario": f"{reinforcement['army']} could potentially reinforce {reinforcement['to']} from {reinforcement['from']}.",
            "basis": "hypothetical",
            "note": reinforcement["note"],
        })
    for priority in territorial_priorities:
        if priority["basis"] == "hypothetical":
            hypothetical_scenarios.append({
                "scenario": f"Territorial option at {priority['province']} ({priority['territory']}).",
                "basis": "hypothetical",
                "note": "Advisory scenario only; not an observed threat or a confirmed plan.",
            })

    recommendations: list[dict] = []
    for border in vulnerable_borders:
        recommendations.append({
            "priority": "High" if border["hostile_sightings"] else "Medium",
            "category": "Defense",
            "title": f"Check vulnerable border at {border['province']}",
            "evidence": "; ".join(border["reasons"]) + f" (status: {border['status']}).",
            "action": (f"Review the garrison and fortifications at {border['province']}; "
                       "confirm enemy composition with an Army Information panel before moving units."),
            "benefit": "Reduces the risk of an observed hostile neighbour or sighting breaking through.",
            "risk": "Acting on stale or incomplete information can weaken another border.",
            "confidence": "High" if border["status"] == "confirmed" else "Moderate",
            "stats": {"geo_key": border["geo_key"], "basis": "observed"},
        })
    for gap in defensive_gaps:
        recommendations.append({
            "priority": "High" if gap["basis"] == "observed" else "Low",
            "category": "Defense",
            "title": f"Defensive gap: {gap['province']}",
            "evidence": "; ".join(gap["reasons"]) + f" ({gap['basis']}).",
            "action": (f"Consider moving a friendly army to {gap['province']} or confirm that a "
                       "garrison is present."),
            "benefit": "Closes a border gap before an observed or possible threat arrives.",
            "risk": "Moving a garrison can expose the province it leaves.",
            "confidence": "Moderate" if gap["basis"] == "observed" else "Low",
            "stats": {"geo_key": gap["geo_key"], "basis": gap["basis"]},
        })
    for reinforcement in potential_reinforcements[:8]:
        recommendations.append({
            "priority": "Medium", "category": "Defense",
            "title": f"Potential reinforcement for {reinforcement['to']}",
            "evidence": f"{reinforcement['army']} was last seen at {reinforcement['from']}. "
                        "Movement is not observed.",
            "action": f"Check whether {reinforcement['army']} can reach {reinforcement['to']} in time.",
            "benefit": "A nearby friendly army may cover a vulnerable border.",
            "risk": "Travel time, path and enemy interference are not confirmed.",
            "confidence": "Low",
            "stats": {"basis": "hypothetical", "army_record_id": reinforcement.get("army_record_id")},
        })
    for item in strategic_infrastructure[:12]:
        recommendations.append({
            "priority": "Medium" if item["territory"] in ("friendly", "protected") else "Low",
            "category": "Infrastructure",
            "title": f"Strategic infrastructure: {item['province']}",
            "evidence": (f"Infrastructure: {', '.join(item['infrastructure']) or 'none recorded'}; "
                         f"fortifications: {item['fortifications'] if item['fortifications'] is not None else 'not recorded'}; "
                         f"production: {', '.join(f'{v:g}' for v in item['production']) or 'not recorded'}."),
            "action": f"Confirm defenses and value of {item['province']} before relying on it.",
            "benefit": "Protects production, fortifications or victory-point value.",
            "risk": "Infrastructure values can be outdated.",
            "confidence": "Moderate" if item["status"] == "confirmed" else "Low",
            "stats": {"geo_key": item["geo_key"], "basis": "observed"},
        })
    for vp in victory_point_locations[:12]:
        recommendations.append({
            "priority": "High" if vp["territory"] in ("friendly", "protected") else "Medium",
            "category": "Objectives",
            "title": f"Victory-point location: {vp['province']}",
            "evidence": f"{vp['victory_points']:g} victory point(s) recorded; territory: {vp['territory']}.",
            "action": (f"Confirm the victory-point value and current owner of {vp['province']} "
                       "before making it a priority."),
            "benefit": "Focuses planning on recorded victory-point locations.",
            "risk": "Victory-point values may change or be outdated.",
            "confidence": "Moderate" if vp["status"] == "confirmed" else "Low",
            "stats": {"geo_key": vp["geo_key"], "basis": "observed"},
        })
    for rec in coverage_data["recommendations"][:8]:
        recommendations.append({
            "priority": rec["priority"], "category": "Information",
            "title": f"Collect geographic intelligence: {rec['area']}",
            "evidence": rec["reason"], "action": rec["action"],
            "benefit": "Improves geographic coverage and reduces uncertainty.",
            "risk": "Acting without this information can mislead planning.",
            "confidence": "High", "stats": {"basis": "information gap"},
        })
    guarded_conflicts = []
    if command is not None and recommendations:
        try:
            recommendations, guarded_conflicts = command.guard_recommendations(
                campaign_id, recommendations, state=state, path=path, return_conflicts=True)
        except Exception:                     # noqa: BLE001
            guarded_conflicts = []
    summary = (f"Provinces: {len(province_rows)}  |  Vulnerable borders: {len(vulnerable_borders)}  |  "
               f"Defensive gaps: {len(defensive_gaps)}  |  Observed threats: {len(observed_threats)}  |  "
               f"Hypothetical scenarios: {len(hypothetical_scenarios)}  |  "
               f"Active agreements: {len(active_agreements)}  |  Coverage: {coverage_data['percent']}%")
    return {
        "provinces": province_rows, "vulnerable_borders": vulnerable_borders,
        "defensive_gaps": defensive_gaps, "potential_reinforcements": potential_reinforcements,
        "strategic_infrastructure": strategic_infrastructure,
        "territorial_priorities": territorial_priorities,
        "victory_point_locations": victory_point_locations,
        "risks_to_finish": risks_to_finish, "observed_threats": observed_threats,
        "hypothetical_scenarios": hypothetical_scenarios,
        "recommendations": recommendations, "guarded_conflicts": guarded_conflicts,
        "active_agreements": active_agreements, "coverage": coverage_data,
        "summary": summary,
        "basis_note": ("Observed items come from recorded map labels, province rows, army records "
                       "or player confirmations. Hypothetical items are planning scenarios only. "
                       "All advice is advisory; nothing is sent to the game."),
    }


def planning_text(campaign_id: int, state: dict | None = None, path=None,
                  data: dict | None = None) -> str:
    data = data or planning(campaign_id, state=state, path=path)
    lines = ["STRATEGIC PLANNING FROM GEOGRAPHIC INTELLIGENCE", data["summary"], "",
             "VULNERABLE BORDERS (observed)"]
    if data["vulnerable_borders"]:
        for item in data["vulnerable_borders"]:
            lines.append(f"  {item['province']} [{item['status']}]: " + "; ".join(item["reasons"]))
    else:
        lines.append("  None recorded. This does not prove the borders are safe; it means no hostile neighbour or sighting is recorded.")
    lines.append("")
    lines.append("DEFENSIVE GAPS")
    if data["defensive_gaps"]:
        for item in data["defensive_gaps"]:
            lines.append(f"  {item['province']} [{item['basis']}]: " + "; ".join(item["reasons"]))
    else:
        lines.append("  None recorded from current observations.")
    lines.append("")
    lines.append("POTENTIAL REINFORCEMENTS (hypothetical)")
    if data["potential_reinforcements"]:
        for item in data["potential_reinforcements"][:12]:
            lines.append(f"  {item['army']}: {item['from']} -> {item['to']} (movement not observed)")
    else:
        lines.append("  None identified from current friendly army locations.")
    lines.append("")
    lines.append("STRATEGIC INFRASTRUCTURE (observed)")
    if data["strategic_infrastructure"]:
        for item in data["strategic_infrastructure"][:15]:
            parts = []
            if item["victory_points"] is not None:
                parts.append(f"VP {item['victory_points']:g}")
            if item["production"]:
                parts.append("production " + ", ".join(f"{v:g}" for v in item["production"]))
            if item["infrastructure"]:
                parts.append("infrastructure " + ", ".join(item["infrastructure"]))
            if item["fortifications"] is not None:
                parts.append(f"fortifications {item['fortifications']:g}")
            lines.append(f"  {item['province']} [{item['territory']}, {item['status']}]: "
                         + "; ".join(parts))
    else:
        lines.append("  None recorded yet.")
    lines.append("")
    lines.append("TERRITORIAL PRIORITIES")
    if data["territorial_priorities"]:
        for item in data["territorial_priorities"][:15]:
            protected = " [PROTECTED]" if item["protected"] else ""
            lines.append(f"  {item['province']} [{item['territory']}{protected}, {item['basis']}]: {item['action']}")
    else:
        lines.append("  No victory-point, production or objective-linked provinces recorded yet.")
    lines.append("")
    lines.append("VICTORY-POINT LOCATIONS")
    if data["victory_point_locations"]:
        for item in data["victory_point_locations"]:
            lines.append(f"  {item['province']}: {item['victory_points']:g} VP [{item['territory']}, {item['status']}]")
    else:
        lines.append("  No victory-point locations recorded. Confirm them manually in the province panel.")
    lines.append("")
    lines.append("RISKS TO DESIRED FINISH")
    if data["risks_to_finish"]:
        for item in data["risks_to_finish"]:
            lines.append(f"  [{item['basis']}] {item['risk']}")
    else:
        lines.append("  No geographic risk recorded against the current desired finish.")
    lines.append("")
    lines.append("OBSERVED THREATS")
    if data["observed_threats"]:
        for item in data["observed_threats"]:
            lines.append(f"  {item['name']} at {item['province'] or 'unknown location'} "
                         f"(last seen {str(item['last_seen_at'] or '')[:16].replace('T', ' ')})")
    else:
        lines.append("  No current hostile army or hostile sighting recorded.")
    lines.append("")
    lines.append("HYPOTHETICAL SCENARIOS (not observed threats)")
    if data["hypothetical_scenarios"]:
        for item in data["hypothetical_scenarios"][:15]:
            lines.append(f"  {item['scenario']} {item['note']}")
    else:
        lines.append("  None.")
    lines.append("")
    lines.append("ADVISORY RECOMMENDATIONS (agreement-guarded)")
    if data["recommendations"]:
        for rec in data["recommendations"][:20]:
            lines.append(f"  [{rec['priority']}] {rec['title']}: {rec['action']} "
                         f"(basis: {rec['stats'].get('basis', 'observed')})")
    else:
        lines.append("  No recommendations from current geographic knowledge.")
    if data["guarded_conflicts"]:
        lines.append(f"  {len(data['guarded_conflicts'])} draft recommendation(s) were adjusted to respect active agreements or instructions.")
    lines.append("")
    lines.append(data["basis_note"])
    return "\n".join(lines)


# ------------------------------------------------------------------- summary

def summary(campaign_id: int, path=None, province_rows: list[dict] | None = None,
            sighting_rows: list[dict] | None = None,
            coverage_data: dict | None = None) -> dict:
    if province_rows is None:
        province_rows = provinces(campaign_id, path=path)
    if sighting_rows is None:
        sighting_rows = sightings(campaign_id, path=path)
    if coverage_data is None:
        coverage_data = coverage(campaign_id, path=path, province_rows=province_rows,
                                 sighting_rows=sighting_rows)
    with db.connect(path) as conn:
        relation_count = int(conn.execute(
            "SELECT COUNT(*) FROM geo_relation WHERE campaign_id = ?",
            (int(campaign_id),)).fetchone()[0])
        observation_count = int(conn.execute(
            "SELECT COUNT(*) FROM geo_observation WHERE campaign_id = ?",
            (int(campaign_id),)).fetchone()[0])
        history_count = int(conn.execute(
            "SELECT COUNT(*) FROM geo_ownership_history WHERE campaign_id = ?",
            (int(campaign_id),)).fetchone()[0])
    counts = {status: 0 for status in TERRITORY_STATUSES}
    for province in province_rows:
        counts[province.get("territory") or "unknown"] = counts.get(
            province.get("territory") or "unknown", 0) + 1
    text = (f"Provinces: {len(province_rows)}  |  Friendly: {counts.get('friendly', 0)}  |  "
            f"Protected: {counts.get('protected', 0)}  |  Neutral: {counts.get('neutral', 0)}  |  "
            f"Hostile: {counts.get('hostile', 0)}  |  Unknown: {counts.get('unknown', 0)}  |  "
            f"Sightings: {len(sighting_rows)}  |  Relations: {relation_count}  |  "
            f"Coverage: {coverage_data['percent']}%")
    return {
        "provinces": len(province_rows), "territory_counts": counts,
        "confirmed": coverage_data["confirmed_provinces"],
        "provisional": coverage_data["provisional_provinces"],
        "outdated": coverage_data["outdated_provinces"],
        "sightings": len(sighting_rows), "relations": relation_count,
        "observations": observation_count, "ownership_changes": history_count,
        "coverage_percent": coverage_data["percent"], "text": text,
    }


def map_state(campaign_id: int, state: dict | None = None, path=None) -> dict:
    """Everything the Strategic Map tab needs in one call."""
    moment = datetime.now(timezone.utc)
    province_rows = provinces(campaign_id, path=path, now=moment)
    positions = layout(campaign_id, path=path)
    for province in province_rows:
        pos = positions.get(province["geo_key"]) or {}
        province["x"] = pos.get("x")
        province["y"] = pos.get("y")
        province["placed"] = bool(pos.get("placed"))
        province["position_source"] = pos.get("position_source") or "not established"
        province["position_uncertainty"] = pos.get("uncertainty") or ""
    sighting_rows = sightings(campaign_id, path=path, now=moment)
    relation_rows = relations(campaign_id, path=path)
    sighting_counts: dict[str, int] = {}
    for sighting in sighting_rows:
        key = _geo_key(sighting.get("province_name")) if sighting.get("province_name") else ""
        if key:
            sighting_counts[key] = sighting_counts.get(key, 0) + 1
    for province in province_rows:
        province["sightings"] = sighting_counts.get(province["geo_key"], 0)
    coverage_data = coverage(campaign_id, path=path, now=moment, province_rows=province_rows,
                             sighting_rows=sighting_rows, relation_rows=relation_rows)
    planning_data = planning(campaign_id, state=state, path=path, now=moment,
                             province_rows=province_rows, sighting_rows=sighting_rows,
                             relation_rows=relation_rows, coverage_data=coverage_data)
    summary_data = summary(campaign_id, path=path, province_rows=province_rows,
                           sighting_rows=sighting_rows, coverage_data=coverage_data)
    return {
        "provinces": province_rows, "relations": relation_rows,
        "sightings": sighting_rows, "history": ownership_history(campaign_id, path=path),
        "coverage": coverage_data, "planning": planning_data, "summary": summary_data,
    }
