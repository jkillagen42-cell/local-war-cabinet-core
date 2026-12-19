"""Campaign memory: what was seen, when, and what changed since last time."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import db


def _army_label(army: dict) -> str:
    return f"{army.get('owner') or 'unknown'} army"


def record_analysis(campaign_id: int, result: dict, capture_path: str = "") -> dict:
    """Store a vision result as an observation, refresh intel, write change events."""
    observed_at = db.now_iso()
    result = {**result, "observed_at": observed_at}
    evidence = {
        "screen": result.get("screen"),
        "armies": len(result.get("armies", [])),
        "provinces": len(result.get("provinces", [])),
        "notes": result.get("notes"),
    }
    db.add_observation(
        campaign_id,
        source="vision+ocr",
        evidence=evidence,
        payload=result,
        uncertainty=result.get("notes", ""),
        capture_path=capture_path,
    )

    seen_labels: set[tuple[str, str]] = set()
    for army in result.get("armies", []):
        label = _army_label(army)
        province = army.get("province")
        seen_labels.add(("army", label))
        db.upsert_intel(
            campaign_id,
            {
                "kind": "army",
                "label": label,
                "owner": army.get("owner"),
                "quantity": sum(u.get("count") or 0 for u in army.get("units", [])),
                "unit_type": ", ".join(f"{u['type']}x{u['count']}" for u in army.get("units", []))[:200],
                "province": province,
                "confidence": army.get("confidence", 0.4),
                "status": army.get("relation"),
                "evidence": {"units": army.get("units", []), "note": army.get("note", "")},
            },
        )
    for province in result.get("provinces", []):
        label = province.get("name") or "unnamed province"
        seen_labels.add(("province", label))
        db.upsert_intel(
            campaign_id,
            {
                "kind": "province",
                "label": label,
                "owner": province.get("owner"),
                "quantity": province.get("morale"),
                "province": label,
                "confidence": province.get("confidence", 0.4),
                "status": province.get("relation"),
                "evidence": {"terrain": province.get("terrain")},
            },
        )
    db.mark_stale(campaign_id, seen_labels)
    db.touch_campaign(campaign_id)
    return {"observed_at": observed_at, "evidence": evidence, "changes": changes_since_last(campaign_id)}


def changes_since_last(campaign_id: int, limit: int = 2) -> list[str]:
    """Compare the two newest observations and describe what differs."""
    rows = db.observations(campaign_id, limit=limit)
    if len(rows) < 2:
        return ["First observation for this campaign: no earlier picture to compare."]
    new = json.loads(rows[0]["payload"])
    old = json.loads(rows[1]["payload"])
    changes: list[str] = []

    def army_map(payload):
        return {
            (a.get("owner"), a.get("province")): {u["type"]: u.get("count") for u in a.get("units", [])}
            for a in payload.get("armies", [])
        }

    new_armies, old_armies = army_map(new), army_map(old)
    for key in new_armies:
        if key not in old_armies:
            changes.append(f"New army seen: {key[0]} in {key[1] or 'unknown province'}")
        elif new_armies[key] != old_armies[key]:
            before = old_armies[key]
            delta = ", ".join(
                f"{unit} {before.get(unit, 0)} -> {count}"
                for unit, count in new_armies[key].items()
                if before.get(unit, 0) != count
            )
            changes.append(f"Composition change for {key[0]} in {key[1] or 'unknown province'}: {delta}")
    for key in old_armies:
        if key not in new_armies:
            changes.append(f"Army no longer visible: {key[0]} in {key[1] or 'unknown province'} "
                           "(moved, hidden or destroyed - not assumed)")

    old_owner = {(p.get("name")): p.get("relation") for p in old.get("provinces", [])}
    for province in new.get("provinces", []):
        name = province.get("name")
        if name in old_owner and old_owner[name] != province.get("relation"):
            changes.append(f"{name}: relation changed {old_owner[name]} -> {province.get('relation')}")

    old_res = old.get("resources") or {}
    for key, value in (new.get("resources") or {}).items():
        if value is None or old_res.get(key) is None:
            continue
        diff = value - old_res[key]
        if abs(diff) > max(50, old_res[key] * 0.05):
            changes.append(f"{key}: {old_res[key]:g} -> {value:g} ({diff:+g})")

    if not changes:
        changes.append("No visible change since the previous observation.")
    return changes


def intel_with_units(campaign_id: int) -> list[dict]:
    """Remembered intel, with the unit list rebuilt from the stored evidence."""
    out = []
    for row in db.intel_items(campaign_id):
        evidence = json.loads(row["evidence"]) if row["evidence"] else {}
        out.append(
            {
                "kind": row["kind"],
                "label": row["label"],
                "owner": row["owner"],
                "relation": row["status"],
                "province": row["province"],
                "confidence": row["confidence"],
                "observed_at": row["observed_at"],
                "last_seen": row["last_seen"],
                "first_seen": row["first_seen"],
                "stale": bool(row["stale"]),
                "units": evidence.get("units", []),
                "quantity": row["quantity"],
            }
        )
    return out


def age_text(stamp: str) -> str:
    try:
        then = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return "unknown time"
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    minutes = int((datetime.now(timezone.utc) - then).total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 60 * 48:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} d ago"
