"""Detailed individual Army Information panel recognition and guided collection.

The ARMIES list only shows a summary. This module reads the individual Army
Information panel when it is opened by the player. It is label-driven and uses
the versioned local unit table for unit names and levels. Missing, conflicting
or implausible values stay blank and become named information requests.

No game interaction, memory access or network call is used here.
"""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image

from . import panel as panelread
from . import validation

PANEL_ARMY = "Army Information panel"

RELATION_WORDS = {
    "enemy": "enemy", "hostile": "enemy", "at war": "enemy", "war": "enemy",
    "ally": "ally", "allied": "ally", "alliance": "ally",
    "neutral": "neutral", "peace": "neutral",
    "own": "self", "self": "self", "friendly": "self",
}

STATUS_WORDS = (
    "UNDER ATTACK", "IN COMBAT", "ATTACKING", "BOMBARDING", "RETREATING",
    "REFUELING", "MOVING", "IDLE", "RETURNING", "GARRISON", "PATROL",
    "DEFENDING", "EMBARKING", "WAITING",
)

TERRAIN_WORDS = ("plains", "hills", "mountains", "forest", "urban", "sea", "enemy territory")
FORMATION_WORDS = ("division", "regiment", "brigade", "corps", "army", "squadron",
                   "flotilla", "fleet", "battalion", "company", "group", "force",
                   "detachment")
HEADER_EXCLUDE = ("army information", "army details", "army overview")

OWNER_LABELS = ("owner", "nation", "country", "controlled by", "belongs to", "player")
COALITION_LABELS = ("coalition", "alliance", "faction")
RELATION_LABELS = ("diplomatic relation", "diplomatic status", "relation", "diplomacy",
                   "stance")
STATUS_LABELS = ("combat status", "order", "state", "status")
LOCATION_LABELS = ("current province", "location", "province", "position", "stationed in")
DESTINATION_LABELS = ("destination province", "destination", "moving to", "heading to",
                      "en route to", "moving towards", "target")
ARRIVAL_LABELS = ("arrival time", "arrival", "eta", "arrives in", "time to arrival",
                  "remaining time", "travel time")
HEALTH_LABELS = ("hitpoints", "hit points", "health", "hp")
SPEED_LABELS = ("movement speed", "speed")
TERRAIN_LABELS = ("terrain modifier", "terrain type", "terrain bonus", "terrain")
TERRAIN_MODIFIER_LABELS = ("terrain modifier", "terrain bonus")
SPEED_MODIFIER_LABELS = ("speed modifier", "movement modifier")
NAME_LABELS = ("army name", "name")
ID_LABELS = ("army id", "army number", "army #")
UNIT_FRACTION_LABELS = ("unit capacity", "army capacity", "units")

ALL_LABELS = tuple(sorted(set(
    OWNER_LABELS + COALITION_LABELS + RELATION_LABELS + STATUS_LABELS + LOCATION_LABELS
    + DESTINATION_LABELS + ARRIVAL_LABELS + HEALTH_LABELS + SPEED_LABELS + TERRAIN_LABELS
    + TERRAIN_MODIFIER_LABELS + SPEED_MODIFIER_LABELS + NAME_LABELS + ID_LABELS
    + UNIT_FRACTION_LABELS + ("level", "count", "quantity", "unit type", "unit",
                              "type", "attack", "defense", "defence", "damage",
                              "strength", "armor", "armour", "range")),
    key=len, reverse=True))


# ------------------------------------------------------------------ line tools

def _make_lines(words: list[dict]) -> list[dict]:
    if not words:
        return []
    groups: list[dict] = []
    for word in sorted(words, key=lambda item: ((item.get("y") or 0) + (item.get("h") or 10) / 2,
                                                 item.get("x") or 0)):
        centre = (word.get("y") or 0) + (word.get("h") or 10) / 2.0
        height = word.get("h") or 10
        placed = False
        for group in groups:
            tolerance = max(7.0, 0.65 * max(height, group["height"]))
            if abs(centre - group["centre"]) <= tolerance:
                group["words"].append(word)
                count = len(group["words"])
                group["centre"] = (group["centre"] * (count - 1) + centre) / count
                group["height"] = max(group["height"], height)
                placed = True
                break
        if not placed:
            groups.append({"centre": centre, "height": height, "words": [word]})
    groups.sort(key=lambda item: item["centre"])
    out = []
    for group in groups:
        ordered = sorted(group["words"], key=lambda item: item.get("x") or 0)
        out.append({
            "y": round(group["centre"], 1),
            "height": group["height"],
            "words": ordered,
            "text": " ".join(str(w.get("text") or "").strip() for w in ordered
                             if str(w.get("text") or "").strip()),
            "conf": _line_confidence(ordered),
        })
    return out


def _line_confidence(words: list[dict]) -> float:
    values = []
    for word in words:
        value = word.get("conf")
        if value is None:
            value = word.get("confidence")
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 1.0:
            number /= 100.0
        values.append(number)
    if not values:
        return 0.65
    return round(min(0.98, max(0.25, sum(values) / len(values))), 2)


