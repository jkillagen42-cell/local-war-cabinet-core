"""Read province names and morale from OCR text of the strategic map.

The vision model often cannot read the small map labels. The text reader can, so
this fallback keeps the map useful. Values are marked as read by the text reader,
with a lower confidence, and are never invented.
"""
from __future__ import annotations

import re

MENU_WORDS = {
    "province", "morale", "production", "daily", "food", "goods", "metal", "oil", "rare",
    "money", "manpower", "army", "armies", "map", "split", "return", "options", "confirm",
    "cancel", "close", "back", "next", "previous", "more", "less", "close", "filters",
    "items", "war", "peace", "trade", "research", "victory", "points", "rank", "ranking",
    "news", "newspaper", "world", "day", "time", "speed", "alliance", "coalition", "nation",
    "country", "espionage", "report", "reports", "province administration", "administration",
    "stockpile", "stock", "capacity", "player", "governor", "active", "queue", "build",
    "building", "level", "units", "unit", "division", "divisions", "combat", "battle",
    "premium", "gold", "shop", "game", "settings", "menu", "home", "profile", "sir",
    "stock", "market", "stock market", "army", "diplomacy", "intelligence",
}

PERCENT = re.compile(r"(\d{1,3})\s*%")
NAME = re.compile(r"^[A-Z][A-Za-z'’\-\.]*(?:\s+[A-Z][A-Za-z'’\-\.]*){0,2}$")


def _clean(line: str) -> str:
    return re.sub(r"\s+", " ", line.replace("\u00a0", " ")).strip()


def find_provinces(text: str, game: str = "call_of_war") -> list[dict]:
    """Pairs of province name and morale that appear next to each other."""
    lines = [_clean(line) for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    found: dict[str, dict] = {}
    for index, line in enumerate(lines):
        percent = PERCENT.search(line)
        if not percent:
            continue
        morale = int(percent.group(1))
        if morale > 100:
            continue
        candidates = [line[:percent.start()]]
        if index > 0:
            candidates.append(lines[index - 1])
        if index + 1 < len(lines):
            candidates.append(lines[index + 1])
        name = None
        for candidate in candidates:
            candidate = candidate.strip(" -:|\u00b7[](){},.;")
            if not candidate or len(candidate) > 32:
                continue
            if any(word in candidate.lower() for word in MENU_WORDS):
                continue
            if NAME.match(candidate):
                name = candidate
                break
        if not name:
            continue
        key = name.lower()
        if key in found:
            continue
        found[key] = {
            "name": name, "morale": morale, "confidence": 0.5,
            "evidence_class": "observed", "source": "text reader",
            "raw": line,
        }
    if not found:
        found = _names_without_morale(lines)
    return list(found.values())


def _names_without_morale(lines: list[str]) -> dict[str, dict]:
    """Province labels alone, when no morale percentage sits next to them."""
    found: dict[str, dict] = {}
    for line in lines:
        candidate = line.strip(" -:|·[](){},.;")
        if not (4 <= len(candidate) <= 28):
            continue
        words = re.findall(r"[A-Za-z'’\-.]+", candidate)
        if candidate.lower() in MENU_WORDS or any(word.lower() in MENU_WORDS for word in words):
            continue
        if not re.fullmatch(r"[A-Za-z][A-Za-z'’\-.]*(?:\s+[A-Z][A-Za-z'’\-.]*){0,2}", candidate):
            continue
        if candidate.islower():
            continue
        # Map labels are written in capitals. Mixed-case OCR noise like "TouNdsTow" or
        # a two-letter fragment is not a province name, so it is not recorded.
        if not candidate.isupper() and not candidate.istitle():
            continue
        if any(len(word) < 3 for word in words) or sum(len(word) for word in words) < 5:
            continue
        found.setdefault(candidate.lower(), {
            "name": candidate, "morale": None, "confidence": 0.4,
            "evidence_class": "observed", "source": "text reader (label only)",
            "raw": line,
        })
    return found


def province_records(provinces: list[dict], source: str = "", observed_at: str | None = None
                     ) -> list[dict]:
    out = []
    for province in provinces:
        if province.get("morale") is None:
            out.append({
                "category": "domestic", "kind": "province", "subject": province["name"],
                "attribute": "seen", "value": "on the map",
                "confidence": province.get("confidence", 0.4),
                "evidence_class": "observed", "observed_at": observed_at,
                "source": source, "screen": "strategic_map",
                "notes": "province label read from the map; ownership not visible",
            })
            continue
        out.append({
            "category": "domestic", "kind": "province", "subject": province["name"],
            "attribute": "morale", "value": f"{province['morale']}%",
            "numeric": float(province["morale"]),
            "confidence": province.get("confidence", 0.5),
            "evidence_class": province.get("evidence_class", "observed"),
            "observed_at": observed_at, "source": source, "screen": "strategic_map",
            "notes": "morale read from the map label by the text reader",
        })
    return out


def resource_seeds(text: str) -> dict[str, float]:
    """Top-bar numbers: 21k, 15k ... paired with their words when both are present."""
    lowered = (text or "").lower()
    out: dict[str, float] = {}
    for name in ("food", "goods", "metal", "oil", "rare", "money", "manpower"):
        match = re.search(name + r"[^\d]{0,12}([\d.,]+)\s*(k|m)?", lowered)
        if not match:
            continue
        raw = match.group(1).replace(",", "")
        try:
            value = float(raw)
        except ValueError:
            continue
        suffix = (match.group(2) or "").lower()
        if suffix == "k":
            value *= 1000
        elif suffix == "m":
            value *= 1_000_000
        out[name] = value
    return out
