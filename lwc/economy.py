"""Persistent economic intelligence and advisory production planning.

The module keeps campaign-specific economic memory in schema v9:

* observed resource stockpiles, production, consumption, manpower, money,
  war bonds, province production, buildings, infrastructure, queues, research
  and Stock Market values with history and freshness;
* verified resource identities (food, goods, metal, oil, rare, manpower,
  money, war_bonds, gold) instead of only generic top-bar slot numbers;
* lightweight projections that are clearly labelled as projections;
* a production planner that uses the local ruleset and observed economy;
* economic coverage and guided manual collection instructions.

Uncertain values are rejected. Confirmed or manually corrected values are
protected from incorrect OCR observations. Nothing here starts production,
construction, research or market transactions. All advice is advisory.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone

from . import db

STALE_HOURS = 24.0
EMERGENCY_HOURS = 24.0
MIN_CONFIDENCE = 0.65

RESOURCES = ("food", "goods", "metal", "oil", "rare", "manpower")
CURRENCIES = ("money", "war_bonds", "gold")
IDENTITIES = RESOURCES + CURRENCIES
IDENTITY_LABELS = {
    "food": "Food", "goods": "Goods", "metal": "Metal", "oil": "Oil",
    "rare": "Rare materials", "manpower": "Manpower", "money": "Money (cash)",
    "war_bonds": "War bonds", "gold": "Gold (premium currency)",
}
TRACKED = RESOURCES + ("money", "war_bonds")
IDENTITY_WORDS = {
    "food": (r"\bfood\b",),
    "goods": (r"\bgoods\b",),
    "metal": (r"\bmetal\b",),
    "oil": (r"\boil\b",),
    "rare": (r"\brare(?:\s+materials?)?\b",),
    "manpower": (r"\bmanpower\b",),
    "money": (r"\bmoney\b", r"\bcash\b"),
    "war_bonds": (r"\bwar\s*bonds?\b", r"\bbonds?\b"),
    "gold": (r"\bgold\b",),
}

# Verified fixed Call of War top-bar layout. Slot 6 shows stockpile/capacity
# for manpower. Gold is a separate premium currency slot anchored to '+'.
# Money and war bonds are never inferred from the icon-only top bar.
TOP_BAR_LAYOUT = {
    "slot_1": "food", "slot_2": "goods", "slot_3": "metal",
    "slot_4": "oil", "slot_5": "rare", "slot_6": "manpower",
    "gold": "gold",
}
TOP_BAR_IDENTITY_BASIS = (
    "verified fixed top-bar layout: food, goods, metal, oil, rare, manpower; "
    "slot 6 shows stockpile/capacity; gold is premium currency"
)

ECONOMIC_SCREENS = {
    "resource_overview", "construction", "research", "military_production",
    "stock_market", "province_admin", "strategic_map",
}

# Reject browser, login, loading and unrelated content before any economy read.
_LOGIN_RE = re.compile(
    r"\b(sign in|sign up|log in|login|password|create account|register|"
    r"privacy policy|terms of service|cookie|bookmarks?|new tab|address bar|"
    r"search the web|www\.|https?://|homepage)\b", re.I)
_LOADING_RE = re.compile(r"\b(loading|please wait|connecting|reconnecting|"
                         r"initialising|initializing)\b", re.I)
_GAME_HINT_RE = re.compile(
    r"\b(call of war|stock market|province|production|stockpile|resource|"
    r"construction|research|military production|food|goods|metal|oil|manpower|"
    r"money|war bonds|queue|building|unit price|all offers|my trades|"
    r"current orders|executed orders|total price|buy food|sell food|"
    r"infantry|tank|artillery|armor|aircraft|warship|barracks|factory|foundry|"
    r"producing|recruiting|training|upgrade)\b", re.I)

_NUMBER_TOKEN = re.compile(
    r"(?<![\w:])([+-]?)(\d[\d,]*(?:\.\d+)?)\s*([kKmM]?)"
    r"(?:\s*/\s*(\d[\d,]*(?:\.\d+)?)\s*([kKmM]?))?(?![\w])")
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([dhms])\b", re.I)
_CLOCK = re.compile(r"\b(?:(\d{1,3}):)?(\d{1,2}):(\d{2})\b")
_PERCENT = re.compile(r"\b(\d{1,3}(?:\.\d+)?)\s*%")
_STOCKWORD = re.compile(
    r"\b(stockpile|stock|stored|reserve|reserves|available|current|holdings|"
    r"balance|amount|total|on hand|existing)\b", re.I)
_PRODWORD = re.compile(
    r"\b(production|produced|produce|per\s+hour|hourly|income|output|gain|"
    r"generation|generated)\b|/\s*h\b", re.I)
_CONSWORD = re.compile(
    r"\b(consumption|consumed|consume|consumes|upkeep|usage|used\s+per\s+hour|"
    r"drain|expenses?|spending|spend|decrease|decreases|loss)\b", re.I)
_CAPWORD = re.compile(
    r"\b(capacity|maximum|max|cap|limit|storage\s+limit)\b", re.I)

_TRADE_RE = re.compile(
    r"\b(Sold|Bought|Buy|Sell)\s+([\d,]+)\s*@\s*(\d+(?:\.\d+)?)"
    r"(?:\s*\$?\s*([\d,]+))?", re.I)
_OFFER_RE = re.compile(r"([+-]?)\s*([\d,]+)\s*@\s*(\d+(?:\.\d+)?)")
_HEADER_RE = re.compile(
    r"\b(BUY|SELL)\s+(FOOD|GOODS|METAL|OIL|RARE(?:\s+MATERIALS)?|MANPOWER)\b", re.I)

DEFAULT_DOCTRINE = "Allies"


# --------------------------------------------------------------- basic helpers

def _now() -> str:
    return db.now_iso()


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


def _json(value) -> str:
    return json.dumps(value or {}, ensure_ascii=False)


def _loads(value, default):
    if value in (None, ""):
        return default
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _norm(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def _key(value) -> str:
    return _norm(value).casefold()


def _number(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("$", "")
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _fmt_number(value: float | None) -> str:
    if value is None:
        return ""
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value)):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _caption(text: str) -> str:
    return IDENTITY_LABELS.get(text, _norm(text).capitalize() or "Unknown")


def _identity_in_line(text: str) -> list[tuple[str, int, int]]:
    """Find explicit resource identity words in a line (with spans)."""
    found: list[tuple[str, int, int]] = []
    lowered = text.lower()
    for identity in IDENTITIES:
        for pattern in IDENTITY_WORDS[identity]:
            for match in re.finditer(pattern, lowered):
                start, end = match.span()
                if any(not (end <= a or start >= b) for _id, a, b in found):
                    continue
                found.append((identity, start, end))
    found.sort(key=lambda item: item[1])
    return found


def _suffix_mult(suffix: str) -> float:
    return {"": 1.0, "k": 1000.0, "m": 1_000_000.0}.get((suffix or "").lower(), 1.0)


def _parse_tokens(text: str) -> list[dict]:
    tokens = []
    for match in _NUMBER_TOKEN.finditer(text or ""):
        sign, digits, suffix, cap_digits, cap_suffix = match.groups()
        try:
            value = float(digits.replace(",", "")) * _suffix_mult(suffix)
        except ValueError:
            continue
        if sign == "-":
            value = -value
        token = {"value": value, "raw": match.group(0), "start": match.start(),
                 "end": match.end(), "capacity": None}
        if cap_digits is not None:
            try:
                capacity = float(cap_digits.replace(",", "")) * _suffix_mult(cap_suffix)
            except ValueError:
                capacity = None
            if capacity is not None and capacity > 0:
                token["capacity"] = capacity
        tokens.append(token)
    return tokens


def _parse_duration(text: str) -> float | None:
    total = 0.0
    found = False
    for amount, unit in _DURATION_PART.findall(text or ""):
        try:
            value = float(amount)
        except ValueError:
            continue
        factor = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}[unit.lower()]
        total += value * factor
        found = True
    if found:
        return total
    match = _CLOCK.search(text or "")
    if match:
        hours = float(match.group(1) or 0)
        minutes = float(match.group(2))
        seconds = float(match.group(3))
        return hours * 3600 + minutes * 60 + seconds
    return None


def _unrelated_content(text: str, screen: str, title: str = "") -> str:
    combined = f"{title}\n{text}"
    if screen not in ECONOMIC_SCREENS:
        return f"screen '{screen or 'unknown'}' is not an economic game panel"
    if _LOGIN_RE.search(combined):
        return "login, browser or unrelated content is not economic intelligence"
    if _LOADING_RE.search(combined) and not _GAME_HINT_RE.search(combined):
        return "loading screen is not economic intelligence"
    if not _GAME_HINT_RE.search(combined) and screen not in (
            "resource_overview", "province_admin"):
        return "no game economic evidence in the text"
    return ""


# ------------------------------------------------------------------ text parser

def parse_economics_text(text: str, screen: str = "", title: str = "") -> dict:
    """Parse explicitly labelled economic values from panel or OCR text.

    Returns {"observations": [...], "rejected": [...]}. Values are accepted only
    when a resource identity and an economic label are present. Ambiguous or
    malformed values are rejected, never guessed.
    """
    observations: list[dict] = []
    rejected: list[dict] = []
    reason = _unrelated_content(text or "", screen, title)
    if reason:
        return {"observations": [], "rejected": [{"raw": "", "reason": reason}]}
    context_kind = ""
    context_allowed = screen == "resource_overview" or "resource" in _key(title)
    for raw_line in (text or "").splitlines():
        line = _norm(raw_line)
        if not line:
            context_kind = ""
            continue
        low = line.lower()
        if not _identity_in_line(line):
            if _CONSWORD.search(low):
                context_kind = "resource_consumption"
            elif _PRODWORD.search(low):
                context_kind = "resource_production"
            elif _STOCKWORD.search(low):
                context_kind = "resource_stockpile"
            elif _CAPWORD.search(low):
                context_kind = "capacity"
            _parse_capacity_line(line, observations, rejected)
            continue
        identities = _identity_in_line(line)
        if len(identities) > 1:
            rejected.append({"raw": line[:160],
                             "reason": "multiple resource identities on one line; split or label each value"})
            continue
        identity = identities[0][0]
        if identity == "money" and screen == "stock_market":
            # Market $ values are prices and transactions, handled separately.
            continue
        tokens = _parse_tokens(line)
        if not tokens:
            rejected.append({"raw": line[:160], "reason": f"{_caption(identity)} value not readable"})
            continue
        if len(tokens) > 1 and tokens[0].get("capacity") is None:
            rejected.append({"raw": line[:160],
                             "reason": f"multiple values near {_caption(identity)} label; not guessed"})
            continue
        token = tokens[0]
        # Ignore time-like values such as 'Day 12' in stockpile lines only if extra.
        keyword_text = low
        if _CONSWORD.search(keyword_text):
            kind, attribute = "resource_consumption", "per_hour"
        elif _PRODWORD.search(keyword_text):
            kind, attribute = "resource_production", "per_hour"
        elif _CAPWORD.search(keyword_text) and not _STOCKWORD.search(keyword_text):
            kind, attribute = "resource_stockpile", "capacity"
        elif _STOCKWORD.search(keyword_text):
            kind, attribute = "resource_stockpile", "stockpile"
        elif context_allowed and context_kind:
            if context_kind == "capacity":
                kind, attribute = "resource_stockpile", "capacity"
            else:
                kind, attribute = context_kind, ("per_hour" if context_kind != "resource_stockpile"
                                                 else "stockpile")
        elif context_allowed and len(tokens) == 1:
            # Known Resource overview panel: each row names the resource and shows one
            # value (or stockpile/capacity for manpower). Never used on other panels.
            kind, attribute = "resource_stockpile", "stockpile"
            evidence_note = ("explicit resource name with a single value on the "
                             "Resource overview panel")
        else:
            rejected.append({"raw": line[:160],
                             "reason": f"no explicit stockpile, production or consumption label for {_caption(identity)}"})
            continue
        value = token["value"]
        evidence_note = "explicit label"
        if kind in ("resource_production", "resource_consumption") and "per hour" not in low \
                and "/h" not in low.replace(" ", "") and "hourly" not in low \
                and "daily" not in low:
            # Hourly kind must say it is hourly; daily values are rejected as different units.
            if "daily" in low or "/d" in low.replace(" ", ""):
                rejected.append({"raw": line[:160],
                                 "reason": "daily value is not hourly production or consumption"})
                continue
            if "/h" not in token["raw"].lower() and "hour" not in low:
                rejected.append({"raw": line[:160],
                                 "reason": "production or consumption period is not shown"})
                continue
        if kind == "resource_stockpile" and attribute == "stockpile":
            if value < 0:
                rejected.append({"raw": line[:160], "reason": "negative stockpile rejected"})
                continue
        elif kind == "resource_stockpile" and attribute == "capacity":
            value = abs(value)
            if value == 0:
                rejected.append({"raw": line[:160], "reason": "zero capacity rejected"})
                continue
        elif kind == "resource_production":
            if value < 0:
                rejected.append({"raw": line[:160], "reason": "negative production rejected"})
                continue
            unit = "/h"
            evidence_note = "explicit hourly production"
        else:  # consumption
            value = abs(value)
            unit = "/h"
            evidence_note = "explicit hourly consumption"
        if kind == "resource_stockpile":
            unit = ""
        elif attribute != "per_hour":
            unit = ""
        obs = {
            "kind": kind, "subject": identity, "attribute": attribute,
            "value": _fmt_number(value), "numeric": float(value), "unit": unit,
            "confidence": 0.82 if screen != "resource_overview" else 0.85,
            "evidence_class": "observed",
            "notes": evidence_note + "; source text line",
            "data": {"raw": line[:200], "identity_basis": "explicit text label"},
        }
        observations.append(obs)
        if kind == "resource_stockpile" and attribute == "stockpile" and token["capacity"] is not None:
            observations.append({
                "kind": "resource_stockpile", "subject": identity, "attribute": "capacity",
                "value": _fmt_number(token["capacity"]), "numeric": float(token["capacity"]),
                "unit": "", "confidence": 0.82, "evidence_class": "observed",
                "notes": "capacity shown after '/'; not a stockpile",
                "data": {"raw": line[:200], "identity_basis": "explicit text label"},
            })

    return {"observations": observations, "rejected": rejected}


def _parse_capacity_line(line: str, observations: list[dict], rejected: list[dict]) -> None:
    low = line.lower()
    if "capacity" not in low:
        return
    tokens = _parse_tokens(line)
    if len(tokens) != 1:
        return
    value = tokens[0]["value"]
    if value <= 0:
        rejected.append({"raw": line[:160], "reason": "capacity must be positive"})
        return
    if "military" in low or "unit production" in low or "factory" in low:
        subject, attribute = "military", "production_capacity"
    elif "construction" in low or "build" in low:
        subject, attribute = "construction", "capacity"
    elif "research" in low:
        subject, attribute = "research", "capacity"
    elif "industrial" in low or "industry" in low:
        subject, attribute = "industrial", "capacity"
    else:
        return
    observations.append({
        "kind": "capacity", "subject": subject, "attribute": attribute,
        "value": _fmt_number(value), "numeric": float(value), "unit": "",
        "confidence": 0.8, "evidence_class": "observed",
        "notes": "explicit capacity label",
        "data": {"raw": line[:200]},
    })


def parse_queue_text(text: str, screen: str = "", known_buildings: list[str] | None = None,
                     known_units: list[str] | None = None, title: str = "") -> dict:
    """Parse construction, research and military-production queue lines.

    A line is accepted only with a known project/unit name or an explicit action
    keyword, plus a readable progress/time/count. Unknown or malformed lines are
    rejected and never guessed.
    """
    observations: list[dict] = []
    rejected: list[dict] = []
    reason = _unrelated_content(text or "", screen, title)
    if reason:
        return {"observations": [], "rejected": [{"raw": "", "reason": reason}]}
    if screen not in ("construction", "research", "military_production", "resource_overview"):
        return {"observations": [], "rejected": []}
    buildings = [name for name in (known_buildings or []) if name]
    units = [name for name in (known_units or []) if name]
    header_words = {
        "construction", "research", "military production", "production", "queue",
        "building", "buildings", "upgrade", "available", "cost", "costs", "time",
        "progress", "remaining", "level", "technology", "doctrine", "unit",
        "units", "army", "armies", "province", "province administration", "build queue",
    }
    for raw_line in (text or "").splitlines():
        line = _norm(raw_line)
        if not line or len(line) < 4:
            continue
        low = line.lower()
        if low.strip(" :.-") in header_words:
            continue
        percent_match = _PERCENT.search(line)
        percent = float(percent_match.group(1)) if percent_match else None
        if percent is not None and not (0 <= percent <= 100):
            percent = None
        seconds = _parse_duration(line)
        level_match = re.search(r"\b(?:level|lvl|lv)\s*(\d{1,2})\b", low)
        level = int(level_match.group(1)) if level_match else None
        count_match = re.search(r"\b(?:x\s*(\d{1,4})|(\d{1,4})\s*x)\b", low)
        count = int(count_match.group(1) or count_match.group(2)) if count_match else None
        if screen == "construction":
            name = next((b for b in buildings if b.lower() in low), "")
            explicit = re.search(r"\b(construct(?:ion|ing)?|building|upgrade|build(?:ing)?|queue)\b",
                                 low)
            if not name and explicit:
                tail = line[explicit.end():].strip(" :-|")
                tail = re.sub(r"\b(level|lvl|lv)\s*\d{1,2}\b.*$", "", tail, flags=re.I).strip()
                tail = re.sub(r"[+\-]?\d[\d,]*\s*%.*$", "", tail).strip()
                tail = re.split(r"\b\d+\s*[dhms]\b|\b\d{1,3}:\d{2}\b", tail)[0].strip(" :-|")
                if 2 <= len(tail) <= 60 and re.search(r"[A-Za-z]", tail):
                    name = tail
            if not name or not re.search(r"[A-Za-z]", name):
                continue
            if percent is None and seconds is None and "queue" not in low and level is None:
                rejected.append({"raw": line[:160],
                                 "reason": "construction line has no progress, time, level or queue marker"})
                continue
            attrs = []
            if percent is not None:
                attrs.append(("progress", percent, "%"))
            if seconds is not None:
                attrs.append(("remaining", seconds, "s"))
            if not attrs and level is not None:
                attrs.append(("level", float(level), ""))
            for attribute, value, unit in attrs:
                observations.append({
                    "kind": "construction_queue", "subject": name, "attribute": attribute,
                    "value": _fmt_number(value), "numeric": float(value), "unit": unit,
                    "confidence": 0.8, "evidence_class": "observed",
                    "notes": "explicit construction queue line",
                    "data": {"raw": line[:200], "level": level, "progress_percent": percent,
                             "remaining_seconds": seconds},
                })
        elif screen == "research":
            explicit = re.search(r"\b(research(?:ing|ed)?|technology|doctrine|study|breakthrough)\b", low)
            if not explicit:
                continue
            if percent is None and seconds is None and level is None:
                rejected.append({"raw": line[:160],
                                 "reason": "research line has no progress, time or level"})
                continue
            tail = line[explicit.end():].strip(" :-|")
            tail = re.sub(r"\b(level|lvl|lv)\s*\d{1,2}\b.*$", "", tail, flags=re.I).strip()
            tail = re.sub(r"[+\-]?\d[\d,]*\s*%.*$", "", tail).strip()
            tail = re.split(r"\b\d+\s*[dhms]\b|\b\d{1,3}:\d{2}\b", tail)[0].strip(" :-|")
            name = tail if 2 <= len(tail) <= 70 else "Research project"
            attrs = []
            if percent is not None:
                attrs.append(("progress", percent, "%"))
            if seconds is not None:
                attrs.append(("remaining", seconds, "s"))
            if not attrs and level is not None:
                attrs.append(("level", float(level), ""))
            for attribute, value, unit in attrs:
                observations.append({
                    "kind": "research", "subject": name, "attribute": attribute,
                    "value": _fmt_number(value), "numeric": float(value), "unit": unit,
                    "confidence": 0.78, "evidence_class": "observed",
                    "notes": "explicit research line",
                    "data": {"raw": line[:200], "level": level, "progress_percent": percent,
                             "remaining_seconds": seconds},
                })
        elif screen == "military_production":
            name = next((u for u in units if u.lower() in low), "")
            explicit = re.search(r"\b(produce|producing|recruit|recruiting|training|queue|building)\b", low)
            if not name and explicit:
                tail = line[explicit.end():].strip(" :-|")
                tail = re.sub(r"\b\d{1,4}\s*x\b|\bx\s*\d{1,4}\b", "", tail, flags=re.I).strip()
                tail = re.sub(r"[+\-]?\d[\d,]*\s*%.*$", "", tail).strip()
                tail = re.split(r"\b\d+\s*[dhms]\b|\b\d{1,3}:\d{2}\b", tail)[0].strip(" :-|")
                if 2 <= len(tail) <= 60 and re.search(r"[A-Za-z]", tail):
                    name = tail
            if not name or not re.search(r"[A-Za-z]", name):
                continue
            if percent is None and seconds is None and count is None:
                rejected.append({"raw": line[:160],
                                 "reason": "unit production line has no count, progress or time"})
                continue
            attrs = []
            if percent is not None:
                attrs.append(("progress", percent, "%"))
            if seconds is not None:
                attrs.append(("remaining", seconds, "s"))
            if count is not None:
                attrs.append(("count", float(count), "x"))
            for attribute, value, unit in attrs:
                observations.append({
                    "kind": "unit_production_queue", "subject": name, "attribute": attribute,
                    "value": _fmt_number(value), "numeric": float(value), "unit": unit,
                    "confidence": 0.8, "evidence_class": "observed",
                    "notes": "explicit unit production queue line",
                    "data": {"raw": line[:200], "count": count,
                             "progress_percent": percent, "remaining_seconds": seconds},
                })
    return {"observations": observations, "rejected": rejected}


# --------------------------------------------------------------- stock market

def _market_resource(word: str) -> str:
    low = _norm(word).lower()
    if "rare" in low:
        return "rare"
    for identity in RESOURCES:
        if identity in low:
            return identity
    return ""


def _words_to_lines(words: list[dict], tolerance: float = 9.0) -> list[dict]:
    lines: list[dict] = []
    for word in sorted(words or [], key=lambda w: (w.get("y", 0) + w.get("h", 0) / 2,
                                                   w.get("x", 0))):
        text = _norm(word.get("text"))
        if not text:
            continue
        centre = float(word.get("y", 0)) + float(word.get("h", 0)) / 2.0
        for line in lines:
            if abs(centre - line["centre"]) <= tolerance:
                line["words"].append(word)
                line["centre"] = sum(float(w.get("y", 0)) + float(w.get("h", 0)) / 2
                                     for w in line["words"]) / len(line["words"])
                break
        else:
            lines.append({"centre": centre, "words": [word]})
    for line in lines:
        line["words"].sort(key=lambda w: float(w.get("x", 0)))
        line["text"] = " ".join(_norm(w.get("text")) for w in line["words"])
    lines.sort(key=lambda line: line["centre"])
    return lines


def _offer_columns(lines: list[dict]) -> tuple[list[dict], float | None]:
    """Find BUY/SELL resource column headers with x positions from word boxes."""
    headers: list[dict] = []
    for line in lines:
        words = line["words"]
        for index, word in enumerate(words):
            side_word = _norm(word.get("text")).upper().strip(":.,")
            if side_word not in ("BUY", "SELL"):
                continue
            # The resource word can be the next word or the same word separated.
            candidate = ""
            center = float(word.get("x", 0)) + float(word.get("w", 0)) / 2
            if index + 1 < len(words):
                candidate = _norm(words[index + 1].get("text"))
                other = words[index + 1]
                center = (float(other.get("x", 0)) + float(other.get("w", 0)) / 2
                          + float(word.get("x", 0)) + float(word.get("w", 0)) / 2) / 2
            identity = _market_resource(candidate)
            if not identity:
                identity = _market_resource(side_word)
            if identity and center >= 0:
                headers.append({"side": "buy" if side_word == "BUY" else "sell",
                                "resource": identity, "x": center, "y": line["centre"]})
    return headers, (headers[0]["y"] if headers else None)


def parse_stock_market(text: str, words: list[dict] | None = None,
                       title: str = "") -> dict:
    """Parse Stock Market offers, prices and executed/current orders.

    Offers are tied to a resource only when a BUY/SELL heading and column say so.
    Executed orders in MY TRADES do not show a readable resource name, so the
    resource stays unidentified instead of being guessed from an icon.
    """
    observations: list[dict] = []
    rejected: list[dict] = []
    reason = _unrelated_content(text or "", "stock_market", title)
    if reason:
        return {"observations": [], "rejected": [{"raw": "", "reason": reason}]}
    lines = _words_to_lines(words or [])
    header_lines: dict[float, list[dict]] = {}
    for line in lines:
        joined = line["text"]
        matches = list(_HEADER_RE.finditer(joined))
        if matches:
            line_headers = []
            for match in matches:
                side = "buy" if match.group(1).upper() == "BUY" else "sell"
                resource = _market_resource(match.group(2))
                if resource:
                    line_headers.append({"side": side, "resource": resource})
            if line_headers:
                header_lines[round(line["centre"], 1)] = line_headers
    # Column-aware offer extraction from word boxes.
    columns: list[dict] = []
    header_ys: list[float] = []
    if words:
        line_groups = _words_to_lines(words)
        for line in line_groups:
            found = []
            words_line = line["words"]
            for index, word in enumerate(words_line):
                token = _norm(word.get("text")).upper().strip(":.,")
                if token not in ("BUY", "SELL"):
                    continue
                next_text = _norm(words_line[index + 1].get("text")) if index + 1 < len(words_line) else ""
                resource = _market_resource(next_text) or _market_resource(token)
                if not resource:
                    continue
                x = float(word.get("x", 0)) + float(word.get("w", 0)) / 2
                if index + 1 < len(words_line):
                    other = words_line[index + 1]
                    x = (x + float(other.get("x", 0)) + float(other.get("w", 0)) / 2) / 2
                found.append({"side": "buy" if token == "BUY" else "sell",
                              "resource": resource, "x": x})
            if found:
                header_ys.append(line["centre"])
                columns.append({"y": line["centre"], "headers": sorted(found, key=lambda h: h["x"])})
        # For each section between header rows, assign entries to the nearest column.
        section_headers: list[dict] = []
        for line in line_groups:
            for section in columns:
                if abs(line["centre"] - section["y"]) <= 9.0:
                    section_headers = section["headers"]
                    break
            else:
                if not section_headers:
                    continue
                if any(_HEADER_RE.search(line["text"]) for _ in [line]):
                    continue
                if line["centre"] < columns[0]["y"] - 9:
                    continue
                xs = [h["x"] for h in section_headers]
                if len(xs) == 1:
                    bounds = [(-1e9, 1e9)]
                else:
                    mids = [(xs[i] + xs[i + 1]) / 2 for i in range(len(xs) - 1)]
                    bounds = [(-1e9, mids[0])] + [(mids[i], mids[i + 1])
                                                  for i in range(len(mids) - 1)] + [(mids[-1], 1e9)]
                for column, (lo, hi) in zip(section_headers, bounds):
                    column_words = [w for w in line["words"]
                                    if lo <= float(w.get("x", 0)) + float(w.get("w", 0)) / 2 <= hi]
                    if not column_words:
                        continue
                    text_part = " ".join(_norm(w.get("text")) for w in column_words)
                    if "@" not in text_part:
                        continue
                    match = _OFFER_RE.search(text_part)
                    if not match:
                        rejected.append({"raw": text_part[:160],
                                         "reason": "market offer line is not a valid amount @ price"})
                        continue
                    sign, amount_raw, price_raw = match.groups()
                    try:
                        amount = float(amount_raw.replace(",", ""))
                        price = float(price_raw)
                    except ValueError:
                        continue
                    if amount <= 0 or price <= 0:
                        rejected.append({"raw": text_part[:160],
                                         "reason": "market offer amount and price must be positive"})
                        continue
                    max_price = 1000.0 if column["resource"] == "metal" else 100.0
                    if price > max_price:
                        rejected.append({"raw": text_part[:160],
                                         "reason": f"implausible {column['resource']} price; possible "
                                                   "missing decimal, not guessed"})
                        continue
                    observations.append({
                        "kind": "market_price", "subject": column["resource"],
                        "attribute": f"{column['side']}_offer",
                        "value": _fmt_number(price), "numeric": price, "unit": "money/unit",
                        "confidence": 0.8, "evidence_class": "observed",
                        "notes": f"Stock Market {column['side']} offer; amount {_fmt_number(amount)}",
                        "data": {"side": column["side"], "amount": amount, "price": price,
                                 "raw": text_part[:160], "resource_basis": "explicit column heading"},
                    })
    # Text fallback for offers when word boxes are not available.
    if not words:
        active: list[dict] = []
        for raw_line in (text or "").splitlines():
            line = _norm(raw_line)
            if not line:
                continue
            headers = list(_HEADER_RE.finditer(line))
            if headers:
                active = [{"side": "buy" if h.group(1).upper() == "BUY" else "sell",
                           "resource": _market_resource(h.group(2))} for h in headers]
                if len(active) > 1:
                    active = [{"ambiguous": True, "count": len(active)}]
                continue
            if "@" not in line:
                continue
            matches = list(_OFFER_RE.finditer(line))
            if not matches:
                rejected.append({"raw": line[:160], "reason": "market offer line is not valid"})
                continue
            if len(active) != 1 or active[0].get("ambiguous"):
                if not active:
                    continue
                rejected.append({"raw": line[:160],
                                 "reason": "several market columns on one text line; resource mapping uncertain"})
                continue
            column = active[0]
            if len(matches) > 1:
                rejected.append({"raw": line[:160],
                                 "reason": "multiple offers on one line; split by column or read word boxes"})
                continue
            match = matches[0]
            try:
                amount = float(match.group(2).replace(",", ""))
                price = float(match.group(3))
            except ValueError:
                continue
            if amount <= 0 or price <= 0:
                rejected.append({"raw": line[:160], "reason": "offer values must be positive"})
                continue
            observations.append({
                "kind": "market_price", "subject": column["resource"],
                "attribute": f"{column['side']}_offer",
                "value": _fmt_number(price), "numeric": price, "unit": "money/unit",
                "confidence": 0.78, "evidence_class": "observed",
                "notes": f"Stock Market {column['side']} offer; amount {_fmt_number(amount)}",
                "data": {"side": column["side"], "amount": amount, "price": price,
                         "raw": line[:160], "resource_basis": "explicit section heading"},
            })
    # Current and executed orders. The resource is not shown in MY TRADES.
    seen_trades: set[tuple] = set()
    for raw_line in (text or "").splitlines():
        line = _norm(raw_line)
        if "@" not in line:
            continue
        match = _TRADE_RE.search(line)
        if not match:
            continue
        action_raw, amount_raw, price_raw, total_raw = match.groups()
        action = action_raw.lower()
        try:
            amount = float(amount_raw.replace(",", ""))
            price = float(price_raw)
        except ValueError:
            continue
        total = _number(total_raw) if total_raw else None
        if amount <= 0 or price <= 0 or (total is not None and total < 0):
            rejected.append({"raw": line[:160], "reason": "market order values invalid"})
            continue
        if total is None and "trades" not in _key(text) and "orders" not in _key(text):
            # Offer rows with +/- amounts are handled by the offer parser.
            continue
        explicit_identity = _identity_in_line(line)
        resource = explicit_identity[0][0] if len(explicit_identity) == 1 else ""
        if action in ("sold", "bought"):
            attribute = "sold" if action == "sold" else "bought"
            kind = "market_transaction"
        else:
            attribute = "buy_order" if action == "buy" else "sell_order"
            kind = "market_transaction"
        subject = resource or "stock market"
        numeric = total if total is not None else price
        key = (kind, subject, attribute, amount, price, total)
        if key in seen_trades:
            continue
        seen_trades.add(key)
        observations.append({
            "kind": kind, "subject": subject, "attribute": attribute,
            "value": _fmt_number(numeric), "numeric": float(numeric),
            "unit": "money" if total is not None else "money/unit",
            "confidence": 0.82, "evidence_class": "observed",
            "notes": (f"Stock Market {action}: {_fmt_number(amount)} units at "
                      f"{_fmt_number(price)}"
                      + (f"; total {_fmt_number(total)}" if total is not None else "")
                      + ("; resource is not shown in MY TRADES" if not resource else "")),
            "data": {"action": action, "amount": amount, "unit_price": price,
                     "total_price": total, "resource": resource or None,
                     "resource_basis": ("explicit label" if resource
                                        else "not shown; not guessed from icon"),
                     "raw": line[:160]},
        })
        if action == "bought" and total is not None:
            observations.append({
                "kind": "spending", "subject": "stock market", "attribute": "purchases",
                "value": _fmt_number(total), "numeric": float(total), "unit": "money",
                "confidence": 0.8, "evidence_class": "observed",
                "notes": ("observed executed market purchase total; not attributed to a "
                          "specific production or construction decision"),
                "data": {"amount": amount, "unit_price": price, "total_price": total,
                         "raw": line[:160]},
            })
    # Deduplicate offers per resource/side; keep the first (top-of-book) offer.
    deduped: list[dict] = []
    seen_offers: set[tuple] = set()
    for obs in observations:
        if obs["kind"] == "market_price":
            key = (obs["subject"], obs["attribute"])
            if key in seen_offers:
                continue
            seen_offers.add(key)
        deduped.append(obs)
    return {"observations": deduped, "rejected": rejected}


# ------------------------------------------------------------- province parser

def parse_province_rows(rows: list[dict]) -> dict:
    observations: list[dict] = []
    rejected: list[dict] = []
    for row in rows or []:
        name = _norm(row.get("name") or row.get("province"))
        if not name:
            rejected.append({"raw": str(row)[:120], "reason": "province row has no name"})
            continue
        confidence = float(row.get("confidence", 0.75) or 0.75)
        production = row.get("production") or []
        values: list[float] = []
        for value in production:
            number = _number(value)
            if number is not None and number >= 0:
                values.append(number)
        if values:
            if confidence < MIN_CONFIDENCE:
                rejected.append({"raw": name,
                                 "reason": "province production row confidence is below threshold"})
            else:
                observations.append({
                    "kind": "province_production", "subject": name, "attribute": "production",
                    "value": ", ".join(f"{v:g}" for v in values), "numeric": sum(values),
                    "unit": "units/hour (resource identities not shown)",
                    "confidence": min(0.85, confidence), "evidence_class": "observed",
                    "notes": ("Province Administration production numbers; the resource identity "
                              "of each number is not shown in this table and is not guessed"),
                    "data": {"values": values, "raw": row.get("raw", "")[:200],
                             "resource_identities": None},
                })
        for field, kind in (("buildings", "industrial_building"),
                            ("infrastructure", "infrastructure")):
            entries = row.get(field) or []
            if isinstance(entries, str):
                entries = [part.strip() for part in entries.split(",") if part.strip()]
            for entry in entries:
                if isinstance(entry, dict):
                    label = _norm(entry.get("name") or entry.get("building") or "")
                    level = _number(entry.get("level"))
                else:
                    label = _norm(entry)
                    level = None
                if not label:
                    continue
                observations.append({
                    "kind": kind, "subject": name, "attribute": label,
                    "value": f"{label}" + (f" L{int(level)}" if level is not None else ""),
                    "numeric": float(level) if level is not None else 1.0,
                    "unit": "level" if level is not None else "present",
                    "confidence": min(0.82, max(MIN_CONFIDENCE, confidence)),
                    "evidence_class": "observed",
                    "notes": f"province {field} row",
                    "data": {"province": name, "present": True, "level": level},
                })
        queue = row.get("construction") or row.get("build_queue") or []
        for index, entry in enumerate(queue if isinstance(queue, list) else []):
            if not isinstance(entry, dict):
                continue
            project = _norm(entry.get("name") or entry.get("project") or entry.get("building"))
            if not project:
                continue
            percent = _number(entry.get("progress_percent") or entry.get("progress"))
            seconds = _number(entry.get("remaining_seconds") or entry.get("time_seconds"))
            if percent is not None:
                observations.append({
                    "kind": "construction_queue", "subject": project, "attribute": "progress",
                    "value": _fmt_number(percent), "numeric": percent, "unit": "%",
                    "confidence": 0.78, "evidence_class": "observed",
                    "notes": "province construction queue row",
                    "data": {"province": name, "queue_position": index,
                             "remaining_seconds": seconds, "raw": str(entry)[:160]},
                })
            if seconds is not None:
                observations.append({
                    "kind": "construction_queue", "subject": project, "attribute": "remaining",
                    "value": _fmt_number(seconds), "numeric": seconds, "unit": "s",
                    "confidence": 0.78, "evidence_class": "observed",
                    "notes": "province construction queue row",
                    "data": {"province": name, "queue_position": index,
                             "progress_percent": percent},
                })
    return {"observations": observations, "rejected": rejected}


# ----------------------------------------------------------------- map parser

def parse_map_top_bar(visual: dict, screen: str = "strategic_map") -> dict:
    """Read top-bar slots with verified resource identities on a map screen."""
    observations: list[dict] = []
    rejected: list[dict] = []
    if screen != "strategic_map":
        return {"observations": [], "rejected": [{
            "slot": "all", "raw": "",
            "reason": f"top bar ignored on '{screen}' screen; it may show costs, not resources"}]}
    top = (visual or {}).get("top_bar") or {}
    slots = top.get("slots") or []
    if not slots:
        rejected.append({"slot": "layout", "raw": "",
                         "reason": "no validated top-bar slots in this map read"})
    for slot in slots:
        key = str(slot.get("slot") or "")
        identity = TOP_BAR_LAYOUT.get(key)
        if identity is None:
            resource_name = slot.get("resource_name")
            if key == "gold" or resource_name == "gold":
                identity = "gold"
            else:
                rejected.append({"slot": key, "raw": str(slot.get("raw") or ""),
                                 "reason": "resource identity is not verified for this slot"})
                continue
        stock = _number(slot.get("stockpile"))
        confidence = float(slot.get("confidence", 0.0) or 0.0)
        if stock is None or stock < 0:
            rejected.append({"slot": key, "raw": str(slot.get("raw") or ""),
                             "reason": "stockpile value is missing or invalid"})
            continue
        if confidence < MIN_CONFIDENCE:
            rejected.append({"slot": key, "raw": str(slot.get("raw") or ""),
                             "reason": f"confidence {confidence:.2f} below {MIN_CONFIDENCE:.2f}"})
            continue
        if not _norm(slot.get("raw")):
            rejected.append({"slot": key, "raw": "",
                             "reason": "empty OCR text rejected"})
            continue
        data = {
            "slot": key, "raw": slot.get("raw"), "box": slot.get("box"),
            "identity_basis": TOP_BAR_IDENTITY_BASIS,
            "capacity": slot.get("capacity"), "production_per_hour": slot.get("production"),
            "production_raw": slot.get("production_raw"),
        }
        observations.append({
            "kind": "resource_stockpile", "subject": identity, "attribute": "stockpile",
            "value": _fmt_number(stock), "numeric": float(stock), "unit": "",
            "confidence": min(0.9, max(MIN_CONFIDENCE, confidence)),
            "evidence_class": "observed",
            "notes": ("verified resource identity from fixed top-bar layout; "
                      "value read from the map top bar"),
            "data": dict(data),
        })
        capacity = _number(slot.get("capacity"))
        if capacity is not None and capacity > 0:
            observations.append({
                "kind": "resource_stockpile", "subject": identity, "attribute": "capacity",
                "value": _fmt_number(capacity), "numeric": float(capacity), "unit": "",
                "confidence": min(0.9, max(MIN_CONFIDENCE, confidence)),
                "evidence_class": "observed",
                "notes": "capacity shown after '/'; not a stockpile",
                "data": dict(data),
            })
        if key != "gold":
            production = _number(slot.get("production"))
            if production is not None:
                if production < 0:
                    rejected.append({"slot": key, "raw": str(slot.get("production_raw") or ""),
                                     "reason": "negative top-bar production rejected"})
                else:
                    observations.append({
                        "kind": "resource_production", "subject": identity,
                        "attribute": "per_hour", "value": _fmt_number(production),
                        "numeric": float(production), "unit": "/h",
                        "confidence": min(0.9, max(MIN_CONFIDENCE, confidence)),
                        "evidence_class": "observed",
                        "notes": ("verified resource identity from fixed top-bar layout; "
                                  "hourly production indicator"),
                        "data": dict(data),
                    })
            elif slot.get("production_raw"):
                rejected.append({"slot": key, "raw": str(slot.get("production_raw") or ""),
                                 "reason": "production indicator is not a valid value",
                                 "field": "production"})
    return {"observations": observations, "rejected": rejected}


# ------------------------------------------------------------------- storage

def _same_value(numeric_a, value_a, numeric_b, value_b) -> bool:
    if numeric_a is not None and numeric_b is not None:
        return abs(float(numeric_a) - float(numeric_b)) <= 1e-6 * max(
            1.0, abs(float(numeric_a)), abs(float(numeric_b)))
    return _norm(value_a) == _norm(value_b)


def _metric_status(row: dict, now: datetime) -> str:
    if row.get("confirmed"):
        return "confirmed"
    if row.get("stale"):
        return "outdated"
    age = _age_hours(row.get("last_observed_at"), now)
    if age is None or age > STALE_HOURS:
        return "outdated"
    return row.get("status") or "provisional"


def _record_history(conn, campaign_id: int, metric_id: int, observed_at: str, obs: dict,
                    previous_value=None, previous_numeric=None, confirmed: int = 0) -> None:
    numeric = obs.get("numeric")
    delta = None
    if numeric is not None and previous_numeric is not None:
        delta = float(numeric) - float(previous_numeric)
    conn.execute(
        "INSERT INTO econ_history (campaign_id, metric_id, observed_at, kind, subject, attribute, "
        "value, numeric, unit, previous_value, previous_numeric, delta, confidence, "
        "evidence_class, confirmed, source, screen, notes, data) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (campaign_id, metric_id, observed_at, obs.get("kind"), obs.get("subject"),
         obs.get("attribute") or "", obs.get("value"),
         float(numeric) if numeric is not None else None, obs.get("unit") or "",
         previous_value, float(previous_numeric) if previous_numeric is not None else None,
         delta, float(obs.get("confidence", 0.5) or 0.5),
         obs.get("evidence_class") or "observed", int(confirmed),
         obs.get("source") or obs.get("_source") or "", obs.get("screen") or "",
         obs.get("notes") or "", _json(obs.get("data") or {})))


def _disruption(conn, campaign_id: int, observed_at: str, kind: str, subject: str,
                detail: str, severity: str, source: str = "", screen: str = "",
                data: dict | None = None, basis: str = "observed") -> None:
    recent = conn.execute(
        "SELECT id FROM econ_disruption WHERE campaign_id = ? AND kind = ? AND subject = ? "
        "AND detail = ? AND detected_at >= ? ORDER BY id DESC LIMIT 1",
        (campaign_id, kind, subject, detail,
         (datetime.now(timezone.utc).replace(microsecond=0)
          .isoformat())[:10])).fetchone()
    if recent:
        return
    conn.execute(
        "INSERT INTO econ_disruption (campaign_id, detected_at, kind, subject, detail, severity, "
        "basis, evidence_class, status, source, screen, data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (campaign_id, observed_at, kind, subject, detail, severity, basis, basis, "open",
         source, screen, _json(data or {})))


def observe(campaign_id: int, observations: list[dict], observed_at: str | None = None,
            source: str = "", screen: str = "", path=None, provenance: dict | None = None) -> dict:
    """Store economic observations with history and protected confirmed values."""
    stamp = observed_at or _now()
    counts = {"added": 0, "updated": 0, "unchanged": 0, "conflicts": 0, "rejected": 0,
              "history_added": 0, "disruptions": 0, "accepted": 0, "confirmed": 0}
    rejected: list[dict] = []
    accepted: list[dict] = []
    for raw in observations or []:
        obs = dict(raw)
        kind = _norm(obs.get("kind"))
        subject = _norm(obs.get("subject"))
        attribute = _norm(obs.get("attribute")) or "value"
        if not kind or not subject:
            rejected.append({"raw": str(raw)[:120], "reason": "missing kind or subject"})
            continue
        if kind in ("resource_stockpile", "resource_production", "resource_consumption") \
                and subject not in IDENTITIES:
            rejected.append({"raw": f"{kind}:{subject}",
                             "reason": "resource identity is not verified"})
            continue
        if kind == "resource_stockpile" and subject == "gold" \
                and obs.get("attribute") not in ("stockpile", "capacity"):
            rejected.append({"raw": str(raw)[:120], "reason": "invalid gold attribute"})
            continue
        confidence = float(obs.get("confidence", 0.5) or 0.0)
        if not obs.get("confirmed") and confidence < MIN_CONFIDENCE:
            rejected.append({"raw": f"{kind}:{subject}:{attribute}",
                             "reason": f"confidence {confidence:.2f} below {MIN_CONFIDENCE:.2f}"})
            continue
        numeric = obs.get("numeric")
        if numeric is not None:
            try:
                numeric = float(numeric)
            except (TypeError, ValueError):
                rejected.append({"raw": str(raw)[:120], "reason": "numeric value is not a number"})
                continue
            if not math.isfinite(numeric):
                rejected.append({"raw": str(raw)[:120], "reason": "non-finite numeric value"})
                continue
        if obs.get("value") in (None, ""):
            obs["value"] = _fmt_number(numeric)
        obs["kind"], obs["subject"], obs["attribute"] = kind, subject, attribute
        obs["numeric"] = numeric
        obs["confidence"] = confidence
        obs["source"] = obs.get("source") or source
        obs["screen"] = obs.get("screen") or screen
        accepted.append(obs)
    counts["accepted"] = len(accepted)
    counts["rejected"] = len(rejected)
    with db.connect(path) as conn:
        for obs in accepted:
            kind, subject, attribute = obs["kind"], obs["subject"], obs["attribute"]
            row = conn.execute(
                "SELECT * FROM econ_metric WHERE campaign_id = ? AND kind = ? AND subject = ? "
                "AND attribute = ?", (int(campaign_id), kind, subject, attribute)).fetchone()
            incoming_confirmed = int(bool(obs.get("confirmed")))
            incoming_manual = (obs.get("evidence_class") or "observed") == "manual"
            if row is not None and (row["confirmed"] or (row["evidence_class"] or "") == "manual"):
                if _same_value(row["numeric"], row["value"], obs["numeric"], obs["value"]) \
                        and not incoming_confirmed:
                    conn.execute(
                        "UPDATE econ_metric SET last_observed_at = ?, confidence = MAX(confidence, ?), "
                        "source = ?, screen = ?, updated_at = ? WHERE id = ?",
                        (stamp, obs["confidence"], obs["source"], obs["screen"], stamp, row["id"]))
                    counts["unchanged"] += 1
                    continue
                if not incoming_confirmed:
                    payload = {"kind": kind, "subject": subject, "attribute": attribute,
                               "value": obs["value"], "numeric": obs["numeric"],
                               "confidence": obs["confidence"], "source": obs["source"],
                               "screen": obs["screen"], "data": obs.get("data") or {}}
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO econ_conflict (campaign_id, metric_id, kind, subject, "
                        "attribute, confirmed_value, new_value, confidence, source, screen, payload, "
                        "status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,'open',?)",
                        (int(campaign_id), row["id"], kind, subject, attribute, row["value"],
                         obs["value"], obs["confidence"], obs["source"], obs["screen"],
                         _json(payload), stamp))
                    if cur.rowcount:
                        counts["conflicts"] += 1
                    continue
                # Player-confirmed manual correction may replace a protected value.
                previous_value, previous_numeric = row["value"], row["numeric"]
                conn.execute(
                    "UPDATE econ_metric SET value = ?, numeric = ?, unit = ?, confidence = ?, "
                    "evidence_class = 'manual', confirmed = 1, status = 'confirmed', stale = 0, "
                    "last_observed_at = ?, source = ?, screen = ?, notes = ?, data = ?, "
                    "updated_at = ? WHERE id = ?",
                    (obs["value"], obs["numeric"], obs.get("unit") or "", obs["confidence"],
                     stamp, obs["source"], obs["screen"], obs.get("notes") or "",
                     _json(obs.get("data") or {}), stamp, row["id"]))
                _record_history(conn, campaign_id, row["id"], stamp, obs,
                                previous_value, previous_numeric, 1)
                conn.execute(
                    "UPDATE econ_conflict SET status = 'resolved', resolution = 'manual correction', "
                    "resolved_value = ?, resolved_at = ? WHERE campaign_id = ? AND metric_id = ? "
                    "AND status = 'open'", (obs["value"], stamp, int(campaign_id), row["id"]))
                counts["history_added"] += 1
                counts["updated"] += 1
                counts["confirmed"] += 1
                _after_metric_change(conn, campaign_id, stamp, obs, row, previous_numeric)
                continue
            if row is None:
                status = "confirmed" if (incoming_confirmed or incoming_manual) else "provisional"
                evidence_class = "manual" if incoming_manual else (obs.get("evidence_class") or "observed")
                cur = conn.execute(
                    "INSERT INTO econ_metric (campaign_id, kind, subject, attribute, value, numeric, "
                    "unit, confidence, evidence_class, confirmed, status, stale, first_seen_at, "
                    "last_observed_at, source, screen, notes, data, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?)",
                    (int(campaign_id), kind, subject, attribute, obs["value"], obs["numeric"],
                     obs.get("unit") or "", obs["confidence"], evidence_class,
                     int(bool(incoming_confirmed or incoming_manual)), status, stamp, stamp,
                     obs["source"], obs["screen"], obs.get("notes") or "",
                     _json(obs.get("data") or {}), stamp, stamp))
                metric_id = int(cur.lastrowid)
                _record_history(conn, campaign_id, metric_id, stamp, obs,
                                None, None, int(bool(incoming_confirmed or incoming_manual)))
                counts["added"] += 1
                counts["history_added"] += 1
                if incoming_confirmed or incoming_manual:
                    counts["confirmed"] += 1
                _after_metric_change(conn, campaign_id, stamp, obs, None, None)
                continue
            # Existing provisional / observed metric.
            if _same_value(row["numeric"], row["value"], obs["numeric"], obs["value"]):
                if incoming_confirmed or incoming_manual:
                    # Confirming a value that already matches still makes it
                    # player-confirmed and protects it from later wrong OCR.
                    conn.execute(
                        "UPDATE econ_metric SET last_observed_at = ?, confidence = ?, "
                        "evidence_class = ?, confirmed = 1, status = 'confirmed', stale = 0, "
                        "source = ?, screen = ?, notes = ?, data = ?, updated_at = ? WHERE id = ?",
                        (stamp, obs["confidence"],
                         "manual" if incoming_manual else (obs.get("evidence_class") or "observed"),
                         obs["source"], obs["screen"], obs.get("notes") or row["notes"] or "",
                         _json(obs.get("data") or _loads(row["data"], {})),
                         stamp, row["id"]))
                    _record_history(conn, campaign_id, row["id"], stamp, obs,
                                    row["value"], row["numeric"], 1)
                    conn.execute(
                        "UPDATE econ_conflict SET status = 'resolved', resolution = 'manual correction', "
                        "resolved_value = ?, resolved_at = ? WHERE campaign_id = ? AND metric_id = ? "
                        "AND status = 'open'", (obs["value"], stamp, int(campaign_id), row["id"]))
                    counts["confirmed"] += 1
                    counts["history_added"] += 1
                    continue
                conn.execute(
                    "UPDATE econ_metric SET last_observed_at = ?, confidence = MAX(confidence, ?), "
                    "source = ?, screen = ?, stale = 0, updated_at = ? WHERE id = ?",
                    (stamp, obs["confidence"], obs["source"], obs["screen"], stamp, row["id"]))
                counts["unchanged"] += 1
                if kind in ("construction_queue", "research", "unit_production_queue",
                            "market_price") and attribute == "progress":
                    age = _age_hours(row["last_observed_at"], _parse_time(stamp))
                    value = _number(row["numeric"])
                    if age is not None and age >= 6 and value is not None and value < 100:
                        _disruption(conn, campaign_id, stamp, "queue_stall", subject,
                                    f"{subject} progress stayed at {_fmt_number(value)}% for "
                                    f"{age:.1f} h", "Medium", obs["source"], obs["screen"],
                                    {"progress_percent": value, "age_hours": round(age, 2)})
                        counts["disruptions"] += 1
                continue
            previous_value, previous_numeric = row["value"], row["numeric"]
            confidence = max(float(row["confidence"] or 0.0), obs["confidence"]) \
                if not incoming_manual else obs["confidence"]
            status = "confirmed" if (incoming_confirmed or incoming_manual) else "provisional"
            evidence_class = "manual" if incoming_manual else (obs.get("evidence_class") or "observed")
            conn.execute(
                "UPDATE econ_metric SET value = ?, numeric = ?, unit = ?, confidence = ?, "
                "evidence_class = ?, confirmed = ?, status = ?, stale = 0, last_observed_at = ?, "
                "source = ?, screen = ?, notes = ?, data = ?, updated_at = ? WHERE id = ?",
                (obs["value"], obs["numeric"], obs.get("unit") or "", confidence, evidence_class,
                 int(bool(incoming_confirmed or incoming_manual)), status, stamp, obs["source"],
                 obs["screen"], obs.get("notes") or "", _json(obs.get("data") or {}), stamp,
                 row["id"]))
            _record_history(conn, campaign_id, row["id"], stamp, obs,
                            previous_value, previous_numeric,
                            int(bool(incoming_confirmed or incoming_manual)))
            if incoming_confirmed or incoming_manual:
                conn.execute(
                    "UPDATE econ_conflict SET status = 'resolved', resolution = 'manual correction', "
                    "resolved_value = ?, resolved_at = ? WHERE campaign_id = ? AND metric_id = ? "
                    "AND status = 'open'", (obs["value"], stamp, int(campaign_id), row["id"]))
            counts["updated"] += 1
            counts["history_added"] += 1
            if incoming_confirmed or incoming_manual:
                counts["confirmed"] += 1
            _after_metric_change(conn, campaign_id, stamp, obs, row, previous_numeric)
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (stamp, int(campaign_id)))
    return {"counts": counts, "rejected": rejected, **counts}


def _after_metric_change(conn, campaign_id: int, stamp: str, obs: dict, previous_row,
                         previous_numeric) -> None:
    kind = obs["kind"]
    subject = obs["subject"]
    numeric = obs.get("numeric")
    label = _caption(subject)
    if numeric is None:
        return
    if kind == "resource_stockpile" and obs.get("attribute") == "stockpile":
        if numeric <= 0:
            _disruption(conn, campaign_id, stamp, "shortage", subject,
                        f"{label} stockpile is zero (observed).", "High",
                        obs.get("source") or "", obs.get("screen") or "",
                        {"value": numeric})
        elif previous_numeric is not None and float(previous_numeric) > 0 and numeric < float(previous_numeric):
            drop = float(previous_numeric) - numeric
            pct = 100.0 * drop / float(previous_numeric)
            if pct >= 10.0:
                _disruption(conn, campaign_id, stamp, "stockpile_drop", subject,
                            f"{label} stockpile fell from {_fmt_number(previous_numeric)} to "
                            f"{_fmt_number(numeric)} ({pct:.0f}%). Cause not attributed without evidence.",
                            "Medium" if pct >= 25 else "Low",
                            obs.get("source") or "", obs.get("screen") or "",
                            {"previous": previous_numeric, "value": numeric, "percent": round(pct, 1)})
    elif kind == "resource_production" and previous_numeric is not None:
        if float(previous_numeric) > 0 and numeric < float(previous_numeric) * 0.8:
            pct = 100.0 * (float(previous_numeric) - numeric) / float(previous_numeric)
            _disruption(conn, campaign_id, stamp, "production_drop", subject,
                        f"{label} production fell from {_fmt_number(previous_numeric)}/h to "
                        f"{_fmt_number(numeric)}/h ({pct:.0f}%).",
                        "Medium", obs.get("source") or "", obs.get("screen") or "",
                        {"previous": previous_numeric, "value": numeric, "percent": round(pct, 1)})
    elif kind == "resource_consumption" and previous_numeric is not None:
        if float(previous_numeric) > 0 and numeric > float(previous_numeric) * 1.5:
            pct = 100.0 * (numeric - float(previous_numeric)) / float(previous_numeric)
            _disruption(conn, campaign_id, stamp, "consumption_spike", subject,
                        f"{label} consumption rose from {_fmt_number(previous_numeric)}/h to "
                        f"{_fmt_number(numeric)}/h ({pct:.0f}%).",
                        "Medium", obs.get("source") or "", obs.get("screen") or "",
                        {"previous": previous_numeric, "value": numeric, "percent": round(pct, 1)})
    elif kind == "market_price" and previous_numeric is not None and float(previous_numeric) > 0:
        move = 100.0 * (numeric - float(previous_numeric)) / float(previous_numeric)
        if abs(move) >= 20.0:
            _disruption(conn, campaign_id, stamp, "market_move", f"{subject}:{obs.get('attribute')}",
                        f"{label} market price moved from {_fmt_number(previous_numeric)} to "
                        f"{_fmt_number(numeric)} ({move:+.0f}%).",
                        "Low", obs.get("source") or "", obs.get("screen") or "",
                        {"previous": previous_numeric, "value": numeric, "percent": round(move, 1)})


def confirm_metric(campaign_id: int, kind: str, subject: str, attribute: str, value,
                   numeric=None, unit: str = "", note: str = "", path=None,
                   observed_at: str | None = None) -> dict:
    """Player-confirmed manual correction. Automatic OCR cannot overwrite it."""
    if numeric is None:
        numeric = _number(value)
    if numeric is None and kind in (
            "resource_stockpile", "resource_production", "resource_consumption",
            "province_production", "construction_queue", "research",
            "unit_production_queue", "market_price", "market_transaction", "spending",
            "industrial_building", "infrastructure", "capacity"):
        raise ValueError("A numeric value is required for this economic field.")
    obs = {
        "kind": _norm(kind), "subject": _norm(subject), "attribute": _norm(attribute) or "value",
        "value": _norm(value) if value not in (None, "") else _fmt_number(numeric),
        "numeric": numeric, "unit": unit or "", "confidence": 1.0,
        "evidence_class": "manual", "confirmed": 1, "notes": note or "player-confirmed correction",
        "data": {"manual": True, "identity_basis": "player-confirmed"},
    }
    result = observe(campaign_id, [obs], observed_at=observed_at, source="manual",
                     screen="manual", path=path)
    if result.get("rejected"):
        raise ValueError(result["rejected"][0].get("reason") or "Correction rejected.")
    with db.connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM econ_metric WHERE campaign_id = ? AND kind = ? AND subject = ? "
            "AND attribute = ?", (int(campaign_id), obs["kind"], obs["subject"],
                                  obs["attribute"])).fetchone()
    return _metric_from_row(row) if row is not None else {}


def _metric_from_row(row, now: datetime | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    item = dict(row)
    item["data"] = _loads(item.get("data"), {})
    item["age_hours"] = _age_hours(item.get("last_observed_at"), moment)
    item["freshness"] = ("current" if item["age_hours"] is not None
                         and item["age_hours"] <= STALE_HOURS else "outdated")
    item["status"] = _metric_status(item, moment)
    item["display_status"] = ("confirmed" if item.get("confirmed")
                              else ("outdated" if item["freshness"] == "outdated"
                                    else "provisional"))
    label = _caption(item.get("subject"))
    item["subject_label"] = label
    item["kind_label"] = (item.get("kind") or "").replace("_", " ").capitalize()
    return item


def metrics(campaign_id: int, path=None, now: datetime | None = None,
            include_stale: bool = True) -> list[dict]:
    moment = now or datetime.now(timezone.utc)
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM econ_metric WHERE campaign_id = ? ORDER BY kind, subject, attribute",
            (int(campaign_id),)).fetchall()
    items = [_metric_from_row(row, moment) for row in rows]
    if not include_stale:
        items = [item for item in items if item["freshness"] == "current"]
    return items


def metric(campaign_id: int, kind: str, subject: str, attribute: str = "",
           path=None) -> dict | None:
    with db.connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM econ_metric WHERE campaign_id = ? AND kind = ? AND subject = ? "
            "AND attribute = ?", (int(campaign_id), kind, subject, attribute)).fetchone()
    return _metric_from_row(row) if row is not None else None


def history(campaign_id: int, path=None, kind: str | None = None,
            subject: str | None = None, attribute: str | None = None,
            limit: int = 500) -> list[dict]:
    sql = "SELECT * FROM econ_history WHERE campaign_id = ?"
    args: list = [int(campaign_id)]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    if subject:
        sql += " AND subject = ?"
        args.append(subject)
    if attribute:
        sql += " AND attribute = ?"
        args.append(attribute)
    sql += " ORDER BY id ASC LIMIT ?"
    args.append(int(limit))
    with db.connect(path) as conn:
        rows = conn.execute(sql, args).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["data"] = _loads(item.get("data"), {})
        out.append(item)
    return out


def conflicts(campaign_id: int, path=None, open_only: bool = True) -> list[dict]:
    sql = "SELECT * FROM econ_conflict WHERE campaign_id = ?"
    if open_only:
        sql += " AND status = 'open'"
    sql += " ORDER BY id DESC"
    with db.connect(path) as conn:
        rows = conn.execute(sql, (int(campaign_id),)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["payload"] = _loads(item.get("payload"), {})
        out.append(item)
    return out


def disruptions(campaign_id: int, path=None, limit: int = 80) -> list[dict]:
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM econ_disruption WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
            (int(campaign_id), int(limit))).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["data"] = _loads(item.get("data"), {})
        out.append(item)
    return out


# ------------------------------------------------------- live ingestion helpers

def observe_map(campaign_id: int, visual: dict, screen: str = "strategic_map",
                observed_at: str | None = None, source: str = "",
                path=None, provenance: dict | None = None) -> dict:
    parsed = parse_map_top_bar(visual, screen=screen)
    result = observe(campaign_id, parsed["observations"], observed_at=observed_at,
                     source=source, screen=screen, path=path, provenance=provenance)
    result["rejected"] = (result.get("rejected") or []) + parsed["rejected"]
    result["rejected_count"] = len(result["rejected"])
    result["slots"] = len((visual or {}).get("top_bar", {}).get("slots", []) or [])
    return result


def _known_names(campaign_id: int, path=None) -> tuple[list[str], list[str]]:
    buildings: list[str] = []
    units: list[str] = []
    try:
        with db.connect(path) as conn:
            buildings = [row["name"] for row in conn.execute(
                "SELECT DISTINCT name FROM building ORDER BY name").fetchall()]
            units = [row["generic_name"] for row in conn.execute(
                "SELECT DISTINCT generic_name FROM unit ORDER BY generic_name").fetchall()]
    except Exception:                         # noqa: BLE001 - names are optional
        pass
    return buildings, units


def observe_item(campaign_id: int, item: dict, observed_at: str | None = None,
                 source: str = "", screen: str = "", path=None,
                 provenance: dict | None = None) -> dict:
    """Ingest one panel-first OCR item through the economic parsers."""
    screen_name = screen or item.get("screen") or "unknown"
    source = source or item.get("path") or ""
    if screen_name not in ECONOMIC_SCREENS:
        return {"added": 0, "updated": 0, "unchanged": 0, "conflicts": 0, "rejected": 1,
                "history_added": 0, "disruptions": 0, "accepted": 0, "confirmed": 0,
                "rejected_details": [{"reason": f"screen '{screen_name}' is not economic"}]}
    title = (item.get("panel") or {}).get("title") or item.get("label") or ""
    text = item.get("text") or ""
    observations: list[dict] = []
    rejected: list[dict] = []
    if screen_name == "stock_market":
        parsed = parse_stock_market(text, item.get("panel_words") or None, title=title)
        observations += parsed["observations"]
        rejected += parsed["rejected"]
    elif screen_name in ("resource_overview", "construction", "research",
                         "military_production"):
        buildings, units = _known_names(campaign_id, path)
        parsed = parse_economics_text(text, screen=screen_name, title=title)
        observations += parsed["observations"]
        rejected += parsed["rejected"]
        queues = parse_queue_text(text, screen=screen_name, known_buildings=buildings,
                                  known_units=units, title=title)
        observations += queues["observations"]
        rejected += queues["rejected"]
    if screen_name == "province_admin" and item.get("province_rows"):
        parsed = parse_province_rows(item.get("province_rows") or [])
        observations += parsed["observations"]
        rejected += parsed["rejected"]
    # Eliminate duplicate identities within one frame (keep first).
    unique: list[dict] = []
    seen = set()
    for obs in observations:
        key = (obs.get("kind"), obs.get("subject"), obs.get("attribute"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(obs)
    result = observe(campaign_id, unique, observed_at=observed_at, source=source,
                     screen=screen_name, path=path, provenance=provenance)
    result["rejected"] = (result.get("rejected") or []) + rejected
    result["rejected_count"] = len(result["rejected"])
    return result


def observe_text(campaign_id: int, text: str, screen: str, title: str = "",
                 source: str = "", observed_at: str | None = None, path=None,
                 words: list[dict] | None = None) -> dict:
    """Convenience entry for text-only reads (tests and evaluation)."""
    return observe_item(campaign_id, {
        "screen": screen, "text": text, "panel": {"title": title},
        "panel_words": words or [], "path": source,
    }, observed_at=observed_at, source=source, screen=screen, path=path)


# ------------------------------------------------------------- state & forecast

def resource_state(campaign_id: int, path=None, now: datetime | None = None,
                   metric_rows: list[dict] | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    rows = metric_rows if metric_rows is not None else metrics(campaign_id, path=path, now=moment)
    by_key = {(item["kind"], item["subject"], item["attribute"]): item for item in rows}
    identities: dict[str, dict] = {}
    missing_all: list[str] = []
    for identity in TRACKED:
        stock_row = by_key.get(("resource_stockpile", identity, "stockpile"))
        capacity_row = by_key.get(("resource_stockpile", identity, "capacity"))
        production_row = by_key.get(("resource_production", identity, "per_hour"))
        consumption_row = by_key.get(("resource_consumption", identity, "per_hour"))
        stock = stock_row.get("numeric") if stock_row else None
        production = production_row.get("numeric") if production_row else None
        consumption = consumption_row.get("numeric") if consumption_row else None
        missing = []
        if stock is None:
            missing.append("stockpile")
        if production is None:
            missing.append("production per hour")
        if consumption is None:
            missing.append("consumption per hour")
        if identity == "manpower" and (capacity_row is None or capacity_row.get("numeric") is None):
            missing.append("manpower capacity")
        rows_for_identity = [row for row in (stock_row, capacity_row, production_row,
                                             consumption_row) if row is not None]
        fresh_rows = [row for row in rows_for_identity if row.get("freshness") == "current"]
        if not rows_for_identity:
            freshness = "missing"
        elif fresh_rows:
            freshness = "current"
        else:
            freshness = "outdated"
        confidence = min((float(row.get("confidence") or 0.0) for row in rows_for_identity),
                         default=0.0)
        observed_at = max((row.get("last_observed_at") or "" for row in rows_for_identity),
                          default="") or None
        statuses = {row.get("display_status") for row in rows_for_identity}
        identities[identity] = {
            "identity": identity, "label": IDENTITY_LABELS[identity],
            "stockpile": stock, "capacity": capacity_row.get("numeric") if capacity_row else None,
            "production": production, "consumption": consumption,
            "net": (production - consumption) if production is not None and consumption is not None
            else (production if production is not None else
                  (-consumption if consumption is not None else None)),
            "net_basis": ("production minus consumption"
                          if production is not None and consumption is not None
                          else ("production only; consumption not observed"
                                if production is not None else
                                ("consumption only; production not observed"
                                 if consumption is not None else ""))),
            "stockpile_status": stock_row.get("display_status") if stock_row else "missing",
            "production_status": production_row.get("display_status") if production_row else "missing",
            "consumption_status": consumption_row.get("display_status") if consumption_row else "missing",
            "confidence": round(confidence, 3), "freshness": freshness,
            "last_observed_at": observed_at,
            "confirmed": "confirmed" in statuses,
            "provisional": bool(statuses & {"provisional"}),
            "outdated": freshness == "outdated" or "outdated" in statuses,
            "missing": missing, "basis": "observed",
            "stockpile_data": stock_row.get("data") if stock_row else {},
            "production_data": production_row.get("data") if production_row else {},
        }
        if missing:
            missing_all.append(identity)
    return {
        "identities": identities, "missing": missing_all,
        "observed_count": sum(1 for item in identities.values() if item["freshness"] != "missing"),
        "fresh_count": sum(1 for item in identities.values() if item["freshness"] == "current"),
        "confirmed_count": sum(1 for item in identities.values() if item["confirmed"]),
        "basis": "observed campaign economic records with explicit freshness",
    }


def forecast(campaign_id: int, path=None, now: datetime | None = None,
             state: dict | None = None, resource_rows: dict | None = None,
             disruptions_list: list[dict] | None = None,
             metric_rows: list[dict] | None = None) -> dict:
    """Lightweight linear projections based only on observed values."""
    moment = now or datetime.now(timezone.utc)
    rows = metric_rows if metric_rows is not None else metrics(campaign_id, path=path, now=moment)
    rstate = state or resource_state(campaign_id, path=path, now=moment, metric_rows=rows)
    projections: dict[str, dict] = {}
    bottlenecks: list[dict] = []
    sustainable: dict[str, dict] = {}
    for identity, data in rstate["identities"].items():
        stock = data.get("stockpile")
        production = data.get("production")
        consumption = data.get("consumption")
        assumptions: list[str] = []
        if production is not None and consumption is not None:
            net = production - consumption
        elif production is not None:
            net = production
            assumptions.append("consumption per hour not observed; projection uses production only")
        elif consumption is not None:
            net = -consumption
            assumptions.append("production per hour not observed; projection uses consumption only")
        else:
            net = None
        availability: dict[str, dict] = {}
        if stock is not None and net is not None:
            for hours in (1, 6, 24):
                availability[str(hours)] = {
                    "hours": hours, "value": stock + net * hours,
                    "basis": "projection",
                    "assumption": "; ".join(assumptions) or "linear trend from observed values",
                }
        shortage_hours = None
        shortage_at = None
        if stock is not None and net is not None and net < 0:
            shortage_hours = max(0.0, float(stock)) / abs(net)
            try:
                stamp = (_parse_time(data.get("last_observed_at"))
                         or moment) + timedelta(hours=shortage_hours)
                shortage_at = stamp.replace(microsecond=0).isoformat()
            except Exception:                 # noqa: BLE001
                shortage_at = None
        reserve_needed = None
        reserve_shortfall = None
        if consumption is not None:
            reserve_needed = consumption * EMERGENCY_HOURS
            if stock is not None:
                reserve_shortfall = max(0.0, reserve_needed - stock)
        elif production is not None and stock is not None:
            reserve_needed = None
        confidence = float(data.get("confidence") or 0.0)
        if not data.get("freshness") == "current":
            confidence = max(0.0, confidence - 0.15)
        if assumptions:
            confidence = max(0.0, confidence - 0.1)
        known_inputs = sum(1 for value in (stock, production, consumption) if value is not None)
        projection = {
            "identity": identity, "label": data["label"],
            "basis": "projection",
            "stockpile": stock, "production": production, "consumption": consumption,
            "net": net, "net_assumptions": assumptions,
            "available_at": availability,
            "time_to_shortage_hours": (round(shortage_hours, 2)
                                       if shortage_hours is not None else None),
            "shortage_at": shortage_at,
            "reserve_needed_24h": (round(reserve_needed, 2)
                                   if reserve_needed is not None else None),
            "reserve_shortfall": (round(reserve_shortfall, 2)
                                  if reserve_shortfall is not None else None),
            "confidence": round(min(1.0, max(0.0, confidence)), 3),
            "known_inputs": known_inputs,
            "observed_inputs": {
                "stockpile": stock, "production_per_hour": production,
                "consumption_per_hour": consumption,
                "freshness": data.get("freshness"),
                "last_observed_at": data.get("last_observed_at"),
                "stockpile_status": data.get("stockpile_status"),
                "production_status": data.get("production_status"),
                "consumption_status": data.get("consumption_status"),
            },
            "missing": list(data.get("missing") or []),
            "note": ("Projection from observed values; not a confirmed future value. "
                     "Linear estimate only."),
        }
        projections[identity] = projection
        if stock is not None and stock <= 0:
            bottlenecks.append({
                "identity": identity, "label": data["label"], "severity": "High",
                "basis": "observed",
                "title": f"{data['label']} stockpile is zero (observed)",
                "detail": "The latest observed stockpile is zero.",
                "time_to_shortage_hours": 0.0,
            })
        elif shortage_hours is not None:
            severity = ("High" if shortage_hours <= 12 else
                        "Medium" if shortage_hours <= 48 else "Low")
            if shortage_hours <= 72:
                bottlenecks.append({
                    "identity": identity, "label": data["label"], "severity": severity,
                    "basis": "projection",
                    "title": (f"Projected {data['label']} shortage in "
                              f"{shortage_hours:.1f} h"),
                    "detail": (f"Stockpile {_fmt_number(stock)} with a net rate of "
                               f"{_fmt_number(net)}/h"
                               + (f" ({'; '.join(assumptions)})" if assumptions else "") + "."),
                    "time_to_shortage_hours": round(shortage_hours, 2),
                })
        if any(field in ("stockpile", "production per hour") for field in data.get("missing", [])):
            bottlenecks.append({
                "identity": identity, "label": data["label"], "severity": "Low",
                "basis": "information gap",
                "title": f"Missing {data['label']} economy data",
                "detail": "Missing: " + ", ".join(data["missing"]) + ".",
                "time_to_shortage_hours": None,
            })
        sustainable[identity] = {
            "identity": identity, "label": data["label"], "basis": "projection",
            "sustainable_per_hour": (max(0.0, net) if net is not None else None),
            "stockpile": stock, "net": net,
            "note": ("Amount of this resource that could be spent per hour while keeping "
                     "the observed stockpile stable; stockpile spending is extra and limited."
                     if net is not None else "Net rate not known: observe production and consumption."),
        }
    bottlenecks.sort(key=lambda item: ({"High": 0, "Medium": 1, "Low": 2}.get(item["severity"], 3),
                                       item["title"]))
    disruption_rows = (disruptions_list if disruptions_list is not None
                       else disruptions(campaign_id, path=path, limit=20))
    market = {row["subject"]: row for row in rows
              if row.get("kind") == "market_price"}
    queues = {row["kind"]: row for row in rows if row.get("kind") in (
        "construction_queue", "unit_production_queue", "research")}
    summary_parts = []
    for identity in RESOURCES:
        projection = projections[identity]
        if projection["time_to_shortage_hours"] is not None:
            summary_parts.append(
                f"{_caption(identity)}: shortage in {projection['time_to_shortage_hours']:.1f} h "
                "(projection)")
    text = ("CURRENT OBSERVED ECONOMY\n" +
            "\n".join(_resource_line(item) for item in rstate["identities"].values()))
    text += "\n\nFORECASTS (projections, not confirmed observations)\n"
    for identity in TRACKED:
        projection = projections[identity]
        if projection["stockpile"] is None and projection["net"] is None:
            text += f"  {projection['label']}: not enough observed data for a projection.\n"
            continue
        avail = projection["available_at"] or {}
        avail_text = ", ".join(f"{hours} h: {_fmt_number(avail[hours]['value'])}"
                               for hours in ("1", "6", "24") if hours in avail) or "not available"
        text += (f"  {projection['label']}: net {(_fmt_number(projection['net']) or 'unknown')}/h; "
                 f"availability {avail_text}; "
                 f"shortage {('%.1f h' % projection['time_to_shortage_hours']) if projection['time_to_shortage_hours'] is not None else 'not predicted'}; "
                 f"status projection, confidence {projection['confidence']:.0%}\n")
        if projection["net_assumptions"]:
            text += f"    assumption: {'; '.join(projection['net_assumptions'])}\n"
    text += "\nSHORTAGE WARNINGS\n"
    if bottlenecks:
        for item in bottlenecks:
            text += f"  [{item['severity']}] {item['title']} ({item['basis']}) {item['detail']}\n"
    else:
        text += "  No observed or projected shortage from current data.\n"
    text += "\nSUSTAINABLE MILITARY PRODUCTION\n"
    for identity in RESOURCES:
        item = sustainable[identity]
        value = item["sustainable_per_hour"]
        text += (f"  {item['label']}: "
                 + (f"sustainable spend about {_fmt_number(value)}/h from observed surplus "
                    "(projection)\n" if value is not None and value > 0 else
                    ("no positive observed surplus; stockpile-funded spending only (projection)\n"
                     if value is not None else "not known\n")))
    text += "\nEMERGENCY RESERVES (24 h of observed consumption)\n"
    for identity in RESOURCES:
        projection = projections[identity]
        if projection["reserve_needed_24h"] is None:
            text += f"  {projection['label']}: consumption not observed; reserve target unknown.\n"
        else:
            text += (f"  {projection['label']}: need {_fmt_number(projection['reserve_needed_24h'])}, "
                     f"shortfall {_fmt_number(projection['reserve_shortfall'] or 0)} (projection)\n")
    text += ("\nCONSTRUCTION AND RESEARCH AFFORDABILITY\n"
             "  Evaluate proposed costs in the Production Planner; no automatic plan is assumed.\n")
    if queues:
        text += "  Observed queue/research records: " + ", ".join(
            f"{kind.replace('_', ' ')}: {row['subject']}" for kind, row in queues.items()) + "\n"
    else:
        text += "  No construction, unit production or research queue is observed yet.\n"
    if market:
        text += "\nSTOCK MARKET PRICES (observed)\n"
        for subject, row in market.items():
            text += (f"  {row['subject_label']} {row['attribute'].replace('_', ' ')}: "
                     f"{row['value']} ({row['display_status']})\n")
    else:
        text += "\nSTOCK MARKET PRICES\n  No Stock Market prices observed yet.\n"
    if disruption_rows:
        text += "\nECONOMIC DISRUPTIONS (observed)\n"
        for row in disruption_rows[:12]:
            text += f"  [{row['severity']}] {row['kind'].replace('_', ' ')}: {row['detail']} ({row['detected_at'][:16]})\n"
    return {
        "projections": projections, "bottlenecks": bottlenecks,
        "sustainable_production": sustainable,
        "disruptions": disruption_rows,
        "market_prices": market, "queues": queues,
        "summary": ("  |  ".join(summary_parts) if summary_parts else
                    "No projected shortage from current observed data."),
        "text": text, "basis": "projection",
        "note": ("Projections use observed values only and are labelled separately from "
                 "confirmed observations. Missing inputs are shown, not guessed."),
    }


def _resource_line(item: dict) -> str:
    stock = _fmt_number(item.get("stockpile")) or "not observed"
    cap = _fmt_number(item.get("capacity"))
    prod = _fmt_number(item.get("production")) or "not observed"
    cons = _fmt_number(item.get("consumption")) or "not observed"
    parts = [f"stockpile {stock}" + (f"/{cap}" if cap else ""),
             f"production {prod}/h", f"consumption {cons}/h"]
    return (f"  {item['label']}: " + "; ".join(parts) + f" [{item['freshness']}, "
            f"{item.get('stockpile_status') or 'missing'}, conf {item.get('confidence', 0):.0%}]")


# -------------------------------------------------------------- strategic context

def strategic_context(campaign_id: int, state: dict | None = None, path=None,
                      geo_data: dict | None = None) -> dict:
    """Read player intent, agreements, military memory and geography for advice."""
    profile: dict = {}
    agreements_list: list[dict] = []
    try:
        from . import command
        profile = command.get_profile(campaign_id, path=path)
        agreements_list = command.agreements(campaign_id, path=path)
    except Exception:                         # noqa: BLE001
        pass
    active = [item for item in agreements_list if item.get("status") == "active"]
    peace_kinds = {"non_aggression", "ceasefire", "alliance", "informal",
                   "coalition_partnership", "finishing_position"}
    peace_partners = sorted({_norm(item.get("counterparty")) for item in active
                             if item.get("kind") in peace_kinds and _norm(item.get("counterparty"))})
    text = " ".join(str(profile.get(key) or "") for key in (
        "desired_finish", "victory_conditions", "short_term_objectives",
        "long_term_objectives", "territorial_ambitions", "defensive_priorities",
        "economic_priorities", "military_priorities", "instructions"))
    low = text.casefold()
    evidence: list[str] = []
    stability_words = re.findall(
        r"(maintain (?:the )?peace|keep (?:the )?peace|stay (?:at )?peace|peaceful|"
        r"economic stability|stability|defensive readiness|sustainable|"
        r"no unnecessary (?:expansion|aggression)|avoid (?:unnecessary )?(?:war|expansion|aggression)|"
        r"respect (?:the )?agreements?)", low)
    second_words = re.findall(
        r"(secure (?:the )?second|second place|2nd place|runner[- ]?up|maintain second|"
        r"keep second)", low)
    expansion_words = re.findall(
        r"\b(capture|conquer|invade|annex|expand|offensive|take over|seize|attack)\b", low)
    prohibit_words = re.findall(
        r"\b(no expansion|do not expand|avoid expansion|no aggression|no unnecessary aggression|"
        r"do not attack|keep peace|maintain peace)\b", low)
    if second_words:
        evidence.append("Desired finish/objective: " + "; ".join(sorted(set(second_words))))
    if stability_words:
        evidence.append("Stability/defense words in objectives: "
                        + "; ".join(sorted(set(stability_words))[:5]))
    if peace_partners:
        evidence.append("Active agreement partner(s): " + ", ".join(peace_partners))
    defensive_priorities = _norm(profile.get("defensive_priorities"))
    economic_priorities = _norm(profile.get("economic_priorities"))
    if defensive_priorities:
        evidence.append("Defensive priorities: " + defensive_priorities[:200])
    if economic_priorities:
        evidence.append("Economic priorities: " + economic_priorities[:200])
    posture = "balanced"
    if stability_words or (second_words and (peace_partners or "peace" in low)):
        posture = "stability_defense"
    elif peace_partners and not expansion_words:
        posture = "stability_defense"
    elif expansion_words and not prohibit_words and not peace_partners:
        posture = "expansion"
    prioritize_expansion = posture == "expansion" and not prohibit_words
    if geo_data is None:
        try:
            from . import geography
            geo_data = geography.planning(campaign_id, state=state, path=path)
        except Exception:                     # noqa: BLE001
            geo_data = {}
    vulnerable = geo_data.get("vulnerable_borders") or []
    gaps = geo_data.get("defensive_gaps") or []
    threats = geo_data.get("observed_threats") or []
    infrastructure = geo_data.get("strategic_infrastructure") or []
    victory_points = geo_data.get("victory_point_locations") or []
    defense_provinces = sorted({item.get("province") for item in (vulnerable + gaps)
                                if item.get("province")})
    if defense_provinces:
        evidence.append("Observed vulnerable border / defensive gap: "
                        + ", ".join(defense_provinces[:6]))
    if threats:
        evidence.append(f"{len(threats)} observed hostile sighting(s) in remembered geography")
    if victory_points:
        evidence.append(f"{len(victory_points)} recorded victory-point location(s)")
    policy = {
        "stability_defense": (
            "Prioritize economic stability, defensive readiness and sustainable military "
            "strength rather than unnecessary expansion."),
        "expansion": (
            "Expansion objectives are recorded. Compare expansion cost with defensive "
            "readiness and economic sustainability before choosing a plan."),
        "balanced": (
            "No strong stability or expansion preference is recorded. Balance economy, "
            "defense and objectives; collect missing information first."),
    }[posture]
    return {
        "posture": posture, "policy": policy,
        "prioritize_expansion": prioritize_expansion,
        "peace_partners": peace_partners,
        "active_agreements": len(active),
        "defense_provinces": defense_provinces,
        "vulnerable_borders": len(vulnerable), "defensive_gaps": len(gaps),
        "observed_threats": len(threats),
        "strategic_infrastructure": len(infrastructure),
        "victory_points": len(victory_points),
        "profile": profile, "evidence": evidence,
        "basis": "observed player intent, active agreements, military memory and geographic records",
        "geo": geo_data,
    }


# --------------------------------------------------------------- planner helpers

def _load_rules(campaign_id: int, path=None) -> tuple[list[dict], list[dict], str, str]:
    game = "call_of_war"
    doctrine = DEFAULT_DOCTRINE
    with db.connect(path) as conn:
        campaign = conn.execute("SELECT game, doctrine FROM campaign WHERE id = ?",
                                (int(campaign_id),)).fetchone()
        if campaign is not None:
            game = campaign["game"] or game
            doctrine = campaign["doctrine"] or doctrine
    ruleset = db.active_ruleset(game, path=path)
    units = db.units_for(ruleset["id"], doctrine, path=path) if ruleset else []
    buildings: list[dict] = []
    if ruleset:
        with db.connect(path) as conn:
            rows = conn.execute("SELECT * FROM building WHERE ruleset_id = ? ORDER BY name",
                                (ruleset["id"],)).fetchall()
        for row in rows:
            item = dict(row)
            item["costs"] = _loads(item.get("costs"), {})
            buildings.append(item)
    return units, buildings, doctrine, game


def _match_unit(units: list[dict], name: str, level=None) -> tuple[dict | None, str]:
    wanted = _key(name).replace("_", " ").replace("-", " ")
    if not wanted:
        return None, "unit name is empty"
    exact = [u for u in units if _key(u.get("generic_name")) == wanted
             or _key(u.get("unit_name")) == wanted]
    if not exact:
        partial = [u for u in units if wanted in _key(u.get("generic_name"))
                   or wanted in _key(u.get("unit_name"))]
        exact = partial
    if not exact:
        return None, f"unit '{name}' is not in the local ruleset"
    if level is not None:
        by_level = [u for u in exact if int(u.get("level") or 0) == int(level)]
        if not by_level:
            return None, f"unit '{name}' level {level} is not in the local ruleset"
        exact = by_level
    if len({u.get("generic_name") for u in exact}) > 1:
        return None, f"unit name '{name}' matches several unit types; use the full unit name"
    if len({int(u.get("level") or 0) for u in exact}) > 1:
        return None, f"unit '{name}' has several levels; choose a level (not guessed)"
    return exact[0], ""


def _map_costs(costs: dict | None) -> tuple[dict[str, float], list[str]]:
    mapped: dict[str, float] = {}
    unknown: list[str] = []
    for key, value in (costs or {}).items():
        number = _number(value)
        if number is None or number < 0:
            continue
        name = {"cash": "money", "warbonds": "war_bonds", "war bonds": "war_bonds"}.get(
            _key(key), _key(key))
        if name not in IDENTITIES:
            if number > 0:
                unknown.append(_key(key))
            continue
        if number > 0:
            mapped[name] = mapped.get(name, 0.0) + float(number)
    return mapped, unknown


def affordability(costs: dict, rstate: dict, projections: dict | None = None) -> dict:
    per_resource: dict[str, dict] = {}
    affordable_now = True
    unknown = False
    hours_to_afford = 0.0
    warnings: list[str] = []
    sustainable = True
    for identity, raw_cost in (costs or {}).items():
        cost = float(raw_cost or 0.0)
        data = (rstate.get("identities") or {}).get(identity) or {}
        stock = data.get("stockpile")
        production = data.get("production")
        consumption = data.get("consumption")
        net = None
        net_basis = ""
        if production is not None and consumption is not None:
            net = production - consumption
            net_basis = "production minus consumption"
        elif production is not None:
            net = production
            net_basis = "production only; consumption not observed"
        elif consumption is not None:
            net = -consumption
            net_basis = "consumption only; production not observed"
        projection = (projections or {}).get(identity) or {}
        reserve_needed = projection.get("reserve_needed_24h")
        entry = {
            "identity": identity, "label": _caption(identity), "cost": cost,
            "stockpile": stock, "production": production, "consumption": consumption,
            "net": net, "net_basis": net_basis, "reserve_needed_24h": reserve_needed,
            "affordable_now": None, "hours_to_afford": None, "after_purchase": None,
            "below_reserve": None, "basis": "projection" if net is not None else "information gap",
        }
        if stock is None:
            unknown = True
            affordable_now = False
            warnings.append(f"{_caption(identity)}: stockpile not observed; cost cannot be checked.")
        else:
            entry["affordable_now"] = bool(stock >= cost)
            after = float(stock) - cost
            entry["after_purchase"] = after
            if stock < cost:
                affordable_now = False
                if net is not None and net > 0:
                    hours = (cost - stock) / net
                    entry["hours_to_afford"] = round(hours, 2)
                    hours_to_afford = max(hours_to_afford, hours)
                else:
                    sustainable = False
                    entry["hours_to_afford"] = None
                    warnings.append(
                        f"{_caption(identity)}: cost exceeds stockpile and no positive observed "
                        "surplus can cover the shortfall.")
            if reserve_needed is not None:
                entry["below_reserve"] = bool(after < reserve_needed)
                if entry["below_reserve"]:
                    warnings.append(
                        f"{_caption(identity)}: purchase would leave {_fmt_number(after)}, below "
                        f"the 24 h emergency reserve target {_fmt_number(reserve_needed)} (projection).")
            if net is not None and net < 0:
                sustainable = sustainable and False
        if net is None:
            warnings.append(f"{_caption(identity)}: production/consumption not observed; "
                            "sustainability is uncertain.")
        per_resource[identity] = entry
    return {
        "costs": costs, "per_resource": per_resource,
        "affordable_now": bool(affordable_now) if costs else None,
        "costs_known": bool(costs), "hours_to_afford": round(hours_to_afford, 2),
        "sustainable": bool(sustainable) if costs else None,
        "warnings": warnings, "basis": "projection",
    }


def _strategic_usefulness(item_type: str, name: str, category: str, level, context: dict,
                          province: str = "", purpose: str = "") -> dict:
    posture = context.get("posture", "balanced")
    defense_provinces = context.get("defense_provinces") or []
    has_defense_need = bool(defense_provinces or context.get("observed_threats")
                            or context.get("defensive_gaps") or context.get("vulnerable_borders"))
    reasons: list[str] = []
    basis = "observed" if (context.get("evidence")) else "information gap"
    score = 50.0
    if item_type == "unit":
        cat = (category or "").lower()
        defensive_cats = {"infantry": 85, "ordnance": 80, "tanks": 65, "air": 45,
                          "naval": 35, "secret": 25}
        offensive_cats = {"tanks": 80, "air": 75, "ordnance": 65, "infantry": 55,
                          "naval": 50, "secret": 40}
        if posture == "stability_defense":
            score = defensive_cats.get(cat, 45)
            reasons.append("stability/defense posture favors defensive readiness and "
                           "sustainable military strength")
        elif posture == "expansion":
            score = offensive_cats.get(cat, 50)
            reasons.append("expansion objective recorded; offensive value is considered")
        else:
            score = 55.0
            reasons.append("balanced posture; usefulness depends on visible threats")
        if has_defense_need and cat in ("infantry", "ordnance", "tanks"):
            score += 10
            reasons.append("recorded defensive gaps or observed threats increase defensive value")
            basis = "observed"
        if posture == "stability_defense" and cat in ("air", "naval", "secret"):
            reasons.append("lower priority than defensive readiness under the stability posture")
    elif item_type == "building":
        low = _key(name)
        effect_text = _key(purpose)
        defense_building = any(word in low or word in effect_text for word in (
            "bunker", "fortification", "fort", "defence", "defense"))
        economy_building = any(word in low or word in effect_text for word in (
            "industry", "local industry", "infrastructure", "recruiting", "propaganda"))
        capacity_building = any(word in low or word in effect_text for word in (
            "barracks", "factory", "foundry", "plant", "secret lab", "naval base",
            "airstrip", "port"))
        if defense_building:
            score = 85 if has_defense_need else 60
            reasons.append("defensive structure" + (" at an observed defensive gap/vulnerable border"
                                                    if has_defense_need else ""))
            basis = "observed" if has_defense_need else "information gap"
        elif economy_building:
            score = 80 if posture == "stability_defense" else 65
            reasons.append("supports economic stability or production capacity")
        elif capacity_building:
            score = 65 if (has_defense_need or posture != "expansion") else 55
            reasons.append("increases military production capacity")
        else:
            score = 50
            reasons.append("effect not classified from local building table")
        if province and province in defense_provinces:
            score += 8
            reasons.append(f"province {province} has an observed defensive need")
    elif item_type == "research":
        score = 55.0
        if purpose:
            low_purpose = _key(purpose)
            if any(word in low_purpose for word in ("defen", "armor", "infantry", "artillery")):
                score = 75 if posture == "stability_defense" else 65
                reasons.append("research purpose relates to defensive capability")
            elif any(word in low_purpose for word in ("industry", "production", "economy")):
                score = 75 if posture == "stability_defense" else 65
                reasons.append("research purpose relates to economic sustainability")
        else:
            reasons.append("local ruleset has no research cost/effect data; strategic value "
                           "cannot be assessed without the visible research description")
            basis = "information gap"
            score = None
    else:
        score = None
        reasons.append("unknown plan item type")
    label = ("Unknown" if score is None else "High" if score >= 70 else
             "Medium" if score >= 45 else "Low")
    return {"score": None if score is None else round(score, 1), "label": label,
            "reasons": reasons, "basis": basis}


def _plan_context(campaign_id: int, state: dict | None = None, path=None,
                  now: datetime | None = None, doctrine: str | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    rows = metrics(campaign_id, path=path, now=moment)
    rstate = resource_state(campaign_id, path=path, now=moment, metric_rows=rows)
    fc = forecast(campaign_id, path=path, now=moment, state=rstate, metric_rows=rows)
    context = strategic_context(campaign_id, state=state, path=path)
    units, buildings, campaign_doctrine, game = _load_rules(campaign_id, path=path)
    return {
        "moment": moment, "metrics": rows, "resource_state": rstate, "forecast": fc,
        "strategic": context, "units": units, "buildings": buildings,
        "doctrine": doctrine or campaign_doctrine, "game": game,
    }


def evaluate_plan(campaign_id: int, items: list[dict], path=None, label: str = "Proposed plan",
                  state: dict | None = None, now: datetime | None = None,
                  context: dict | None = None) -> dict:
    """Evaluate a proposed unit/research/construction plan. Advisory only."""
    ctx = context or _plan_context(campaign_id, state=state, path=path, now=now)
    rstate = ctx["resource_state"]
    fc = ctx["forecast"]
    strategic = ctx["strategic"]
    units = ctx["units"]
    buildings = ctx["buildings"]
    building_index = {_key(b.get("name")): b for b in buildings}
    results: list[dict] = []
    total_costs: dict[str, float] = {}
    total_time = 0.0
    time_unknown = False
    costs_unknown = False
    for index, raw in enumerate(items or [], start=1):
        item = dict(raw or {})
        item_type_raw = _key(item.get("type") or "unit")
        if item_type_raw in ("unit", "military", "military_production", "production"):
            item_type = "unit"
        elif item_type_raw in ("building", "construction", "build"):
            item_type = "building"
        elif item_type_raw in ("research", "technology"):
            item_type = "research"
        else:
            item_type = item_type_raw or "unknown"
        name = _norm(item.get("name") or item.get("unit") or item.get("building")
                     or item.get("project"))
        quantity = _number(item.get("quantity", item.get("count", 1))) or 1.0
        quantity = max(1.0, quantity)
        level = item.get("level")
        province = _norm(item.get("province"))
        purpose = _norm(item.get("purpose") or item.get("area") or item.get("effect"))
        warnings: list[str] = []
        status = "evaluated"
        resolved_name = name
        category = ""
        base_costs: dict = {}
        base_time = None
        cost_source = "plan input"
        time_source = "plan input"
        if quantity <= 0:
            warnings.append("quantity must be positive")
            quantity = 1.0
        if item_type == "unit":
            found, reason = _match_unit(units, name, level)
            if found is None:
                status = "unresolved"
                warnings.append(reason)
                result_item = {
                    "index": index, "type": item_type, "name": name, "quantity": quantity,
                    "status": status, "warnings": warnings, "resolved_name": None,
                    "costs": {}, "costs_known": False, "total_time_seconds": None,
                    "strategic_usefulness": {"score": None, "label": "Unknown",
                                             "reasons": [reason], "basis": "information gap"},
                    "defensive_requirement": {"needed": False, "status": "not evaluated",
                                              "provinces": strategic.get("defense_provinces", []),
                                              "basis": "observed"},
                    "economic_sustainability": "unknown until the item is resolved",
                    "opportunity_cost": [],
                }
                results.append(result_item)
                continue
            resolved_name = found.get("generic_name") or name
            category = found.get("category") or ""
            base_costs = dict(found.get("costs") or {})
            base_time = found.get("build_time_s")
            level = found.get("level")
            cost_source = "local ruleset unit costs"
            time_source = "local ruleset minimum unit time"
        elif item_type == "building":
            building = building_index.get(_key(name))
            if building is None:
                status = "unresolved"
                warnings.append(f"building '{name}' is not in the local ruleset")
            else:
                resolved_name = building.get("name") or name
                purpose = purpose or _norm(building.get("effect"))
                base_costs = dict(building.get("costs") or {})
                cost_source = "local ruleset building costs"
            if item.get("costs") or item.get("time_seconds"):
                base_costs = item.get("costs") if item.get("costs") else base_costs
                base_time = item.get("time_seconds") if item.get("time_seconds") else base_time
                cost_source = "plan input (observed/estimated costs)"
                time_source = "plan input (observed/estimated time)"
        elif item_type == "research":
            if not name:
                status = "unresolved"
                warnings.append("research name is required")
            if item.get("costs"):
                base_costs = item.get("costs")
                cost_source = "plan input (observed/estimated costs)"
            if item.get("time_seconds") is not None:
                base_time = item.get("time_seconds")
                time_source = "plan input (observed/estimated time)"
            if not base_costs or base_time is None:
                warnings.append("local ruleset has no research cost or time data; "
                                "enter values visible in the Research panel to evaluate cost and time")
        else:
            status = "unresolved"
            warnings.append(f"unknown plan item type '{item_type}'")
        # Costs and time, multiplied by quantity.
        mapped_base, unknown_cost_names = _map_costs(base_costs)
        if unknown_cost_names:
            warnings.append("cost identities not recognised: " + ", ".join(unknown_cost_names))
        costs = {identity: value * quantity for identity, value in mapped_base.items() if value > 0}
        time_seconds = (float(base_time) * quantity) if base_time is not None else None
        costs_known = bool(costs)
        if not costs_known and status != "unresolved":
            costs_unknown = True
            warnings.append("no observed cost data; affordability and sustainability are unknown")
        if time_seconds is None and status != "unresolved":
            time_unknown = True
            time_source = "unknown"
        for identity, value in costs.items():
            total_costs[identity] = total_costs.get(identity, 0.0) + value
        if time_seconds is not None:
            total_time += time_seconds
        else:
            time_unknown = True
        afford = affordability(costs, rstate, fc.get("projections")) if costs_known else {
            "costs": {}, "per_resource": {}, "affordable_now": None, "costs_known": False,
            "hours_to_afford": None, "sustainable": None, "warnings": [], "basis": "information gap"}
        usefulness = _strategic_usefulness(item_type, resolved_name or name, category, level,
                                           strategic, province=province, purpose=purpose)
        defense_needed = bool(strategic.get("defense_provinces") or strategic.get("observed_threats")
                              or strategic.get("defensive_gaps") or strategic.get("vulnerable_borders"))
        defensive_fit = False
        if item_type == "unit":
            defensive_fit = (category or "").lower() in ("infantry", "ordnance", "tanks")
        elif item_type == "building":
            defensive_fit = bool(re.search(r"bunker|fort|defen[cs]e", _key(resolved_name or name)
                                           + " " + _key(purpose)))
        elif item_type == "research" and purpose:
            defensive_fit = bool(re.search(r"defen[cs]e|armor|infantry|artillery", _key(purpose)))
        defensive_requirement = {
            "needed": defense_needed, "meets_defensive_need": defensive_fit and defense_needed,
            "provinces": strategic.get("defense_provinces") or [],
            "observed_threats": strategic.get("observed_threats", 0),
            "basis": "observed" if defense_needed else "information gap",
            "note": ("Recorded defensive gaps/vulnerable borders exist." if defense_needed
                     else "No defensive gap recorded; this does not prove there is no threat."),
        }
        opportunity: list[dict] = []
        for identity, entry in afford.get("per_resource", {}).items():
            stock = entry.get("stockpile")
            cost = entry.get("cost")
            if stock is not None and cost:
                share = 100.0 * cost / stock if stock > 0 else 100.0
                opportunity.append({
                    "resource": identity, "label": entry["label"],
                    "cost": cost, "stockpile": stock, "share_of_stockpile_percent": round(share, 1),
                    "after_purchase": entry.get("after_purchase"),
                    "hours_to_afford": entry.get("hours_to_afford"),
                    "below_reserve": entry.get("below_reserve"),
                    "basis": "projection",
                })
            elif cost:
                opportunity.append({
                    "resource": identity, "label": entry["label"], "cost": cost,
                    "stockpile": None, "share_of_stockpile_percent": None,
                    "basis": "information gap",
                })
        if costs_known:
            if afford.get("affordable_now") and not afford.get("hours_to_afford"):
                sustainability = ("Sustainable now"
                                  if all((entry.get("net") is None or entry.get("net") >= 0)
                                         for entry in afford.get("per_resource", {}).values())
                                  else "Affordable from stockpile, but uses a reserve")
                if any(entry.get("below_reserve") for entry in afford.get("per_resource", {}).values()):
                    sustainability = "Affordable now, but leaves less than the emergency reserve"
            elif afford.get("hours_to_afford"):
                sustainability = (f"Requires saving about {afford['hours_to_afford']:.1f} h "
                                  "from observed surplus (projection)")
            else:
                sustainability = "Not sustainable from observed stockpiles and surplus"
        else:
            sustainability = "Unknown: costs or economy data are missing"
        warnings.extend(afford.get("warnings") or [])
        results.append({
            "index": index, "type": item_type, "name": name,
            "resolved_name": resolved_name, "category": category, "level": level,
            "quantity": quantity, "province": province or None, "purpose": purpose or None,
            "status": status, "warnings": list(dict.fromkeys(warnings)),
            "costs": costs, "costs_known": costs_known, "cost_source": cost_source,
            "total_time_seconds": round(time_seconds, 1) if time_seconds is not None else None,
            "time_source": time_source,
            "affordability": afford,
            "strategic_usefulness": usefulness,
            "defensive_requirement": defensive_requirement,
            "opportunity_cost": opportunity,
            "economic_sustainability": sustainability,
            "capacity_note": _capacity_note(ctx),
            "advisory_only": True,
        })
    total_afford = affordability(total_costs, rstate, fc.get("projections")) if total_costs else {
        "costs": {}, "per_resource": {}, "affordable_now": None, "costs_known": False,
        "hours_to_afford": None, "sustainable": None, "warnings": [], "basis": "information gap"}
    if time_unknown and results:
        # Partial sum still useful, but mark it as incomplete.
        total_time_note = "sum of known times; one or more items have no time estimate"
    else:
        total_time_note = "sequential estimate from local ruleset minimum times; parallel capacity unknown"
    usefulness_values = [item["strategic_usefulness"]["score"] for item in results
                         if item["strategic_usefulness"].get("score") is not None]
    avg_usefulness = (sum(usefulness_values) / len(usefulness_values)
                      if usefulness_values else None)
    recommendations: list[dict] = []
    if costs_unknown or time_unknown:
        recommendations.append({
            "priority": "Medium", "category": "Economy", "title": f"Missing cost or time data: {label}",
            "evidence": "The local ruleset or plan input does not provide every cost/time value.",
            "action": ("Open the relevant unit, construction or research panel and read the "
                       "visible costs and time, then enter them in the plan."),
            "benefit": "Makes affordability, time and opportunity-cost comparisons reliable.",
            "risk": "Evaluating a plan with missing cost data can mislead production planning.",
            "confidence": "High", "stats": {"basis": "information gap", "plan": label},
        })
    if total_afford.get("warnings"):
        recommendations.append({
            "priority": "High", "category": "Economy", "title": f"Economic constraint in {label}",
            "evidence": "; ".join(total_afford["warnings"][:4]),
            "action": ("Reduce the plan, save resources first, or confirm fresh stockpiles and "
                       "production in Resource Overview before committing."),
            "benefit": "Avoids a shortage or spending the emergency reserve.",
            "risk": "Acting without fresh economy data can cause a resource shortfall.",
            "confidence": "Moderate",
            "stats": {"basis": "projection", "plan": label},
        })
    if strategic.get("posture") == "stability_defense" and results:
        recommendations.append({
            "priority": "Medium", "category": "Economy",
            "title": f"Strategic alignment check: {label}",
            "evidence": strategic.get("policy", ""),
            "action": ("Keep production aligned with economic stability, defensive readiness and "
                       "sustainable military strength; avoid unnecessary expansion."),
            "benefit": "Aligns spending with the recorded finishing objective and agreements.",
            "risk": "Unnecessary expansion can weaken defense and economic stability.",
            "confidence": "Moderate", "stats": {"basis": "observed", "plan": label},
        })
    if recommendations:
        try:
            from . import command
            recommendations, guarded_conflicts = command.guard_recommendations(
                campaign_id, recommendations, state=state, path=path, return_conflicts=True)
        except Exception:                     # noqa: BLE001
            pass
    return {
        "label": label, "items": results, "total_costs": total_costs,
        "total_time_seconds": round(total_time, 1) if not time_unknown or total_time else total_time,
        "total_time_note": total_time_note,
        "affordability": total_afford,
        "average_strategic_usefulness": (round(avg_usefulness, 1)
                                         if avg_usefulness is not None else None),
        "defensive_need": {
            "provinces": strategic.get("defense_provinces") or [],
            "observed_threats": strategic.get("observed_threats", 0),
            "basis": "observed" if strategic.get("defense_provinces") else "information gap",
        },
        "strategic_context": strategic,
        "recommendations": recommendations if isinstance(recommendations, list) else [],
        "advisory_only": True, "action_taken": "none",
        "basis_note": ("All plan values are advisory. Observations and projections are labelled "
                       "separately. Nothing is started in the game."),
    }


def _capacity_note(context: dict) -> str:
    rows = context.get("metrics") or []
    capacity = [row for row in rows if row.get("kind") == "capacity"
                or row.get("kind") in ("unit_production_queue", "construction_queue", "research")]
    if not capacity:
        return ("Production capacity not observed; time estimate uses local minimum times "
                "without factory or queue bonuses.")
    return ("Observed capacity/queue records exist: "
            + ", ".join(f"{row['kind'].replace('_', ' ')} {row['subject']}" for row in capacity[:4])
            + ". Queue effects on time are not assumed.")


def compare_plans(campaign_id: int, plans, path=None, state: dict | None = None,
                  now: datetime | None = None) -> dict:
    """Evaluate and compare several named plans. Advisory only."""
    if isinstance(plans, dict):
        plan_list = [{"name": name, "items": items} for name, items in plans.items()]
    else:
        plan_list = [dict(plan or {}) for plan in (plans or [])]
    ctx = _plan_context(campaign_id, state=state, path=path, now=now)
    evaluated: list[dict] = []
    for index, plan in enumerate(plan_list, start=1):
        name = _norm(plan.get("name")) or f"Plan {index}"
        items = plan.get("items") or plan.get("plan") or []
        result = evaluate_plan(campaign_id, items, path=path, label=name, state=state,
                               now=ctx["moment"], context=ctx)
        afford = result.get("affordability") or {}
        score = 0.0
        if afford.get("affordable_now"):
            score += 25.0
        elif afford.get("hours_to_afford"):
            score += 15.0
        elif afford.get("costs_known"):
            score += 5.0
        if afford.get("sustainable"):
            score += 10.0
        usefulness = result.get("average_strategic_usefulness")
        if usefulness is not None:
            score += usefulness * 0.35
        defense = result.get("defensive_need") or {}
        if defense.get("provinces"):
            defensive_items = sum(1 for item in result["items"]
                                  if item["defensive_requirement"].get("meets_defensive_need"))
            if defensive_items:
                score += min(15.0, 7.5 * defensive_items)
        if result.get("total_time_seconds") is not None:
            # Shorter plans score slightly higher when other factors match.
            score += max(0.0, 15.0 - min(15.0, result["total_time_seconds"] / 3600.0))
        if any(item["status"] == "unresolved" for item in result["items"]):
            score -= 10.0
        evaluated.append({
            "name": name, "evaluation": result, "score": round(score, 1),
            "costs": result["total_costs"],
            "total_time_seconds": result["total_time_seconds"],
            "affordable_now": afford.get("affordable_now"),
            "hours_to_afford": afford.get("hours_to_afford"),
            "sustainable": afford.get("sustainable"),
            "strategic_usefulness": usefulness,
            "unresolved_items": sum(1 for item in result["items"]
                                    if item["status"] == "unresolved"),
        })
    ranked = sorted(evaluated, key=lambda item: (-item["score"], item["name"]))
    differences: list[dict] = []
    for i, first in enumerate(evaluated):
        for second in evaluated[i + 1:]:
            all_resources = sorted(set(first["costs"]) | set(second["costs"]))
            delta = {}
            for identity in all_resources:
                a = float(first["costs"].get(identity, 0.0))
                b = float(second["costs"].get(identity, 0.0))
                if abs(a - b) > 1e-9:
                    delta[identity] = round(a - b, 2)
            differences.append({
                "plans": [first["name"], second["name"]],
                "cost_difference_first_minus_second": delta,
                "time_difference_seconds": (
                    None if first["total_time_seconds"] is None
                    or second["total_time_seconds"] is None
                    else round(first["total_time_seconds"] - second["total_time_seconds"], 1)),
            })
    recommendation_text = "No plans to compare."
    if ranked:
        best = ranked[0]
        recommendation_text = (f"Advisory comparison: {best['name']} has the best combined score "
                               f"({best['score']}) for affordability, observed sustainability, "
                               "strategic usefulness, defensive fit and time from current "
                               "information. This is advisory only; nothing is started.")
    return {
        "campaign_id": int(campaign_id), "plans": evaluated, "ranking": [p["name"] for p in ranked],
        "differences": differences, "recommendation": recommendation_text,
        "advisory_only": True, "action_taken": "none",
        "basis_note": ("Scores combine observed costs/usefulness with projections; missing data "
                       "lowers confidence. Nothing is started in the game."),
    }


def compare_plans_text(result: dict) -> str:
    lines = ["PLAN COMPARISON (advisory only; no action is taken)", result.get("recommendation", ""), ""]
    for plan in result.get("plans", []):
        afford = plan["evaluation"].get("affordability") or {}
        lines.append(f"  {plan['name']}: score {plan['score']}  |  affordable now: "
                     f"{afford.get('affordable_now')}  |  sustainable: {afford.get('sustainable')}  "
                     f"|  strategic usefulness: {plan.get('strategic_usefulness')}  |  "
                     f"time: {plan.get('total_time_seconds')} s  |  unresolved: "
                     f"{plan.get('unresolved_items')}")
    for diff in result.get("differences", []):
        lines.append(f"  Difference {diff['plans'][0]} minus {diff['plans'][1]}: costs "
                     f"{diff['cost_difference_first_minus_second']}, time "
                     f"{diff['time_difference_seconds']} s")
    lines.append("")
    lines.append(result.get("basis_note", ""))
    return "\n".join(lines)


def plan_text(result: dict) -> str:
    lines = [f"PLAN EVALUATION: {result.get('label', 'Proposed plan')}",
             "Advisory only: nothing is started in the game.", ""]
    if not result.get("items"):
        lines.append("No plan items. Add a unit, building or research item to evaluate.")
        return "\n".join(lines)
    for item in result["items"]:
        costs = ", ".join(f"{_caption(identity)} {_fmt_number(value)}"
                          for identity, value in item.get("costs", {}).items()) or "unknown"
        time_text = (f"{item['total_time_seconds']:.0f} s"
                     if item.get("total_time_seconds") is not None else "unknown")
        lines.append(f"{item['index']}. {item['type'].capitalize()}: {item.get('resolved_name') or item['name']}"
                     f" x{item['quantity']:.0f} [{item['status']}]")
        lines.append(f"   Costs: {costs} ({item.get('cost_source')})")
        lines.append(f"   Time: {time_text} ({item.get('time_source')})")
        lines.append(f"   Strategic usefulness: "
                     f"{item['strategic_usefulness']['label']} "
                     f"({item['strategic_usefulness'].get('score')}) - "
                     + "; ".join(item['strategic_usefulness']['reasons']))
        defensive = item["defensive_requirement"]
        lines.append(f"   Defensive requirement: needed={defensive['needed']}, "
                     f"meets={defensive['meets_defensive_need']} "
                     f"({', '.join(defensive.get('provinces') or []) or 'no recorded vulnerable province'})")
        lines.append(f"   Economic sustainability: {item['economic_sustainability']}")
        if item.get("opportunity_cost"):
            for entry in item["opportunity_cost"]:
                share = entry.get("share_of_stockpile_percent")
                lines.append(f"   Opportunity cost: {entry['label']} cost {_fmt_number(entry['cost'])}"
                             + (f", {share:.1f}% of observed stockpile" if share is not None else "")
                             + (f", below reserve" if entry.get("below_reserve") else ""))
        else:
            lines.append("   Opportunity cost: not available without observed stockpiles/costs")
        lines.append(f"   Capacity: {item.get('capacity_note')}")
        for warning in item.get("warnings", []):
            lines.append(f"   Warning: {warning}")
        lines.append("")
    total_costs = ", ".join(f"{_caption(identity)} {_fmt_number(value)}"
                            for identity, value in result.get("total_costs", {}).items()) or "unknown"
    lines.append(f"TOTAL COSTS: {total_costs}")
    lines.append(f"TOTAL TIME: {result.get('total_time_seconds')} s ({result.get('total_time_note')})")
    afford = result.get("affordability") or {}
    lines.append(f"AFFORDABILITY: affordable now={afford.get('affordable_now')}, "
                 f"sustainable={afford.get('sustainable')}, "
                 f"hours to afford={afford.get('hours_to_afford')}")
    if afford.get("warnings"):
        lines += [f"  Warning: {warning}" for warning in afford["warnings"]]
    lines.append(f"AVERAGE STRATEGIC USEFULNESS: {result.get('average_strategic_usefulness')}")
    if result.get("recommendations"):
        lines.append("ADVISORY RECOMMENDATIONS (agreement-guarded)")
        for rec in result["recommendations"]:
            lines.append(f"  [{rec['priority']}] {rec['title']}: {rec['action']}")
    lines.append("")
    lines.append(result.get("basis_note", ""))
    return "\n".join(lines)


# -------------------------------------------------------------------- coverage

ECONOMIC_GROUPS = (
    ("resource_stockpile", "Resource stockpiles (food, goods, metal, oil, rare)",
     "Open Resource Overview, or return to the main map so the top bar is visible.",
     "Resource Overview / main map top bar"),
    ("production", "Hourly resource production",
     "Open Resource Overview and keep the production per hour values visible.",
     "Resource Overview"),
    ("consumption", "Hourly resource consumption",
     "Open Resource Overview and keep the consumption per hour values visible.",
     "Resource Overview"),
    ("manpower", "Manpower stockpile and capacity",
     "Open the main map (manpower shows stockpile/capacity) or Resource Overview.",
     "Resource Overview / main map top bar"),
    ("money", "Money (cash)",
     "Open Resource Overview or the Stock Market panel to read the money/cash value.",
     "Resource Overview / Stock Market"),
    ("war_bonds", "War bonds",
     "Open the screen that shows war bonds and keep the label and value visible.",
     "Resource Overview / finance panel"),
    ("province_production", "Province production",
     "Open Province Administration and keep the production columns visible.",
     "Province Administration"),
    ("buildings", "Industrial buildings and infrastructure",
     "Open a province panel or Province Administration with buildings visible.",
     "Province panel / Province Administration"),
    ("construction", "Construction queue",
     "Open Construction, or Province Administration -> Build Queue.",
     "Construction / Build Queue"),
    ("unit_production", "Unit production queue",
     "Open Military Production and keep the queue and progress visible.",
     "Military Production"),
    ("research", "Research progress",
     "Open Research and keep the current research project and progress visible.",
     "Research"),
    ("market", "Stock Market prices and transactions",
     "Open Stock Market -> All Offers and My Trades.",
     "Stock Market"),
)


def coverage(campaign_id: int, path=None, now: datetime | None = None,
             metric_rows: list[dict] | None = None,
             state: dict | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    rows = metric_rows if metric_rows is not None else metrics(campaign_id, path=path, now=moment)
    rstate = state or resource_state(campaign_id, path=path, now=moment, metric_rows=rows)
    by_kind: dict[str, list[dict]] = {}
    for row in rows:
        by_kind.setdefault(row.get("kind"), []).append(row)

    def fresh(items: list[dict]) -> list[dict]:
        return [row for row in items if row.get("freshness") == "current"]

    def core_fields(kind: str, attribute: str = "per_hour") -> tuple[list[str], list[str]]:
        observed = []
        fresh_identities = []
        for identity in RESOURCES:
            match = [row for row in by_kind.get(kind, [])
                     if row.get("subject") == identity and row.get("attribute") == attribute]
            if match:
                observed.append(identity)
                if match[0].get("freshness") == "current":
                    fresh_identities.append(identity)
        missing = [IDENTITY_LABELS[i] for i in RESOURCES if i not in observed]
        return fresh_identities, missing

    groups: list[dict] = []
    for key, label, instruction, panel in ECONOMIC_GROUPS:
        missing_fields: list[str] = []
        records: list[dict] = []
        if key == "resource_stockpile":
            fresh_ids, missing_observed = core_fields("resource_stockpile", "stockpile")
            records = [row for row in by_kind.get("resource_stockpile", [])
                       if row.get("attribute") == "stockpile"]
            missing_fields = [IDENTITY_LABELS[i] for i in RESOURCES if i not in fresh_ids]
            fresh_count = len(fresh_ids)
            total_expected = len(RESOURCES)
        elif key == "production":
            fresh_ids, _ = core_fields("resource_production", "per_hour")
            records = by_kind.get("resource_production", [])
            missing_fields = [IDENTITY_LABELS[i] for i in RESOURCES if i not in fresh_ids]
            fresh_count, total_expected = len(fresh_ids), len(RESOURCES)
        elif key == "consumption":
            fresh_ids, _ = core_fields("resource_consumption", "per_hour")
            records = by_kind.get("resource_consumption", [])
            missing_fields = [IDENTITY_LABELS[i] for i in RESOURCES if i not in fresh_ids]
            fresh_count, total_expected = len(fresh_ids), len(RESOURCES)
        elif key == "manpower":
            records = [row for row in rows if row.get("subject") == "manpower"
                       and row.get("kind") in ("resource_stockpile", "resource_production")]
            fresh_rows = fresh(records)
            has_stock = any(row["kind"] == "resource_stockpile"
                            and row["attribute"] == "stockpile" and row["freshness"] == "current"
                            for row in records)
            has_capacity = any(row["kind"] == "resource_stockpile"
                               and row["attribute"] == "capacity" and row["freshness"] == "current"
                               for row in records)
            if not has_stock:
                missing_fields.append("manpower stockpile")
            if not has_capacity:
                missing_fields.append("manpower capacity")
            fresh_count, total_expected = len(fresh_rows), 3
        elif key in ("money", "war_bonds"):
            records = [row for row in rows if row.get("kind") == "resource_stockpile"
                       and row.get("subject") == key]
            fresh_rows = fresh(records)
            if not any(row.get("attribute") == "stockpile" for row in fresh_rows):
                missing_fields.append(f"{IDENTITY_LABELS[key]} stockpile")
            fresh_count, total_expected = len(fresh_rows), 1
        elif key == "province_production":
            records = by_kind.get("province_production", [])
            fresh_count, total_expected = len(fresh(records)), 1
            if not records:
                missing_fields.append("province production (open Province Administration)")
        elif key == "buildings":
            records = by_kind.get("industrial_building", []) + by_kind.get("infrastructure", [])
            fresh_count, total_expected = len(fresh(records)), 1
            if not records:
                missing_fields.append("industrial buildings / infrastructure")
        elif key == "construction":
            records = by_kind.get("construction_queue", [])
            fresh_count, total_expected = len(fresh(records)), 1
            if not records:
                missing_fields.append("construction queue")
        elif key == "unit_production":
            records = by_kind.get("unit_production_queue", [])
            fresh_count, total_expected = len(fresh(records)), 1
            if not records:
                missing_fields.append("unit production queue")
        elif key == "research":
            records = by_kind.get("research", [])
            fresh_count, total_expected = len(fresh(records)), 1
            if not records:
                missing_fields.append("research progress")
        else:  # market
            records = by_kind.get("market_transaction", []) + by_kind.get("market_price", [])
            fresh_count, total_expected = len(fresh(records)), 1
            if not fresh(records):
                missing_fields.append("Stock Market prices or transactions")
        fresh_rows = fresh(records)
        if not records:
            status = "missing"
        elif not fresh_rows:
            status = "outdated"
        elif missing_fields and key in ("resource_stockpile", "production", "consumption",
                                        "manpower"):
            status = "partial"
        else:
            status = "collected"
        last_seen = max((row.get("last_observed_at") or "" for row in records), default="") or None
        groups.append({
            "key": key, "label": label, "status": status,
            "fresh": bool(fresh_rows), "count": len(records), "fresh_count": fresh_count,
            "expected": total_expected, "missing_fields": missing_fields,
            "last_observed_at": last_seen,
            "instruction": instruction, "panel_to_open": panel,
            "confirmed": any(row.get("confirmed") for row in records),
            "provisional": any(row.get("display_status") == "provisional" for row in records),
        })
    recommendations: list[dict] = []
    for group in groups:
        if group["status"] == "collected":
            continue
        priority = ("High" if group["key"] in ("resource_stockpile", "production", "consumption",
                                               "manpower")
                    else "Medium")
        if group["status"] == "partial":
            reason = ("Fresh records exist, but these fields are missing: "
                      + ", ".join(group["missing_fields"]) + ".")
        elif group["status"] == "outdated":
            reason = f"The last economic record is {str(group['last_observed_at'] or '')[:16]}."
        else:
            reason = "No economic record is stored yet."
        recommendations.append({
            "area": group["label"], "priority": priority,
            "action": group["instruction"], "panel_to_open": group["panel_to_open"],
            "reason": reason, "key": group["key"],
        })
    covered = sum(1 for group in groups if group["status"] != "missing")
    percent = round(100.0 * covered / len(groups)) if groups else 0
    return {
        "groups": groups, "recommendations": recommendations,
        "covered": covered, "total": len(groups), "percent": percent,
        "basis": f"{covered} of {len(groups)} economic information groups have at least one record",
        "confirmed_metrics": sum(1 for row in rows if row.get("confirmed")),
        "provisional_metrics": sum(1 for row in rows if row.get("display_status") == "provisional"),
        "outdated_metrics": sum(1 for row in rows if row.get("display_status") == "outdated"),
        "metric_count": len(rows),
        "open_conflicts": len(conflicts(campaign_id, path=path, open_only=True)),
    }


def coverage_text(campaign_id: int, path=None, data: dict | None = None) -> str:
    data = data or coverage(campaign_id, path=path)
    lines = ["ECONOMIC INTELLIGENCE COVERAGE",
             f"Groups covered: {data['covered']}/{data['total']} ({data['percent']}%) - {data['basis']}",
             f"Metrics: {data['metric_count']}  |  Confirmed: {data['confirmed_metrics']}  |  "
             f"Provisional: {data['provisional_metrics']}  |  Outdated: {data['outdated_metrics']}  |  "
             f"Open conflicts: {data['open_conflicts']}", "",
             "ECONOMIC GROUPS"]
    for group in data["groups"]:
        mark = {"collected": "OK", "partial": "PARTIAL", "outdated": "OUTDATED",
                "missing": "MISSING"}.get(group["status"], group["status"].upper())
        dot = "[missing]"
        if group["status"] == "missing":
            dot = "[missing]"
        elif group["status"] == "collected":
            dot = "[ok]"
        else:
            dot = f"[{group['status']}]"
        missing = (", ".join(group["missing_fields"])
                   if group["missing_fields"] else "none")
        lines.append(f"  {dot} {group['label']}: {group['fresh_count']}/{group['expected']} "
                     f"fresh, {group['count']} record(s); missing: {missing}")
        lines.append(f"      Open: {group['panel_to_open']}. {group['instruction']}")
    lines.append("")
    lines.append("RECOMMENDED MANUAL CHECKS")
    if data["recommendations"]:
        for rec in data["recommendations"]:
            lines.append(f"  [{rec['priority']}] {rec['area']}: {rec['action']} ({rec['reason']})")
    else:
        lines.append("  No economic gaps recorded. Refresh after the game state changes.")
    lines.append("")
    lines.append("Guided Army Collection is in Military Intelligence -> Guided Collection. "
                 "Geographic collection is in Strategic Map -> Coverage & Guidance. Both are preserved.")
    return "\n".join(lines)


def guided_collection_text(campaign_id: int, path=None) -> str:
    """Economic section for Guided Collection, preserving army/geography guides."""
    data = coverage(campaign_id, path=path)
    lines = ["GUIDED ECONOMIC PANEL COLLECTION (manual navigation only)",
             "The app never clicks, scrolls or sends keys. You open each panel manually and",
             "capture a screenshot; the app reads it locally with OCR.",
             ""]
    for group in data["groups"]:
        mark = {"collected": "OK", "partial": "PARTIAL", "outdated": "OUTDATED",
                "missing": "MISSING"}.get(group["status"], "MISSING")
        lines.append(f"[{mark}] {group['label']}")
        if group["missing_fields"]:
            lines.append(f"  Missing: {', '.join(group['missing_fields'])}.")
        lines.append(f"  Open in game: {group['panel_to_open']}.")
        lines.append(f"  How: {group['instruction']}")
        lines.append("")
    lines.extend([
        "HOW TO COLLECT AN ECONOMIC PANEL",
        "1. Play normally. Do not use automation or browser scripting.",
        "2. Open the game panel manually and wait until the values are steady.",
        "3. Capture the screen with Win+Shift+S or PrtSc.",
        "4. Live reconnaissance reads the panel passively; or import it in the Intelligence Center.",
        "5. Check confidence and freshness in Economic Intelligence; correct doubtful values by hand.",
        "",
        "ECONOMIC INTEGRITY",
        "- Homepage, login, loading and unrelated browser content are rejected.",
        "- Confirmed and manually corrected values are protected from wrong OCR readings.",
        "- Uncertain values are rejected instead of guessed.",
    ])
    return "\n".join(lines)


# -------------------------------------------------------------------- planning

def recommendations(campaign_id: int, state: dict | None = None, path=None,
                    now: datetime | None = None, metric_rows: list[dict] | None = None,
                    include_context: bool = True) -> dict:
    moment = now or datetime.now(timezone.utc)
    rows = metric_rows if metric_rows is not None else metrics(campaign_id, path=path, now=moment)
    rstate = resource_state(campaign_id, path=path, now=moment, metric_rows=rows)
    fc = forecast(campaign_id, path=path, now=moment, state=rstate, metric_rows=rows)
    cov = coverage(campaign_id, path=path, now=moment, metric_rows=rows, state=rstate)
    context = (strategic_context(campaign_id, state=state, path=path)
               if include_context else {"posture": "balanced", "policy": "", "evidence": [],
                                        "peace_partners": [], "defense_provinces": [],
                                        "observed_threats": 0, "vulnerable_borders": 0,
                                        "defensive_gaps": 0, "geo": {}})
    recs: list[dict] = []
    # 1. Observed and projected shortages.
    for bottleneck in fc["bottlenecks"]:
        basis = bottleneck["basis"]
        if basis == "information gap":
            continue
        priority = bottleneck["severity"]
        if basis == "observed":
            evidence = bottleneck["detail"]
            action = ("Confirm the stockpile in Resource Overview, pause non-essential spending "
                      "on this resource, and check production and consumption.")
            title = bottleneck["title"]
        else:
            evidence = bottleneck["detail"]
            action = ("Confirm fresh stockpile, production and consumption in Resource Overview; "
                      "reduce planned spending or increase production before the projected shortage.")
            title = bottleneck["title"]
        recs.append({
            "priority": priority, "category": "Economy", "title": title,
            "evidence": evidence, "action": action,
            "benefit": "Reduces the chance of a shortage stopping production or construction.",
            "risk": ("Projection only; actual changes, trade or combat can change the trend."
                     if basis == "projection" else "The stockpile may already have changed."),
            "confidence": "High" if basis == "observed" else "Moderate",
            "stats": {"basis": basis, "identity": bottleneck["identity"],
                      "time_to_shortage_hours": bottleneck.get("time_to_shortage_hours")},
        })
    # 2. Emergency reserve shortfall.
    for identity, projection in fc["projections"].items():
        shortfall = projection.get("reserve_shortfall")
        if shortfall and shortfall > 0:
            recs.append({
                "priority": "High", "category": "Reserve",
                "title": f"Emergency reserve below 24 h of consumption: {projection['label']}",
                "evidence": (f"Observed stockpile {_fmt_number(projection['stockpile'])}, "
                             f"observed consumption {_fmt_number(projection['consumption'])}/h; "
                             f"24 h target {_fmt_number(projection['reserve_needed_24h'])}, "
                             f"shortfall {_fmt_number(shortfall)} (projection)."),
                "action": ("Build a reserve before starting optional production or construction; "
                           "confirm consumption is current in Resource Overview."),
                "benefit": "Keeps essential production running during a disruption.",
                "risk": "Holding a reserve uses resources that could fund other plans.",
                "confidence": "Moderate",
                "stats": {"basis": "projection", "identity": identity,
                          "reserve_shortfall": shortfall},
            })
    # 3. Missing information and guided collection.
    for item in cov["recommendations"][:8]:
        recs.append({
            "priority": "High" if item["priority"] == "High" else "Medium",
            "category": "Information",
            "title": f"Collect economic intelligence: {item['area']}",
            "evidence": item["reason"], "action": item["action"],
            "benefit": "Improves economic coverage and prevents planning on missing data.",
            "risk": "Acting without this information can mislead production planning.",
            "confidence": "High",
            "stats": {"basis": "information gap", "panel_to_open": item["panel_to_open"]},
        })
    # 4. Sustainable military production, aligned with the strategy posture.
    core_sustainable = [item for item in fc["sustainable_production"].values()
                        if item["sustainable_per_hour"] is not None
                        and item["sustainable_per_hour"] > 0
                        and item["identity"] in RESOURCES]
    if core_sustainable:
        surplus_text = ", ".join(
            f"{item['label']} {_fmt_number(item['sustainable_per_hour'])}/h"
            for item in core_sustainable)
        recs.append({
            "priority": "Medium", "category": "Production",
            "title": "Sustainable military production from observed surplus",
            "evidence": f"Observed positive net surplus (projection): {surplus_text}. "
                        + context.get("policy", ""),
            "action": ("Evaluate defensive and objective-relevant units in the Production Planner "
                       "within this surplus; keep the emergency reserve. Nothing is started "
                       "automatically."),
            "benefit": "Adds military strength without draining the stockpile.",
            "risk": "Consumption, upkeep and future costs may differ from current observations.",
            "confidence": "Moderate",
            "stats": {"basis": "projection", "posture": context.get("posture")},
        })
    elif any(item.get("production") is not None for item in rstate["identities"].values()):
        recs.append({
            "priority": "Medium", "category": "Production",
            "title": "No observed positive surplus for new military production",
            "evidence": "Observed production and consumption do not show a positive surplus for "
                        "the core resources (or consumption is not observed).",
            "action": ("Confirm production and consumption in Resource Overview before starting "
                       "optional production; use the Production Planner to test affordability."),
            "benefit": "Prevents a resource shortage from new production.",
            "risk": "Missing consumption data can make the picture look better or worse than it is.",
            "confidence": "Moderate", "stats": {"basis": "information gap"},
        })
    # 5. Construction priorities from Strategic Map / defensive needs.
    geo = context.get("geo") or {}
    gaps = {item.get("province"): item for item in (geo.get("defensive_gaps") or [])}
    vulnerable = {item.get("province"): item for item in (geo.get("vulnerable_borders") or [])}
    for province in list(gaps) + [p for p in vulnerable if p not in gaps]:
        if not province:
            continue
        recs.append({
            "priority": "High" if province in gaps else "Medium",
            "category": "Construction",
            "title": f"Construction priority: defensive readiness at {province}",
            "evidence": ("Strategic Map records " +
                         ("a defensive gap" if province in gaps else "a vulnerable border") +
                         f" at {province}. Local ruleset building costs are not available; "
                         "verify visible costs and time in game."),
            "action": (f"Check whether fortifications or defensive infrastructure at {province} "
                       "are worth the cost; evaluate the proposal in the Production Planner."),
            "benefit": "Improves defensive readiness where geography shows a risk.",
            "risk": "Construction can drain resources needed for the emergency reserve.",
            "confidence": "Moderate",
            "stats": {"basis": "observed", "province": province},
        })
    infrastructure = geo.get("strategic_infrastructure") or []
    for item in infrastructure[:4]:
        if item.get("province") in gaps or item.get("province") in vulnerable:
            continue
        recs.append({
            "priority": "Low" if context.get("posture") != "stability_defense" else "Medium",
            "category": "Construction",
            "title": f"Economic infrastructure priority: {item.get('province')}",
            "evidence": (f"Province {item.get('province')} has recorded production/infrastructure: "
                         f"production {', '.join(str(v) for v in item.get('production') or []) or 'none'}; "
                         f"infrastructure {', '.join(item.get('infrastructure') or []) or 'none'}."),
            "action": ("Protect recorded production and evaluate infrastructure upgrades with "
                       "visible costs in the Production Planner."),
            "benefit": "Supports economic stability and sustained production.",
            "risk": "Values may be outdated; building costs are not in the local ruleset.",
            "confidence": "Moderate",
            "stats": {"basis": "observed", "province": item.get("province")},
        })
    if not infrastructure and not gaps and not vulnerable:
        recs.append({
            "priority": "Low", "category": "Construction",
            "title": "Construction priorities need geographic and cost data",
            "evidence": "No strategic infrastructure or defensive gap is recorded yet.",
            "action": "Collect Province Administration, province panels and the Strategic Map; "
                      "then evaluate construction with visible costs in the planner.",
            "benefit": "Avoids choosing construction without geographic evidence.",
            "risk": "Missing data can hide the best or worst construction target.",
            "confidence": "High",
            "stats": {"basis": "information gap"},
        })
    # 6. Research affordability / queue status.
    research_rows = [row for row in rows if row.get("kind") == "research"]
    if research_rows:
        latest = research_rows[0]
        recs.append({
            "priority": "Low", "category": "Research",
            "title": f"Observed research progress: {latest.get('subject')}",
            "evidence": (f"{latest.get('subject')} {latest.get('attribute')} "
                         f"{latest.get('value')} [{latest.get('display_status')}]."),
            "action": "Compare research costs and time against resources in the Production Planner; "
                      "confirm the visible description before committing.",
            "benefit": "Keeps research aligned with objectives and affordability.",
            "risk": "Local ruleset has no research cost data; verify costs in game.",
            "confidence": "Moderate",
            "stats": {"basis": "observed", "research": latest.get("subject")},
        })
    else:
        recs.append({
            "priority": "Low", "category": "Research",
            "title": "Research progress and affordability are not observed",
            "evidence": "No Research panel record is stored.",
            "action": "Open Research and keep the current project, progress, cost and time visible; "
                      "then evaluate it in the Production Planner.",
            "benefit": "Allows research affordability and opportunity cost to be compared.",
            "risk": "Without research data, opportunity cost versus production is unknown.",
            "confidence": "High",
            "stats": {"basis": "information gap"},
        })
    # 7. Stock Market advisory (never automatic).
    market_rows = [row for row in rows if row.get("kind") in ("market_price", "market_transaction")]
    if market_rows:
        prices = [row for row in market_rows if row.get("kind") == "market_price"]
        evidence = "; ".join(
            f"{row['subject_label']} {row['attribute'].replace('_', ' ')} {row['value']}"
            for row in prices[:6]) or f"{len(market_rows)} transaction record(s)"
        recs.append({
            "priority": "Low", "category": "Market",
            "title": "Observed Stock Market prices and transactions",
            "evidence": evidence,
            "action": ("Use observed prices only as context for buying short resources or selling "
                       "surplus. All trades stay manual; nothing is executed by this app."),
            "benefit": "Shows whether a shortage could be covered by trade and at what observed price.",
            "risk": "Prices change quickly; transactions may lack the traded resource identity.",
            "confidence": "Low", "stats": {"basis": "observed"},
        })
    # 8. Strategic posture statement.
    recs.append({
        "priority": "Medium", "category": "Strategy",
        "title": f"Economic strategy posture: {context.get('posture', 'balanced').replace('_', ' ')}",
        "evidence": "; ".join(context.get("evidence") or []) or
                    "No Command Center objectives or agreements recorded yet.",
        "action": context.get("policy", "Balance economy, defense and objectives."),
        "benefit": "Aligns economic recommendations with the recorded finishing objective.",
        "risk": "Player objectives and agreements may change; update the Command Center.",
        "confidence": "Moderate" if context.get("evidence") else "Low",
        "stats": {"basis": "observed" if context.get("evidence") else "information gap",
                  "posture": context.get("posture")},
    })
    guarded_conflicts: list[dict] = []
    if recs:
        try:
            from . import command
            recs, guarded_conflicts = command.guard_recommendations(
                campaign_id, recs, state=state, path=path, return_conflicts=True)
        except Exception:                     # noqa: BLE001
            guarded_conflicts = []
    summary = (f"Counted metrics: {len(rows)}  |  Observed identities: "
               f"{rstate['observed_count']}/{len(TRACKED)}  |  Shortage warnings: "
               f"{len(fc['bottlenecks'])}  |  Coverage: {cov['percent']}%  |  Posture: "
               f"{context.get('posture', 'balanced')}")
    return {
        "resource_state": rstate, "forecast": fc, "coverage": cov,
        "strategic": context, "recommendations": recs,
        "guarded_conflicts": guarded_conflicts, "summary": summary,
        "advisory_only": True, "action_taken": "none",
        "basis_note": ("Observed items come from parsed panels or player corrections. Projections "
                       "use observed values and are labelled separately. All recommendations are "
                       "advisory; nothing is started in the game."),
    }


def planning(campaign_id: int, state: dict | None = None, path=None,
             now: datetime | None = None) -> dict:
    return recommendations(campaign_id, state=state, path=path, now=now)


def planning_text(campaign_id: int, state: dict | None = None, path=None,
                  data: dict | None = None) -> str:
    data = data or recommendations(campaign_id, state=state, path=path)
    lines = ["ECONOMIC INTELLIGENCE AND PLANNING", data["summary"], ""]
    lines.extend(data["forecast"]["text"].splitlines())
    lines.extend(["", "ADVISORY ECONOMIC RECOMMENDATIONS (agreement-guarded)"])
    if data["recommendations"]:
        for rec in data["recommendations"][:24]:
            basis = (rec.get("stats") or {}).get("basis", "observed")
            lines.append(f"  [{rec['priority']}] {rec['title']} ({basis})")
            lines.append(f"      Evidence: {rec['evidence']}")
            lines.append(f"      Action: {rec['action']}")
    else:
        lines.append("  No recommendations from current economic knowledge.")
    if data.get("guarded_conflicts"):
        lines.append(f"  {len(data['guarded_conflicts'])} draft recommendation(s) were adjusted "
                     "to respect active agreements or instructions.")
    lines.extend(["", data["basis_note"]])
    return "\n".join(lines)


# ----------------------------------------------------------- dashboard & summary

def market_summary(campaign_id: int, path=None, now: datetime | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    rows = metrics(campaign_id, path=path, now=moment)
    prices: dict[str, dict] = {}
    transactions: list[dict] = []
    for row in rows:
        if row.get("kind") == "market_price":
            prices.setdefault(row["subject"], {})[row["attribute"]] = {
                "value": row.get("numeric"), "value_text": row.get("value"),
                "status": row.get("display_status"), "last_observed_at": row.get("last_observed_at"),
                "confidence": row.get("confidence"),
            }
        elif row.get("kind") == "market_transaction":
            transactions.append(row)
    return {"prices": prices, "transactions": transactions,
            "market_rows": [row for row in rows
                            if row.get("kind") in ("market_price", "market_transaction")],
            "basis": "observed Stock Market records"}


def queues(campaign_id: int, path=None, now: datetime | None = None) -> list[dict]:
    moment = now or datetime.now(timezone.utc)
    return [row for row in metrics(campaign_id, path=path, now=moment)
            if row.get("kind") in ("construction_queue", "unit_production_queue", "research")]


def summary(campaign_id: int, path=None, data: dict | None = None) -> dict:
    data = data or dashboard_state(campaign_id, path=path)
    rstate = data["resource_state"]
    fc = data["forecast"]
    cov = data["coverage"]
    recs = data["recommendations"]
    text = (f"Stockpiles observed: {rstate['fresh_count']}/{len(TRACKED)}  |  "
            f"Shortage warnings: {len(fc['bottlenecks'])}  |  Coverage: {cov['percent']}%  |  "
            f"Confirmed: {cov['confirmed_metrics']}  |  Provisional: {cov['provisional_metrics']}  |  "
            f"Outdated: {cov['outdated_metrics']}  |  Conflicts: {len(data['conflicts'])}  |  "
            f"Posture: {data['strategic'].get('posture', 'balanced').replace('_', ' ')}")
    return {
        "text": text, "observed_identities": rstate["fresh_count"],
        "tracked_identities": len(TRACKED), "shortage_warnings": len(fc["bottlenecks"]),
        "coverage_percent": cov["percent"], "metrics": len(data["metrics"]),
        "confirmed_metrics": cov["confirmed_metrics"],
        "provisional_metrics": cov["provisional_metrics"],
        "outdated_metrics": cov["outdated_metrics"],
        "conflicts": len(data["conflicts"]),
        "recommendations": len(recs),
        "disruptions": len(data["disruptions"]),
        "posture": data["strategic"].get("posture", "balanced"),
    }


def quick_summary(campaign_id: int, path=None, now: datetime | None = None) -> dict:
    """Cheap status summary for live polling (no geography or planner pass)."""
    moment = now or datetime.now(timezone.utc)
    rows = metrics(campaign_id, path=path, now=moment)
    rstate = resource_state(campaign_id, path=path, now=moment, metric_rows=rows)
    fc = forecast(campaign_id, path=path, now=moment, state=rstate, metric_rows=rows)
    open_conflicts = len(conflicts(campaign_id, path=path, open_only=True))
    confirmed = sum(1 for row in rows if row.get("confirmed"))
    provisional = sum(1 for row in rows if row.get("display_status") == "provisional")
    outdated = sum(1 for row in rows if row.get("display_status") == "outdated")
    text = (f"Metrics: {len(rows)}  |  Identities observed: {rstate['fresh_count']}/"
            f"{len(TRACKED)}  |  Shortage warnings: {len(fc['bottlenecks'])}  |  "
            f"Confirmed: {confirmed}  |  Provisional: {provisional}  |  Outdated: {outdated}  |  "
            f"Conflicts: {open_conflicts}")
    return {"metrics": len(rows), "observed_identities": rstate["fresh_count"],
            "shortage_warnings": len(fc["bottlenecks"]), "confirmed": confirmed,
            "provisional": provisional, "outdated": outdated,
            "conflicts": open_conflicts, "text": text}


def dashboard_state(campaign_id: int, state: dict | None = None, path=None,
                    now: datetime | None = None) -> dict:
    """Everything the Economic Intelligence interface needs in one call."""
    moment = now or datetime.now(timezone.utc)
    rows = metrics(campaign_id, path=path, now=moment)
    rstate = resource_state(campaign_id, path=path, now=moment, metric_rows=rows)
    fc = forecast(campaign_id, path=path, now=moment, state=rstate, metric_rows=rows)
    cov = coverage(campaign_id, path=path, now=moment, metric_rows=rows, state=rstate)
    plan = recommendations(campaign_id, state=state, path=path, now=moment,
                           metric_rows=rows, include_context=True)
    # recommendations() recomputes its own forecast/coverage; reuse the shared
    # dashboard values where possible for consistent display.
    plan["forecast"] = fc
    plan["coverage"] = cov
    plan["resource_state"] = rstate
    data = {
        "metrics": rows, "resource_state": rstate, "forecast": fc,
        "coverage": cov, "strategic": plan["strategic"],
        "recommendations": plan["recommendations"],
        "guarded_conflicts": plan.get("guarded_conflicts") or [],
        "history": history(campaign_id, path=path, limit=600),
        "conflicts": conflicts(campaign_id, path=path, open_only=True),
        "disruptions": disruptions(campaign_id, path=path, limit=50),
        "market": market_summary(campaign_id, path=path, now=moment),
        "queues": [row for row in rows if row.get("kind") in (
            "construction_queue", "unit_production_queue", "research")],
        "planning_text": planning_text(campaign_id, state=state, path=path, data=plan),
        "coverage_text": coverage_text(campaign_id, path=path, data=cov),
        "guided_text": guided_collection_text(campaign_id, path=path),
    }
    data["summary"] = summary(campaign_id, path=path, data=data)
    return data