def _clean(value: str) -> str:
    text = " ".join(str(value or "").split())
    return text.strip(" :;|-=_").strip()


def _cut_other_labels(value: str, own_labels: tuple[str, ...]) -> str:
    """Stop a value before another known label written on the same line."""
    others = [label for label in ALL_LABELS if label not in own_labels]
    if not others:
        return value
    pattern = re.compile(r"\s+(?:" + "|".join(re.escape(label) for label in others)
                         + r")\s*[:=]", re.I)
    match = pattern.search(value)
    if match:
        value = value[:match.start()]
    return _clean(value)


def _looks_like_label_only(text: str) -> bool:
    low = validation.normalise_key(text)
    return low in {validation.normalise_key(label) for label in ALL_LABELS}


def _find_label(lines: list[dict], labels: tuple[str, ...],
                index_map: dict[int, int] | None = None) -> tuple[str, dict | None]:
    """Find `label: value` (or label followed by a value on the same line)."""
    ordered = sorted(labels, key=len, reverse=True)
    for index, line in enumerate(lines):
        text = line["text"]
        if not text:
            continue
        low = text.lower()
        for label in ordered:
            if label == "status" and ("diplomatic" in low or "relation" in low):
                continue
            pattern = re.compile(r"(?<![a-z])" + re.escape(label)
                                 + r"(?![a-z])\s*[:#=\-]?\s*(.*)$", re.I)
            match = pattern.search(text)
            if not match:
                continue
            value = _cut_other_labels(_clean(match.group(1)), labels)
            if not value or _looks_like_label_only(value):
                # A label on its own line may have its value on the next line.
                next_index = index + 1
                if next_index < len(lines):
                    candidate = _clean(lines[next_index]["text"])
                    if candidate and not _looks_like_label_only(candidate):
                        value = _cut_other_labels(candidate, labels)
            if value and not _looks_like_label_only(value):
                return value, line
    return "", None


def _extract_relation(lines: list[dict]) -> tuple[str, dict | None]:
    value, line = _find_label(lines, RELATION_LABELS)
    raw = value or ""
    if raw:
        key = validation.normalise_key(raw)
        for word, relation in RELATION_WORDS.items():
            if key == word or key.startswith(word + " ") or f" {word} " in f" {key} ":
                return relation, line
    # A short, standalone relation tag in the top part of the panel is visible data.
    for candidate in lines[:8]:
        text = validation.normalise_key(candidate["text"])
        if text in RELATION_WORDS:
            return RELATION_WORDS[text], candidate
    return "", None


def _normalise_status(value: str) -> str:
    upper = " ".join(str(value or "").upper().split())
    for candidate in STATUS_WORDS:
        if candidate in upper:
            return candidate
    return ""


def _terrain_value(raw: str) -> tuple[str, float | None]:
    text = " ".join(str(raw or "").split())
    low = text.lower()
    terrain = ""
    for word in sorted(TERRAIN_WORDS, key=len, reverse=True):
        if word in low:
            terrain = word
            break
    if not terrain and text and not re.search(r"\d", text):
        terrain = text.title()
    modifier = None
    match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", text)
    if match:
        modifier = float(match.group(1))
    return terrain, modifier


