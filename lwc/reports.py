"""Specialised parsers for Call of War text screens.

Two parsers live here:

* Province Administration: a table of provinces with morale and production.
* Espionage reports: a narrow, scrollable list of short reports.

Both work on OCR text only. They never invent a value: when a field cannot be
read it stays empty and the row is marked incomplete. A report that appears in
several frames is merged once; a report that is cut off at the panel edge stays
marked incomplete instead of being completed from guesswork.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

PCT = re.compile(r"(\d{1,3})\s*%")
NUMBER = re.compile(r"[-+]?\d[\d,.]*")
DATE = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{2,4})\b")
LEVEL = re.compile(r"levels?\s*((?:\d{1,2})(?:\s*(?:,|and|&|-)\s*\d{1,2})*)", re.IGNORECASE)
AMOUNT = re.compile(r"([\d.,]+)\s*(?:units?|resources?|t)?\s*(?:of .*?)?(destroyed|destroy|damaged)",
                    re.IGNORECASE)
MORALE_CHANGE = re.compile(r"morale\s*(?:decreased|reduced|dropped|increased|raised)\s*by\s*(\d{1,3})",
                           re.IGNORECASE)
COUNTRY_LINE = re.compile(r"^(?:country|nation)\s*[:\-]\s*(.+)$", re.IGNORECASE)
PROVINCE_LINE = re.compile(r"^(?:province|target)\s*[:\-]\s*(.+)$", re.IGNORECASE)

RESOURCE_WORDS = ("food", "goods", "metal", "oil", "rare", "money", "manpower")
BUILDING_WORDS = ("barracks", "tank factory", "air base", "naval base", "fortress", "bunker",
                  "recruitment centre", "recruitment center", "industry", "port", "airfield",
                  "railway", "harbour", "harbor", "arsenal")


def _clean(line: str) -> str:
    line = line.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", line).strip()


def _alpha_words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z'\-\.]{1,}", text or "")


def lines(text: str) -> list[str]:
    return [line for line in (_clean(part) for part in (text or "").splitlines()) if line]


def _number(token: str) -> float | None:
    """Read 4,308 and 4.308 and 4308 as the same number.

    Game screens use a thousands separator. A separator followed by exactly three
    digits is a thousands separator, not a decimal point.
    """
    token = token.strip().replace(" ", "")
    if not token or token in {"-", "+"}:
        return None
    sign = -1.0 if token.startswith("-") else 1.0
    unsigned = token.lstrip("+-")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", unsigned):
        return sign * float(re.sub(r"[.,]", "", unsigned))
    if "," in token and "." in token:
        token = token.replace("", "")
        token = token.replace(".", "").replace(",", ".") if token.rfind(",") > token.rfind(".") \
            else token.replace(",", "")
    elif "," in token:
        token = token.replace(",", ".")
    try:
        return float(token)
    except ValueError:
        return None


# ------------------------------------------------------------ province table

def parse_province_admin(text: str) -> list[dict]:
    """Read rows of the Province Administration table from OCR text.

    A row needs a province name and at least one readable number. Morale is the
    percentage on the same line, or on the line just below it (the table is tall,
    so OCR often splits a row into two lines).
    """
    raw_lines = lines(text)
    header_words = {"province", "morale", "production", "daily", "administration", "resource",
                    "buildings", "building", "name", "level", "per", "hour", "income"}
    rows: list[dict] = []
    for index, line in enumerate(raw_lines):
        name_words = [w for w in _alpha_words(line) if len(w) > 2
                      and w.lower() not in RESOURCE_WORDS and w.lower() not in header_words]
        if not name_words:
            continue
        percent = PCT.search(line)
        if percent is None and index + 1 < len(raw_lines):
            # A tall row can put the morale percentage on the next line on its own.
            if re.fullmatch(r"\d{1,3}\s*%", raw_lines[index + 1].strip()):
                percent = PCT.search(raw_lines[index + 1])
        rest = line[:percent.start()] + " " + line[percent.end():] if percent else line
        numbers = [_number(token) for token in NUMBER.findall(rest)]
        numbers = [n for n in numbers if n is not None]
        if percent is None and not numbers:
            continue
        name = " ".join(name_words[:4]).strip()
        if len(name) < 3:
            continue
        # A province name is capitalised. Lowercase noise like "sam ssoem" is not a name.
        if not name[0].isupper():
            continue
        if len(name_words) > 1 and sum(1 for word in name_words[:4] if word[0].isupper()) < 2:
            continue
        morale = int(percent.group(1)) if percent else None
        production = [n for n in numbers if n and abs(n) >= 10][:3]
        money = next((n for n in numbers if n and 0 < abs(n) < 10), None)
        row = {
            "name": name,
            "morale": morale,
            "production": production,
            "money": money,
            "resource": next((w for w in RESOURCE_WORDS
                              if w in line.lower()), None),
            "buildings": [w for w in BUILDING_WORDS if w in line.lower()],
            "raw": line,
            "confidence": 0.75 if morale is not None and production else 0.45,
            "complete": bool(morale is not None and production),
        }
        rows.append(row)
    return _merge_named(rows)


def _merge_named(rows: list[dict]) -> list[dict]:
    """Join rows with the same name (OCR splits one row into several)."""
    merged: dict[str, dict] = {}
    for row in rows:
        key = row["name"].lower()
        if key in merged:
            first = merged[key]
            if first["morale"] is None and row["morale"] is not None:
                first["morale"] = row["morale"]
            for value in row["production"]:
                if value not in first["production"]:
                    first["production"].append(value)
            first["buildings"] = sorted(set(first["buildings"]) | set(row["buildings"]))
            first["complete"] = bool(first["morale"] is not None and first["production"])
            first["confidence"] = max(first["confidence"], row["confidence"])
        else:
            merged[key] = row
    return list(merged.values())


# ------------------------------------------------------------ espionage list

def _report_chunks(text: str, frame: int = 0) -> list[dict]:
    """Split OCR text into report-sized chunks.

    A new chunk starts at a date line or at a line that names a country or a
    province. Short panels often give one report per two or three lines.
    """
    chunks: list[dict] = []
    current: list[str] = []

    def flush():
        if current:
            joined = " ".join(current)
            if len(joined) > 12:
                chunks.append({"text": joined, "lines": list(current), "frame": frame,
                               "date": _date_in(joined)})
            current.clear()

    for line in lines(text):
        starts = bool(DATE.search(line)) or bool(COUNTRY_LINE.match(line)) or \
            bool(PROVINCE_LINE.match(line)) or line.lower().startswith(("espionage", "report"))
        if starts and current:
            flush()
        current.append(line)
    flush()
    return chunks


def _name_lines(lines: list[str]) -> list[str]:
    """Lines that look like a country or province name, not a report sentence."""
    out = []
    for line in lines:
        cleaned = line.strip(" -:|\u00b7[](){},.;")
        if not cleaned or len(cleaned) > 40:
            continue
        lowered = cleaned.lower()
        if DATE.search(cleaned) or any(word in lowered for word in (
                "building", "morale", "destroyed", "damaged", "units", "level", "spy",
                "mission", "espionage", "report", "resource", "infrastructure", "captured",
                "failed", "successful", "found")):
            continue
        if re.fullmatch(r"[A-Za-z][A-Za-z'’\-.]*(?:\s+(?:of|the|and)?\s*[A-Za-z][A-Za-z'’\-.]*){0,3}",
                        cleaned) and not re.search(r"\d", cleaned):
            out.append(cleaned)
    return out


def _date_in(text: str) -> str | None:
    match = DATE.search(text)
    if not match:
        return None
    day, month, year = match.groups()
    year = year if len(year) == 4 else f"20{year}"
    return f"{year}-{int(month):02d}-{int(day):02d}"


def parse_espionage(text: str, frame: int = 0) -> list[dict]:
    """Extract report fields from one frame of the espionage panel."""
    out: list[dict] = []
    for chunk in _report_chunks(text, frame):
        body = chunk["text"]
        country = None
        province = None
        country_match = COUNTRY_LINE.search(body)
        province_match = PROVINCE_LINE.search(body)
        if country_match:
            country = _clean(country_match.group(1))[:60]
        if province_match:
            province = _clean(province_match.group(1))[:60]
        if province is None:
            # The panel writes the country on one line and the province below it.
            names = _name_lines(chunk.get("lines") or [body])
            if len(names) >= 2:
                country = country or names[0]
                province = names[1]
            elif len(names) == 1:
                province = names[0]
            # No name line means the report was cut by the panel edge. Leave both empty
            # instead of taking the first words of a sentence as a country.
        levels: list[int] = []
        for group in LEVEL.findall(body):
            levels.extend(int(number) for number in re.findall(r"\d{1,2}", group))
        levels = sorted(set(levels))
        destroyed = None
        amount = AMOUNT.search(body)
        if amount:
            destroyed = {"amount": _number(amount.group(1)), "action": amount.group(2).lower()}
        morale_change = MORALE_CHANGE.search(body)
        action = None
        lowered = body.lower()
        for phrase in ("morale decreased", "morale increased", "resource destroyed",
                       "building destroyed", "infrastructure damaged", "spy captured",
                       "mission failed", "mission successful"):
            if phrase in lowered:
                action = phrase
                break
        if not (levels or destroyed or morale_change or action):
            continue
        out.append({
            "frame": chunk["frame"],
            "date": chunk["date"],
            "country": country,
            "province": province,
            "levels": levels,
            "destroyed": destroyed,
            "morale_change": int(morale_change.group(1)) if morale_change else None,
            "action": action,
            "text": body,
            "complete": bool(country and province),
            "confidence": 0.7 if (country and province) else 0.4,
        })
    return out


def _signature(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {" ".join(words[i:i + 3]) for i in range(max(0, len(words) - 2))}


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    first, second = _signature(a), _signature(b)
    if first and second:
        jaccard = len(first & second) / len(first | second)
    else:
        jaccard = 0.0
    return max(jaccard, SequenceMatcher(None, a.lower(), b.lower()).ratio())


def merge_reports(fragments: list[dict], threshold: float = 0.55) -> list[dict]:
    """Combine the same report seen in several frames, and drop duplicates.

    Fragments are matched on country, province, date and text overlap. A merged
    report keeps every source frame, so the evidence stays complete.
    """
    merged: list[dict] = []
    for fragment in fragments:
        match = None
        for existing in merged:
            if fragment["country"] and existing["country"] and \
                    fragment["country"].lower() != existing["country"].lower():
                continue
            if fragment["province"] and existing["province"] and \
                    fragment["province"].lower() != existing["province"].lower():
                continue
            if fragment["date"] and existing["date"] and fragment["date"] != existing["date"]:
                continue
            if similarity(fragment["text"], existing["text"]) >= threshold:
                match = existing
                break
        if match is None:
            merged.append(dict(fragment, frames=[fragment.get("frame")], duplicates=0))
            continue
        match["duplicates"] += 1
        if fragment.get("frame") not in match["frames"]:
            match["frames"].append(fragment.get("frame"))
        if len(fragment["text"]) > len(match["text"]):
            match["text"] = fragment["text"]
        for key in ("country", "province", "date", "action"):
            if not match.get(key) and fragment.get(key):
                match[key] = fragment[key]
        match["levels"] = sorted(set(match["levels"]) | set(fragment["levels"]))
        match["morale_change"] = match["morale_change"] or fragment["morale_change"]
        match["destroyed"] = match["destroyed"] or fragment["destroyed"]
        match["complete"] = bool(match["country"] and match["province"])
        match["confidence"] = max(match["confidence"], fragment["confidence"])
        match["partial"] = "partial" in match or "partial" in fragment
    return merged


def reconstruct_espionage(frames: list[str]) -> list[dict]:
    """Turn the OCR text of several frames into one de-duplicated report list."""
    fragments: list[dict] = []
    for index, text in enumerate(frames):
        fragments.extend(parse_espionage(text, frame=index + 1))
    reports = merge_reports(fragments)
    # A report cut by the panel edge has no country or province; keep it, but mark it.
    for report in reports:
        report.setdefault("partial", not report["complete"])
    return reports


def report_records(reports: list[dict], source: str = "", observed_at: str | None = None) -> list[dict]:
    """Convert parsed reports into intel rows for the campaign store."""
    out = []
    for report in reports:
        if not (report.get("country") or report.get("province")):
            continue
        subject = report.get("province") or report.get("country") or "unknown"
        pieces = []
        if report.get("levels"):
            pieces.append("building levels " + ", ".join(str(level) for level in report["levels"]))
        if report.get("destroyed"):
            pieces.append(f"{report['destroyed']['amount']} destroyed")
        if report.get("morale_change"):
            pieces.append(f"morale changed by {report['morale_change']}")
        if report.get("action"):
            pieces.append(report["action"])
        out.append({
            "category": "foreign",
            "kind": "espionage",
            "subject": subject,
            "attribute": report.get("country") or "",
            "value": "; ".join(pieces) or report["text"][:200],
            "confidence": report.get("confidence", 0.5),
            "evidence_class": "observed",
            "observed_at": observed_at,
            "report_date": report.get("date"),
            "source": source,
            "screen": "espionage",
            "notes": "incomplete: the panel edge cut this report" if report.get("partial") else "",
            "data": {"levels": report.get("levels"), "morale_change": report.get("morale_change"),
                     "destroyed": report.get("destroyed"), "frames": report.get("frames")},
        })
    return out


def province_records(rows: list[dict], source: str = "", observed_at: str | None = None,
                     owner: str = "") -> list[dict]:
    """Convert province table rows into intel rows."""
    out = []
    for row in rows:
        name = row["name"]
        if row.get("morale") is not None:
            out.append({
                "category": "domestic", "kind": "province", "subject": name,
                "attribute": "morale", "value": f"{row['morale']}%",
                "numeric": float(row["morale"]),
                "confidence": row["confidence"], "evidence_class": "observed",
                "observed_at": observed_at, "source": source, "screen": "province_admin",
                "data": {"raw": row["raw"]},
            })
        if row.get("production"):
            out.append({
                "category": "domestic", "kind": "production", "subject": name,
                "attribute": "per hour",
                "value": ", ".join(f"{value:,.0f}" for value in row["production"]),
                "numeric": row["production"][0],
                "confidence": row["confidence"], "evidence_class": "observed",
                "observed_at": observed_at, "source": source, "screen": "province_admin",
                "data": {"values": row["production"], "owner": owner},
            })
        if row.get("buildings"):
            out.append({
                "category": "domestic", "kind": "building", "subject": name,
                "attribute": "seen", "value": ", ".join(row["buildings"]),
                "confidence": row["confidence"], "evidence_class": "observed",
                "observed_at": observed_at, "source": source, "screen": "province_admin",
            })
    return out


# ------------------------------------------------- diplomacy, battles and standings

_RELATIONS = {
    "war": "War", "at war": "War", "peace": "Peace", "right of way": "Right of Way",
    "shared map": "Shared Map", "shared intelligence": "Shared Intelligence",
    "coalition": "Coalition", "coalition member": "Coalition",
    "alliance": "Alliance", "allied": "Alliance", "ally": "Alliance",
}
_RELATION_PATTERN = "|".join(sorted((re.escape(word) for word in _RELATIONS),
                                     key=len, reverse=True))
_NAMED_RELATION = re.compile(
    rf"^\s*(?:(?:relation|diplomacy|status)\s*[:\-]\s*)?"
    rf"(?P<nation>[A-Z][A-Za-z0-9'’.\-]*(?:\s+[A-Za-z0-9'’.\-]+){{0,4}}?)\s*[:\-|]\s*"
    rf"(?P<relation>{_RELATION_PATTERN})\s*$", re.I)
_RELATION_FIRST = re.compile(
    rf"^\s*(?P<relation>{_RELATION_PATTERN})\s*[:\-|]\s*"
    rf"(?P<nation>[A-Z][A-Za-z0-9'’.\-]*(?:\s+[A-Za-z0-9'’.\-]+){{0,4}})\s*$", re.I)
_MEMBER_LIST = re.compile(
    r"^\s*(?P<kind>coalition|alliance)\s*(?:members?|nations?)?\s*[:\-|]\s*(?P<names>.+)$",
    re.I)
_BATTLE_OUTCOME = re.compile(
    r"(?i)\b(attacker\s+won|defender\s+won|victory|defeat|draw|won|lost)\b")
_BATTLE_FIELD = re.compile(
    r"(?i)^\s*(?P<key>attacker|defender|province|location|outcome|result|"
    r"losses|casualties|damage)\s*[:\-|]\s*(?P<value>.+?)\s*$")
_RANK_LINE = re.compile(
    r"(?i)^\s*(?P<key>rank|victory\s+points?|vp|points?|score)\s*[:#\-|]?\s*"
    r"(?P<value>[\d,]+(?:\.\d+)?)\s*$")
_NAMED_LINE = re.compile(
    r"(?i)^\s*(?P<key>nation|player|country|username)\s*[:\-|]\s*(?P<value>[^\d].{1,60})$")


def _relation_name(value: str) -> str:
    return _RELATIONS.get(" ".join(str(value or "").lower().split()), "")


def parse_diplomacy_records(text: str, source: str = "", observed_at: str | None = None,
                            screen: str = "diplomacy") -> list[dict]:
    """Read explicit relation rows and coalition/alliance member lists.

    Only lines with a named nation and an explicit relation are accepted; a bare
    word like "War" is never turned into a relation with an invented nation.
    """
    out: list[dict] = []
    for line in lines(text):
        match = _NAMED_RELATION.match(line)
        if match:
            relation = _relation_name(match.group("relation"))
            nation = _clean(match.group("nation")).strip(" :-|")
            if relation and nation and len(nation) >= 2:
                out.append({
                    "category": "foreign", "kind": "diplomacy", "subject": nation[:80],
                    "attribute": "relation", "value": relation,
                    "confidence": 0.78, "evidence_class": "observed",
                    "observed_at": observed_at, "source": source, "screen": screen,
                    "notes": "explicit diplomacy panel line", "data": {"raw": line[:200]},
                })
            continue
        match = _RELATION_FIRST.match(line)
        if match:
            relation = _relation_name(match.group("relation"))
            nation = _clean(match.group("nation")).strip(" :-|")
            if relation and nation and len(nation) >= 2:
                out.append({
                    "category": "foreign", "kind": "diplomacy", "subject": nation[:80],
                    "attribute": "relation", "value": relation,
                    "confidence": 0.75, "evidence_class": "observed",
                    "observed_at": observed_at, "source": source, "screen": screen,
                    "notes": "explicit relation line", "data": {"raw": line[:200]},
                })
            continue
        match = _MEMBER_LIST.match(line)
        if match:
            relation = _relation_name(match.group("kind"))
            names = _clean(match.group("names"))
            for part in re.split(r"[,;]", names):
                nation = part.strip(" :-|[]()")
                if len(nation) < 2 or len(nation) > 60:
                    continue
                if not re.search(r"[A-Za-z]", nation):
                    continue
                out.append({
                    "category": "foreign", "kind": "diplomacy", "subject": nation,
                    "attribute": "relation", "value": relation or "Coalition",
                    "confidence": 0.7, "evidence_class": "observed",
                    "observed_at": observed_at, "source": source, "screen": screen,
                    "notes": "explicit coalition or alliance member list",
                    "data": {"raw": line[:200]},
                })
    return out


def parse_battle_records(text: str, source: str = "", observed_at: str | None = None,
                         screen: str = "combat_report") -> list[dict]:
    """Read explicit battle report fields without inventing missing values."""
    outcome = None
    fields: dict[str, str] = {}
    for line in lines(text):
        field = _BATTLE_FIELD.match(line)
        if field:
            key = field.group("key").lower()
            value = _clean(field.group("value"))
            if key in ("outcome", "result"):
                found = _BATTLE_OUTCOME.search(value)
                outcome = outcome or (found.group(1) if found else value)
            else:
                fields[key] = value
            continue
        if outcome is None:
            found = _BATTLE_OUTCOME.search(line)
            if found and any(word in line.lower() for word in
                             ("battle", "combat", "report", "victory", "defeat", "draw")):
                outcome = found.group(1)
    if not outcome and not fields:
        return []
    subject = (fields.get("province") or fields.get("location")
               or fields.get("attacker") or fields.get("defender") or "Battle report")
    subject = _clean(subject)[:80] or "Battle report"
    outcome_text = _clean(outcome).title() if outcome else "Reported"
    losses = fields.get("losses") or fields.get("casualties") or ""
    pieces = [outcome_text]
    if losses:
        pieces.append(f"losses {losses}")
    if fields.get("attacker"):
        pieces.append(f"attacker {fields['attacker']}")
    if fields.get("defender"):
        pieces.append(f"defender {fields['defender']}")
    return [{
        "category": "historical", "kind": "battle", "subject": subject,
        "attribute": "outcome", "value": "; ".join(pieces)[:400],
        "confidence": 0.7 if outcome else 0.55, "evidence_class": "observed",
        "observed_at": observed_at, "source": source, "screen": screen,
        "notes": "explicit battle report fields", "data": {"raw_fields": fields,
                                                            "outcome": outcome_text},
    }]


def parse_standings_records(text: str, source: str = "", observed_at: str | None = None,
                            screen: str = "victory_points") -> list[dict]:
    """Read explicit rank, victory-point and score lines from standings panels."""
    subject = ""
    values: list[tuple[str, str]] = []
    for line in lines(text):
        named = _NAMED_LINE.match(line)
        if named:
            subject = _clean(named.group("value"))[:80] or subject
            continue
        found = _RANK_LINE.match(line)
        if found:
            key = found.group("key").lower()
            value = found.group("value").replace(",", "")
            if "rank" in key:
                attribute = "rank"
            elif "victory" in key or key in ("vp", "points", "point"):
                attribute = "victory_points"
            else:
                attribute = "score"
            values.append((attribute, value))
    if not values:
        return []
    subject = subject or "Standings"
    out = []
    for attribute, value in values:
        try:
            numeric = float(value)
        except ValueError:
            continue
        out.append({
            "category": "historical", "kind": "report", "subject": subject,
            "attribute": attribute, "value": value, "numeric": numeric,
            "confidence": 0.72, "evidence_class": "observed",
            "observed_at": observed_at, "source": source, "screen": screen,
            "notes": "explicit standings panel line", "data": {"raw": value},
        })
    return out
