"""Validation helpers for OCR values from game panels.

These checks use visible display rules and the versioned local unit table. They
never turn an uncertain OCR token into a confident value. When a value cannot be
resolved, the caller leaves it blank and records why.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

# Display plausibility bounds, not balance values. They catch common OCR joins
# such as "10.3" read as "103". A real panel speed is a small number.
MAX_PLAUSIBLE_SPEED = 30.0
MAX_PLAUSIBLE_HEALTH = 100_000.0
MAX_PLAUSIBLE_UNIT_COUNT = 100_000

_SPEED_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
_HEALTH_FRACTION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)")
_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def normalise_key(value) -> str:
    """Case-fold and normalise hyphens/spacing for unit-name comparison."""
    text = str(value or "").strip().lower()
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("_", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def parse_number(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("%", "").replace(",", "")
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def validate_speed(value) -> tuple[float | None, str]:
    """Return (value, note). Invalid or implausible tokens become None."""
    number = parse_number(value)
    if number is None:
        return None, ""
    if not (0.0 < number <= MAX_PLAUSIBLE_SPEED):
        return None, (f"speed {number:g} is outside the plausible display range "
                      f"0-{MAX_PLAUSIBLE_SPEED:g}")
    return number, ""


def parse_speed_text(text: str) -> tuple[float | None, str, str]:
    """Parse a speed cell text. Returns (value, status, note).

    status is "ok", "invalid" or "missing".
    """
    raw = (text or "").strip()
    if not raw:
        return None, "missing", ""
    match = _SPEED_RE.match(raw)
    if not match:
        # A cell with extra characters is not trusted as a single speed value.
        return None, "invalid", f"speed cell text '{raw[:30]}' is not a plain number"
    number = float(match.group(1))
    if not (0.0 < number <= MAX_PLAUSIBLE_SPEED):
        return None, "invalid", (f"speed OCR '{raw[:30]}' is outside the plausible range "
                                 f"0-{MAX_PLAUSIBLE_SPEED:g}")
    return number, "ok", ""


def parse_health_text(text: str) -> dict:
    """Read health from `current/max` or a percent. Nothing is inferred."""
    raw = " ".join((text or "").split())
    out = {"health_current": None, "health_max": None, "health_percent": None,
           "raw": raw, "status": "missing", "note": ""}
    if not raw:
        return out
    fraction = _HEALTH_FRACTION_RE.search(raw.replace(" ", ""))
    if fraction:
        current = float(fraction.group(1))
        maximum = float(fraction.group(2))
        out["health_current"] = current
        out["health_max"] = maximum
        if maximum <= 0 or current <= 0 or current > maximum or maximum > MAX_PLAUSIBLE_HEALTH:
            out["status"] = "invalid"
            out["note"] = (f"health OCR '{fraction.group(0)}' is not a valid current/max pair")
            return out
        out["health_percent"] = round(100.0 * current / maximum, 1)
        out["status"] = "ok"
        return out
    percent = _PERCENT_RE.search(raw)
    if percent:
        value = float(percent.group(1))
        if 0 <= value <= 100:
            out["health_percent"] = value
            out["status"] = "ok"
            return out
        out["status"] = "invalid"
        out["note"] = f"health percent '{raw[:30]}' is outside 0-100"
    return out


def validate_health_pair(current, maximum) -> tuple[dict, str]:
    """Validate a current/max pair from structured data."""
    out = {"health_current": None, "health_max": None, "health_percent": None}
    cur = parse_number(current)
    top = parse_number(maximum)
    if cur is None or top is None:
        return out, ""
    if top <= 0 or cur <= 0 or cur > top or top > MAX_PLAUSIBLE_HEALTH:
        return out, f"health {cur:g}/{top:g} is not a valid pair"
    out.update({"health_current": cur, "health_max": top,
                "health_percent": round(100.0 * cur / top, 1)})
    return out, ""


def validate_level(level, available_levels=None) -> tuple[int | None, str]:
    value = parse_number(level)
    if value is None:
        return None, ""
    if value != int(value) or value < 1 or value > 10:
        return None, f"unit level {value:g} is outside the allowed range"
    number = int(value)
    if available_levels:
        allowed = {int(item) for item in available_levels if item is not None}
        if allowed and number not in allowed:
            return None, (f"unit level {number} is not in the local unit table "
                          f"(available: {sorted(allowed)})")
    return number, ""


@lru_cache(maxsize=1)
def unit_catalog() -> tuple[dict, dict, dict]:
    """Return (alias->generic, generic->levels, variant->generic) from local rules.

    The data comes from `lwc/data/cow_units.json`, which is versioned with the
    ruleset. Only names and levels are used here. No statistics are invented.
    """
    path = Path(__file__).resolve().parent / "data" / "cow_units.json"
    aliases: dict[str, str] = {}
    levels: dict[str, set[int]] = {}
    variants: dict[str, str] = {}
    if not path.exists():
        return aliases, levels, variants
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return aliases, levels, variants
    for item in payload.get("unit_types", []):
        generic = str(item.get("generic_name") or "").strip()
        if not generic:
            continue
        aliases[normalise_key(generic)] = generic
        levels.setdefault(generic, set())
        for variant in item.get("variants", []):
            name = str(variant.get("unit_name") or "").strip()
            level = variant.get("level")
            if level is not None:
                try:
                    levels[generic].add(int(level))
                except (TypeError, ValueError):
                    pass
            if name:
                variants[normalise_key(name)] = generic
                aliases.setdefault(normalise_key(name), generic)
    return aliases, levels, variants


def match_unit_name(text: str, units: list[dict] | None = None) -> str | None:
    """Match a visible unit name to the versioned generic unit name."""
    key = normalise_key(text)
    if not key:
        return None
    aliases, _levels, _variants = unit_catalog()
    if units:
        local = dict(aliases)
        for unit in units:
            generic = str(unit.get("generic_name") or "").strip()
            if not generic:
                continue
            local[normalise_key(generic)] = generic
            name = str(unit.get("unit_name") or "").strip()
            if name:
                local[normalise_key(name)] = generic
        return local.get(key)
    return aliases.get(key)