def _parse_arrival_seconds(text: str) -> int | None:
    value = str(text or "")
    match = re.search(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b", value)
    if match:
        return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + int(match.group(3) or 0)
    match = re.search(r"(\d+)\s*h(?:\s*(\d+)\s*m)?", value, re.I)
    if match:
        return int(match.group(1)) * 3600 + int(match.group(2) or 0) * 60
    match = re.search(r"(\d+)\s*m(?:in)?", value, re.I)
    if match:
        return int(match.group(1)) * 60
    return None


def _parse_combat_stats(lines: list[dict]) -> dict:
    stats: dict[str, float] = {}
    stat_names = (("combat strength", "combat_strength"), ("attack value", "attack"),
                  ("defense value", "defense"), ("attack", "attack"),
                  ("defense", "defense"), ("defence", "defense"),
                  ("damage", "damage"), ("strength", "strength"),
                  ("armor", "armor"), ("armour", "armor"), ("range", "range"))
    for line in lines:
        text = line["text"]
        for label, key in stat_names:
            if key in stats:
                continue
            pattern = (r"(?<![a-z])" + re.escape(label)
                       + r"(?:\s+value)?\s*[:=]?\s*([+-]?\d+(?:\.\d+)?)\s*(%?)")
            match = re.search(pattern, text, re.I)
            if match:
                try:
                    stats[key] = float(match.group(1))
                except ValueError:
                    continue
    return stats


# ---------------------------------------------------------------- unit table

def _alias_table(units: list[dict] | None = None) -> tuple[dict, dict]:
    aliases, levels, variants = validation.unit_catalog()
    table = dict(aliases)
    level_table = {name: set(items) for name, items in levels.items()}
    if units:
        for unit in units:
            generic = str(unit.get("generic_name") or "").strip()
            if not generic:
                continue
            table.setdefault(validation.normalise_key(generic), generic)
            level = unit.get("level")
            if level is not None:
                level_table.setdefault(generic, set()).add(int(level))
            name = str(unit.get("unit_name") or "").strip()
            if name:
                table.setdefault(validation.normalise_key(name), generic)
    return table, level_table


def _line_unit_matches(line: dict, aliases: dict) -> list[dict]:
    words = line["words"]
    matches: list[dict] = []
    for start in range(len(words)):
        for length in (4, 3, 2, 1):
            if start + length > len(words):
                continue
            phrase = " ".join(str(w.get("text") or "").strip()
                              for w in words[start:start + length])
            key = validation.normalise_key(phrase)
            if key and key in aliases:
                matches.append({"start": start, "end": start + length,
                                "generic": aliases[key], "text": phrase,
                                "words": words[start:start + length]})
                break
    # Keep non-overlapping matches, preferring the longest visible name.
    matches.sort(key=lambda item: (item["end"] - item["start"], -item["start"]), reverse=True)
    chosen: list[dict] = []
    used: set[int] = set()
    for match in matches:
        span = set(range(match["start"], match["end"]))
        if span & used:
            continue
        used |= span
        chosen.append(match)
    chosen.sort(key=lambda item: item["start"])
    return chosen


def _parse_number_tokens(text: str) -> list[float]:
    out = []
    for token in re.findall(r"\d+(?:\.\d+)?", text or ""):
        try:
            out.append(float(token))
        except ValueError:
            continue
    return out


def _header_columns(lines: list[dict]) -> tuple[dict, float | None]:
    """Find a table header such as Unit Type | Level | Count | HP."""
    keys = {
        "unit": {"unit", "units", "unit type", "type", "name"},
        "level": {"level", "lvl", "lv"},
        "count": {"count", "qty", "quantity", "number", "amount"},
        "health": {"health", "hp", "condition"},
    }
    for line in lines:
        found: dict[str, float] = {}
        for word in line["words"]:
            key = validation.normalise_key(word.get("text"))
            for column, names in keys.items():
                if key in names and column not in found:
                    found[column] = float(word.get("x") or 0) + float(word.get("w") or 0) / 2.0
        if len(found) >= 2:
            return found, line["y"]
    return {}, None


def _column_values(line: dict, columns: dict) -> dict[str, str]:
    buckets: dict[str, list[dict]] = {key: [] for key in columns}
    for word in line["words"]:
        centre = float(word.get("x") or 0) + float(word.get("w") or 0) / 2.0
        nearest = min(columns, key=lambda key: abs(columns[key] - centre))
        # Reject a word far outside its nearest column.
        if abs(columns[nearest] - centre) <= 220:
            buckets[nearest].append(word)
    return {key: " ".join(str(w.get("text") or "").strip()
                          for w in sorted(items, key=lambda w: w.get("x") or 0))
            for key, items in buckets.items()}


def _unit_rows(lines: list[dict], units: list[dict] | None = None) -> list[dict]:
    aliases, level_table = _alias_table(units)
    columns, header_y = _header_columns(lines)
    found: list[dict] = []
    seen: set[tuple] = set()
    unit_lines: list[int] = []
    for index, line in enumerate(lines):
        if header_y is not None and abs(line["y"] - header_y) <= 6:
            continue
        matches = _line_unit_matches(line, aliases)
        if not matches:
            continue
        # One visible row normally names one unit. If a line names more than one,
        # keep each as a separate identified type only when each has its own count.
        for match in matches:
            generic = match["generic"]
            match_words = match["words"]
            start_index = match["start"]
            end_index = match["end"]
            rest_words = [w for i, w in enumerate(line["words"])
                          if i < start_index or i >= end_index]
            rest_text = " ".join(str(w.get("text") or "").strip() for w in rest_words)
            count = None
            level = None
            hp_percent = None
            hp_uncertain = False
            used_columns = False
            if columns and header_y is not None and line["y"] > header_y:
                used_columns = True
                cells = _column_values(line, columns)
                level_text = cells.get("level") or ""
                count_text = cells.get("count") or ""
                health_text = cells.get("health") or ""
                if count_text:
                    match_count = re.search(r"\b(\d{1,6})\b", count_text)
                    if match_count:
                        count = int(match_count.group(1))
                if level_text:
                    match_level = re.search(r"\b(\d{1,2})\b", level_text)
                    if match_level:
                        level = int(match_level.group(1))
                if health_text:
                    health = validation.parse_health_text(health_text)
                    if health["status"] == "ok":
                        hp_percent = health.get("health_percent")
                    elif health["status"] == "invalid":
                        hp_uncertain = True
            # Regex fallback for lines and card-style rows.
            level_match = re.search(r"(?:\b(?:level|lvl|lv)\.?\s*[:=]?\s*|\bL)(\d{1,2})\b",
                                    rest_text, re.I)
            if level is None and level_match:
                level = int(level_match.group(1))
            count_match = (re.search(r"\bx\s*(\d{1,5})\b", rest_text, re.I)
                           or re.search(r"\b(\d{1,5})\s*[x×]\b", rest_text, re.I)
                           or re.search(r"\b(?:count|qty|quantity|units?|number)\s*[:=]?\s*(\d{1,5})\b",
                                        rest_text, re.I))
            if count is None and count_match:
                count = int(count_match.group(1))
            hp_match = re.search(r"\b(?:hp|health)\s*[:=]?\s*(\d{1,3}(?:\.\d+)?)\s*%?", rest_text, re.I)
            percent_match = re.search(r"\b(\d{1,3}(?:\.\d+)?)\s*%", rest_text)
            if hp_percent is None and (hp_match or percent_match):
                raw_hp = float((hp_match or percent_match).group(1))
                if 0 <= raw_hp <= 100:
                    hp_percent = raw_hp
                else:
                    hp_uncertain = True
            # Card layouts put Level / Quantity / HP on a nearby line.
            if not used_columns and (count is None or level is None):
                for other_index in (index - 1, index + 1):
                    if not (0 <= other_index < len(lines)):
                        continue
                    other = lines[other_index]
                    if abs(other["y"] - line["y"]) > 26:
                        continue
                    if _line_unit_matches(other, aliases):
                        continue
                    other_text = other["text"]
                    if level is None:
                        near_level = re.search(r"\b(?:level|lvl|lv)\.?\s*[:=]?\s*(\d{1,2})\b",
                                               other_text, re.I)
                        if near_level:
                            level = int(near_level.group(1))
                    if count is None:
                        near_count = re.search(
                            r"\b(?:count|qty|quantity|units?|number)\s*[:=]?\s*(\d{1,5})\b",
                            other_text, re.I)
                        if near_count:
                            count = int(near_count.group(1))
                    if hp_percent is None:
                        near_hp = re.search(r"\b(?:hp|health)\s*[:=]?\s*(\d{1,3}(?:\.\d+)?)\s*%?",
                                            other_text, re.I)
                        if near_hp and 0 <= float(near_hp.group(1)) <= 100:
                            hp_percent = float(near_hp.group(1))
            # If a line has no explicit labels, only a single bare number is safe.
            if count is None and not used_columns:
                residual = rest_text
                residual = re.sub(r"(?:\b(?:level|lvl|lv)\.?\s*[:=]?\s*|\bL)\d{1,2}\b", " ",
                                  residual, flags=re.I)
                residual = re.sub(r"\b(?:hp|health)\s*[:=]?\s*\d{1,3}(?:\.\d+)?\s*%?", " ",
                                  residual, flags=re.I)
                residual = re.sub(r"\b\d{1,3}\s*%", " ", residual)
                numbers = _parse_number_tokens(residual)
                if len(numbers) == 1 and numbers[0] == int(numbers[0]) and numbers[0] > 0:
                    count = int(numbers[0])
            key = (generic, round(float(line["y"]), 0), round(float(match["words"][0].get("x") or 0), 0))
            if key in seen:
                continue
            seen.add(key)
            unit_lines.append(index)
            valid_level, level_note = validation.validate_level(
                level, level_table.get(generic) or None)
            if count is not None and not (1 <= int(count) <= validation.MAX_PLAUSIBLE_UNIT_COUNT):
                count = None
            found.append({
                "type": generic, "count": int(count) if count is not None else 0,
                "level": valid_level,
                "hp_percent": hp_percent,
                "visible_name": match["text"],
                "_line": line,
                "_match": match,
                "_notes": [level_note] if (level is not None and level_note) else [],
                "_health_uncertain": hp_uncertain,
            })
    return found


# -------------------------------------------------------------- panel parser

def parse_army_detail(words: list[dict], panel_box: tuple[int, int, int, int] | None = None,
                      title: str = "", units: list[dict] | None = None,
                      image=None, tesseract_cmd: str = "tesseract") -> tuple[dict, dict]:
    """Parse one individual Army Information panel from OCR word boxes.

    Returns (army, info). Only values found in the words are returned. The
    parser never fills a missing field from assumptions.
    """
    info = {
        "kind": "army_detail", "status": "unreadable", "panel_title": title,
        "fields_found": [], "missing": [], "uncertain_fields": [], "notes": [],
        "confidence": 0.0, "reason": "",
    }
    if not words:
        info["reason"] = "Panel found, but no text was readable."
        return {}, info
    lines = _make_lines(words)
    full_text = "\n".join(line["text"] for line in lines)
    low_title = (title or "").lower()

    # Header fields.
    army_id = ""
    id_value, _id_line = _find_label(lines, ID_LABELS)
    if id_value:
        match = re.search(r"(\d{1,4})", id_value)
        if match:
            army_id = match.group(1)
    if not army_id:
        match = re.search(r"\bX\s*(\d{1,4})\b", full_text)
        if match:
            army_id = match.group(1)
    name, name_line = _find_label(lines, NAME_LABELS)
    if not name:
        for line in lines[:8]:
            text = line["text"]
            if not text:
                continue
            low = text.lower()
            if any(phrase in low for phrase in HEADER_EXCLUDE):
                continue
            if _looks_like_label_only(text):
                continue
            if re.search(r"\b(?:owner|nation|country|coalition|relation|status|speed|health|"
                         r"terrain|location|province|destination|arrival|unit|level|count)\b",
                         low) and ":" in text:
                continue
            has_formation = any(re.search(r"\b" + re.escape(word) + r"\b", low)
                                for word in FORMATION_WORDS)
            if not has_formation:
                continue
            cleaned = re.sub(r"^\s*[Xx#]\s*\d{1,4}\s*", "", text).strip()
            cleaned = _clean(cleaned)
            if len(cleaned) >= 3 and any(ch.isalpha() for ch in cleaned):
                name = cleaned
                name_line = line
                break
    if not name and " - " in (title or ""):
        tail = title.split(" - ", 1)[1].strip()
        if any(word in tail.lower() for word in FORMATION_WORDS):
            name = _clean(tail)

    owner, _owner_line = _find_label(lines, OWNER_LABELS)
    coalition, _coalition_line = _find_label(lines, COALITION_LABELS)
    relation, relation_line = _extract_relation(lines)
    location, _location_line = _find_label(lines, LOCATION_LABELS)
    destination, _destination_line = _find_label(lines, DESTINATION_LABELS)
    arrival_text, _arrival_line = _find_label(lines, ARRIVAL_LABELS)
    arrival_seconds = _parse_arrival_seconds(arrival_text) if arrival_text else None
    status_value, _status_line = _find_label(lines, STATUS_LABELS)
    status = _normalise_status(status_value)
    if status_value:
        moving = re.search(r"\bmoving\s+to\s+(.+)$", status_value, re.I)
        if moving and not destination:
            destination = _clean(moving.group(1))
    if not status:
        for line in lines:
            text = " ".join(line["text"].upper().split())
            if text in STATUS_WORDS:
                status = text
                break

    terrain, terrain_modifier = "", None
    terrain_raw, terrain_line = _find_label(lines, TERRAIN_LABELS)
    if terrain_raw:
        terrain, terrain_modifier = _terrain_value(terrain_raw)
    mod_raw, mod_line = _find_label(lines, TERRAIN_MODIFIER_LABELS)
    if mod_raw:
        mod_terrain, mod_value = _terrain_value(mod_raw)
        if mod_terrain and not terrain:
            terrain = mod_terrain
        if mod_value is not None:
            terrain_modifier = mod_value
    speed_modifier_raw, _sm_line = _find_label(lines, SPEED_MODIFIER_LABELS)
    speed_modifier = None
    if speed_modifier_raw:
        match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", speed_modifier_raw)
        if match:
            speed_modifier = float(match.group(1))

    # Health.
    health = {"health_current": None, "health_max": None, "health_percent": None}
    health_value, _health_line = _find_label(lines, HEALTH_LABELS)
    health_notes: list[str] = []
    if health_value:
        parsed = validation.parse_health_text(health_value)
        if parsed["status"] == "ok":
            health = parsed
        elif parsed.get("note"):
            health_notes.append(parsed["note"] + "; left blank")

    # Speed, with a small crop re-read when the token is implausible.
    speed = None
    speed_note = ""
    speed_value, speed_line = _find_label(lines, SPEED_LABELS)
    if speed_value:
        token_match = re.search(r"[+-]?\d+(?:\.\d+)?", speed_value)
        token = token_match.group(0) if token_match else speed_value
        speed, speed_status, speed_note_text = validation.parse_speed_text(token)
        if speed_status != "ok":
            speed_notes = [speed_note_text] if speed_note_text else []
            if image is not None and panel_box is not None and speed_line is not None:
                numeric_word = next((w for w in speed_line["words"]
                                     if re.search(r"\d", str(w.get("text") or ""))), None)
                if numeric_word is not None:
                    x = float(numeric_word.get("x") or 0)
                    y = float(numeric_word.get("y") or 0)
                    h = float(numeric_word.get("h") or 10)
                    texts = panelread._cell_ocr(image, panel_box, x - 10, x + 100,
                                                speed_line["y"] - h - 8,
                                                speed_line["y"] + h + 8,
                                                tesseract_cmd, whitelist="0123456789.")
                    candidates: dict[float, list[str]] = {}
                    for text in texts:
                        val, st, _note = validation.parse_speed_text(text)
                        if st == "ok" and val is not None:
                            candidates.setdefault(val, []).append(text)
                    if len(candidates) == 1:
                        speed = next(iter(candidates))
                        speed_note = f"speed cell re-read '{token}' as '{speed:g}'"
                    elif len(candidates) > 1:
                        speed_note = "speed cell gives conflicting values; left blank"
                    else:
                        speed_note = "; ".join(speed_notes + ["speed cell re-read failed; left blank"])
                else:
                    speed_note = "; ".join(speed_notes + ["speed not resolved; left blank"])
            else:
                speed_note = "; ".join(speed_notes + ["speed invalid; left blank"])
    if speed is None and speed_value and speed_note:
        health_notes.append(speed_note)

    combat_stats = _parse_combat_stats(lines)
    if speed_modifier is not None:
        combat_stats.setdefault("speed_modifier", speed_modifier)
    if terrain_modifier is not None:
        combat_stats.setdefault("terrain_modifier", terrain_modifier)

    # Fraction / capacity when explicitly labelled.
    fraction_text = ""
    fraction_raw, _fraction_line = _find_label(lines, UNIT_FRACTION_LABELS + ("unit fraction",))
    if fraction_raw:
        match = re.search(r"(\d{1,4})\s*/\s*(\d{1,4})", fraction_raw)
        if match:
            fraction_text = f"{int(match.group(1))}/{int(match.group(2))}"

    # Unit rows.
    unit_entries = _unit_rows(lines, units=units)
    clean_units = []
    uncertain_fields: list[str] = []
    notes: list[str] = []
    if not unit_entries:
        uncertain_fields.append("composition")
        notes.append("no unit rows were readable; composition left blank")
    for entry in unit_entries:
        notes.extend(entry.get("_notes") or [])
        if entry.get("_health_uncertain"):
            uncertain_fields.append("unit_health")
        count = int(entry.get("count") or 0)
        level = entry.get("level")
        if count <= 0:
            uncertain_fields.append("unit_quantity")
        if level is None:
            uncertain_fields.append("unit_level")
        clean_units.append({
            "type": entry["type"], "count": count,
            "level": level,
            "hp_percent": entry.get("hp_percent"),
        })

    notes.extend(health_notes)
    if health_value and health["health_percent"] is None and not health_notes:
        notes.append("health value was not a valid number; left blank")
    if health["health_percent"] is None and not any("health" in note.lower() for note in notes):
        health_notes.append("health not visible; left blank")
        notes.extend(health_notes)
    if health["health_percent"] is None:
        uncertain_fields.append("health")
    if speed is None:
        uncertain_fields.append("speed")
    if not terrain:
        uncertain_fields.append("terrain")
    if not owner:
        uncertain_fields.append("owner")
    if not combat_stats:
        uncertain_fields.append("combat_stats")
    if not status:
        uncertain_fields.append("combat_status")

    # Confidence: OCR confidence reduced for missing/uncertain key fields.
    base_conf = _line_confidence([w for line in lines for w in line["words"]])
    key_fields = (name or army_id, owner, status, clean_units)
    completeness = sum(1 for item in key_fields if item) / max(1, len(key_fields))
    confidence = round(max(0.30, min(0.95, base_conf * (0.55 + 0.45 * completeness)
                                      - 0.02 * min(4, len(set(uncertain_fields))))), 2)

    army = {
        "source_kind": "army_detail",
        "army_id": army_id,
        "name": name,
        "owner": owner,
        "coalition": coalition,
        "relation": relation,
        "status": status,
        "location": location,
        "destination": destination,
        "arrival_text": arrival_text,
        "arrival_seconds": arrival_seconds,
        "unit_fraction_text": fraction_text,
        "unit_count": (float(fraction_text.split("/")[0]) if fraction_text else None),
        "unit_capacity": (float(fraction_text.split("/")[1]) if fraction_text else None),
        "health_current": health.get("health_current"),
        "health_max": health.get("health_max"),
        "health_percent": health.get("health_percent"),
        "speed": speed,
        "terrain": terrain,
        "terrain_modifier": terrain_modifier,
        "speed_modifier": speed_modifier,
        "combat_stats": combat_stats,
        "strength_value": combat_stats.get("strength"),
        "unit_types": clean_units,
        "uncertain_fields": list(dict.fromkeys(uncertain_fields)),
        "ocr_notes": "; ".join(dict.fromkeys(note for note in notes if note)),
        "confidence": confidence,
    }
    # Remove internal keys from any temporary structures and fill info.
    found_fields = []
    for key in ("army_id", "name", "owner", "coalition", "relation", "status", "location",
                "destination", "arrival_text", "unit_types", "health_current",
                "health_percent", "speed", "terrain", "combat_stats"):
        value = army.get(key)
        if value not in (None, "", [], {}):
            found_fields.append(key)
    missing = []
    if not army["owner"]:
        missing.append("owning nation")
    if not army["coalition"]:
        missing.append("coalition affiliation")
    if not army["unit_types"]:
        missing.append("unit types, quantities and levels")
    else:
        if any(not entry.get("count") for entry in army["unit_types"]):
            missing.append("unit quantities")
        if any(entry.get("level") is None for entry in army["unit_types"]):
            missing.append("unit levels")
    if army["health_percent"] is None and army["health_current"] is None:
        missing.append("health")
    if army["speed"] is None:
        missing.append("movement speed")
    if not army["terrain"]:
        missing.append("terrain and modifiers")
    if not army["status"]:
        missing.append("combat status")
    if not army["combat_stats"]:
        missing.append("visible combat statistics")
    if army["status"] in ("MOVING", "RETURNING", "EMBARKING"):
        if not army["destination"]:
            missing.append("movement destination")
        if not army["arrival_text"]:
            missing.append("arrival time")
    if not army["unit_types"] and not (name or army_id):
        info["reason"] = ("This panel has no readable army name, identifier or unit rows. "
                          "Open the individual Army Information panel again.")
        info["notes"] = notes
        return {}, info

    info.update({
        "status": "read" if army["unit_types"] and (name or army_id) else "partial",
        "fields_found": found_fields,
        "missing": missing,
        "uncertain_fields": army["uncertain_fields"],
        "notes": notes,
        "confidence": confidence,
        "reason": ("" if army["unit_types"] else
                   "Army header was readable, but unit rows were not. Open the Army "
                   "Information panel with the unit table visible."),
    })
    if info["status"] == "partial" and not info["reason"]:
        info["reason"] = "Only part of the Army Information panel was readable."
    return army, info


def parse_army_detail_text(text: str, title: str = "",
                           units: list[dict] | None = None) -> tuple[dict, dict]:
    """Convenience wrapper for plain OCR text (one panel line per row)."""
    words: list[dict] = []
    for row_index, raw_line in enumerate((text or "").splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        parts = [part.strip() for part in re.split(r"\t|\s*\|\s*", line) if part.strip()]
        x = 5
        for part in parts:
            for token in part.split():
                words.append({"text": token, "x": x, "y": 12 + row_index * 22,
                              "w": max(5, len(token) * 7), "h": 12, "conf": 88.0})
                x += max(8, len(token) * 8)
            x += 90
    return parse_army_detail(words, title=title, units=units)


# --------------------------------------------------------- image entry points

def scan_panel_image(path: str | Path, tesseract_cmd: str = "tesseract",
                     units: list[dict] | None = None) -> tuple[dict, dict]:
    """Read one screenshot that should contain an individual Army panel.

    Returns (army, info). If the image is the ARMIES list, army is empty and
    info["kind"] == "armies_list" so the caller can tell the player to use the
    list recognition instead.
    """
    path = Path(path)
    info: dict = {"kind": "army_detail", "status": "unreadable", "panel_title": "",
                  "missing": [], "uncertain_fields": [], "notes": [], "reason": ""}
    try:
        with Image.open(path) as image:
            found = panelread.read_panel(image, tesseract_cmd)
            if not found:
                info["reason"] = "No game panel was found in this screenshot."
                return {}, info
            title = found.get("title") or ""
            words = found.get("words") or []
            rows, row_info = panelread.army_rows(words, found["box"], image=image,
                                                 tesseract_cmd=tesseract_cmd)
            if rows:
                info.update({
                    "kind": "armies_list", "status": "list", "panel_title": title,
                    "rows": len(rows),
                    "reason": ("This is the ARMIES list. It gives a summary only. Click one army "
                               "in the game to open its individual Army Information panel."),
                    "list_info": row_info,
                })
                return {}, info
            army, detail_info = parse_army_detail(
                words, found["box"], title=title, units=units, image=image,
                tesseract_cmd=tesseract_cmd)
            detail_info["panel_title"] = title
            detail_info["panel_box"] = list(found["box"])
            detail_info["raw_text"] = (found.get("text") or "")[:2000]
            if title and not detail_info.get("reason"):
                detail_info["reason"] = ""
            return army, detail_info
    except OSError as exc:
        info["reason"] = f"Cannot open image: {exc}"
        return {}, info


def record_panel_image(campaign_id: int, path: str | Path,
                       tesseract_cmd: str = "tesseract",
                       units: list[dict] | None = None,
                       source: str = "Army panel import",
                       path_db=None) -> dict:
    """Recognise one Army Information panel image and store it in campaign memory."""
    army, info = scan_panel_image(path, tesseract_cmd=tesseract_cmd, units=units)
    if not army:
        return {"ok": False, "info": info, "record": {}, "result": {}}
    from . import military                # local import avoids a module cycle
    provenance = {
        "screenshot": str(path), "panel_box": info.get("panel_box"),
        "panel_title": info.get("panel_title"), "method": "ocr",
        "reader": "army detail OCR", "fields_found": info.get("fields_found") or [],
    }
    result = military.record_army_observation(
        campaign_id, army, source=str(path), screen="army_info", path=path_db,
        provenance=provenance)
    record = result["records"][0] if result.get("records") else {}
    return {"ok": bool(record), "info": info, "record": record, "result": result}


# ----------------------------------------------------------- guided collection

SIDE_TARGETS = (
    ("friendly", "Friendly (your own army)",
     "Open the ARMIES list for your summary rows. Then click one of your armies on the "
     "map and open its Army Information panel to see unit types, quantities and levels."),
    ("allied", "Allied army",
     "On the map, click an army of an allied nation. Open its Army Information panel. "
     "Confirm the relation in the Diplomacy / Coalition panel if the panel does not show it."),
    ("neutral", "Neutral army",
     "On the map, click an army of a neutral nation. Open its Army Information panel. "
     "Confirm the relation in the Diplomacy / Coalition panel if the panel does not show it."),
    ("hostile", "Hostile army",
     "On the map, click an enemy army. Open its Army Information panel. Confirm the "
     "official war relation in the Diplomacy / Coalition panel if the panel does not show it."),
)


def _has_composition(item: dict) -> bool:
    units = item.get("unit_types") or []
    return any(int(unit.get("count") or 0) > 0 for unit in units if isinstance(unit, dict))


def _is_detailed(item: dict, side: str) -> bool:
    units = item.get("unit_types") or []
    if not units or not all(int(unit.get("count") or 0) > 0 for unit in units):
        return False
    if any(unit.get("level") is None for unit in units):
        return False
    if side != "friendly" and not item.get("owner"):
        return False
    return True


def collection_progress(campaign_id: int, path=None) -> dict:
    """Coverage of the guided collection targets, per relation."""
    from . import military
    try:
        forces = military.armies(campaign_id, path=path)
    except Exception:                     # noqa: BLE001 - guide must still render
        forces = []
    rows = []
    for side, label, instruction in SIDE_TARGETS:
        of_side = [item for item in forces if item.get("side") == side]
        detailed = [item for item in of_side if _is_detailed(item, side)]
        partial = [item for item in of_side if _has_composition(item) and item not in detailed]
        if detailed:
            status = "collected"
            missing = ""
        elif partial or of_side:
            status = "partial"
            if partial:
                sample = partial[0]
                missing_bits = []
                if any(not int(u.get("count") or 0) for u in sample.get("unit_types") or []):
                    missing_bits.append("unit quantities")
                if any(u.get("level") is None for u in sample.get("unit_types") or []):
                    missing_bits.append("unit levels")
                if side != "friendly" and not sample.get("owner"):
                    missing_bits.append("owning nation")
                missing = ", ".join(missing_bits) or "full Army Information panel fields"
            else:
                missing = "unit types, quantities and levels (ARMIES list summary only)"
        else:
            status = "missing"
            missing = "one representative army of this relation with its panel open"
        rows.append({
            "side": side, "label": label, "status": status,
            "count": len(of_side), "detailed": len(detailed),
            "instruction": instruction, "missing": missing,
            "panel_to_open": PANEL_ARMY,
            "steps": [
                "Play normally. Do not use automation.",
                "Open the game panel manually: " + instruction,
                "Keep the panel open and capture a screenshot with Win+Shift+S or PrtSc.",
                "Import the screenshot with 'Import Army Information panel(s)'.",
                "Check the record in Armies & Memory. Correct any field by hand if needed.",
            ],
        })
    detailed_total = sum(row["detailed"] for row in rows)
    return {
        "campaign_id": int(campaign_id), "sides": rows,
        "targets_collected": sum(1 for row in rows if row["status"] == "collected"),
        "targets_total": len(rows), "detailed_armies": detailed_total,
        "generated_from": "observed campaign army memory",
    }


def guided_collection_text(campaign_id: int, path=None) -> str:
    progress = collection_progress(campaign_id, path=path)
    lines = ["GUIDED ARMY PANEL COLLECTION (manual navigation only)", ""]
    lines.append("No individual Army Information panel is present in the existing captured "
                 "screenshots. Collect representative examples of each relation below.")
    lines.append("The app never clicks, scrolls or sends keys. You open the panels; "
                 "the app reads your screenshots locally with OCR.")
    lines.append("")
    for row in progress["sides"]:
        mark = {"collected": "OK", "partial": "PARTIAL", "missing": "MISSING"}[row["status"]]
        lines.append(f"[{mark}] {row['label']} - {row['detailed']} detailed record(s), "
                     f"{row['count']} tracked in total.")
        if row["missing"]:
            lines.append(f"  Missing: {row['missing']}.")
        lines.append(f"  Open: {row['panel_to_open']}.")
        lines.append(f"  How: {row['instruction']}")
        lines.append("")
    lines.extend([
        "WHAT TO MAKE VISIBLE IN EACH ARMY INFORMATION PANEL",
        "- Army identifier and name.",
        "- Owning nation and coalition affiliation (or the Diplomacy / Coalition panel).",
        "- Unit table: unit type, quantity and level for every visible unit.",
        "- Health, movement speed and any terrain modifier shown.",
        "- Combat status and visible combat statistics (attack, defense, damage, strength).",
        "- Movement destination and arrival time when the army is moving.",
        "",
        "HOW TO CAPTURE A PANEL",
        "1. Open the panel manually in the game and wait until the text is steady.",
        "2. Press Win+Shift+S (or PrtSc) and save the screenshot as PNG or JPG.",
        "3. In Military Intelligence -> Guided Collection, press 'Import Army Information panel(s)'.",
        "4. Check confidence, freshness and missing fields in Armies & Memory.",
        "5. If the app says a value is ambiguous, correct it by hand instead of guessing.",
    ])
    # Economic guided collection is appended without changing the army guide or
    # geographic coverage guidance.
    try:
        from . import economy
        lines.extend(["", economy.guided_collection_text(campaign_id, path=path)])
    except Exception:                     # noqa: BLE001 - economic guide is optional
        pass
    return "\n".join(lines)
