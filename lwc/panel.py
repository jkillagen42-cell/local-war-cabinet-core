"""Panel-first reading of game screenshots.

Open game panels (Province Administration, Armies, Reports, Stock Market) are
large light rectangles on a darker map. This module finds that rectangle,
reads its dark title strip and its light body with Tesseract word boxes, and
rebuilds the Province Administration table from row and column positions.

No model call. No new dependency. Unreadable rows are left out; nothing is
invented.
"""
from __future__ import annotations

import re
from PIL import Image, ImageOps

from . import ocr, validation

PANEL_GRID = 96
PANEL_MIN_LUMA = 170        # light panel pixels on the 0-255 grey scale
PANEL_MIN_FRACTION = 0.03   # the bright area must cover 3% of the window
WORD_MIN_CONF = 35.0
LAYOUT_SCALE = 2.0
TITLE_SCALE = 2.0

# Column bands as a fraction of the panel width. Tuned on the 1908 x 951
# Province Administration panel and tolerant to window size changes.
NAME_BAND = (0.045, 0.148)
LEVEL_BAND = (0.148, 0.195)
PROD_BAND = (0.19, 0.335)
MORALE_BAND = (0.32, 0.40)

HEADER_HEIGHT = 60          # panel-relative y above this is tabs/header, not a row
ROW_NAME_TOLERANCE = 14     # words this close in y are on the same text line
ROW_VALUE_TOLERANCE = 34    # values this close in y belong to the province name
MIN_TABLE_ROWS = 2

MORALE_TOKEN = re.compile(r"^(\d{1,3})%$")
NUMBER_TOKEN = re.compile(r"^[+\-]?\d[\d.,]*$")
US_STATE = re.compile(r"^\([A-Z]{2}\)$")
ARMY_ID_TOKEN = re.compile(r"^[Xx]\s*(\d{1,4})$")
ARMY_FRACTION = re.compile(r"^(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)$")
ARMY_PERCENT = re.compile(r"^(\d{1,3})%$")
ARMY_TIMER = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")
ARMY_STATUS_WORDS = ("UNDER ATTACK", "REFUELING", "MOVING", "IDLE", "RETURNING",
                     "GARRISON", "PATROL", "DEFENDING")


def _army_number(text: str) -> float | None:
    try:
        return float(text.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def _army_timer_seconds(text: str) -> int | None:
    match = ARMY_TIMER.search(text or "")
    if not match:
        return None
    hours, minutes, seconds = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


def _army_text_token(text: str, allow_parentheses: bool = False) -> bool:
    token = (text or "").strip()
    if len(token) < 2:
        return False
    if token.startswith("(") and token.endswith(")"):
        return bool(allow_parentheses) and len(token) <= 18 and token[1:-1].isalnum()
    allowed = "'-.-"
    core = "".join(ch for ch in token if ch.isalpha() or ch in allowed)
    if len(core) < 2 or not core[0].isalpha():
        return False
    return all(ch.isalnum() or ch in allowed for ch in token)


def _cell_ocr(image, panel_box, x0: float, x1: float, y0: float, y1: float,
              tesseract_cmd: str = "tesseract", whitelist: str | None = None,
              scales: tuple[float, ...] = (4.0, 6.0)) -> list[str]:
    """Read one small table cell from the original image at several scales."""
    if image is None or panel_box is None:
        return []
    left, top, right, bottom = panel_box
    box = (max(0, int(left + x0)), max(0, int(top + y0)),
           min(image.width, int(left + x1)), min(image.height, int(top + y1)))
    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
        return []
    try:
        crop = image.crop(box)
    except Exception:                     # noqa: BLE001 - a failed crop is not fatal
        return []
    texts = []
    for scale in scales:
        text = ocr.read_text(crop, tesseract_cmd, psm=7, scale=scale,
                             invert=False, whitelist=whitelist)
        text = " ".join((text or "").split())
        if text:
            texts.append(text)
    return texts


def _resolve_speed(raw_text: str, anchor_y: float, image, panel_box,
                   tesseract_cmd: str = "tesseract") -> tuple[float | None, str, list[str]]:
    """Cross-check the speed cell with a high-resolution cell read.

    An implausible join (103) or a missing number is re-read from the cell. If
    two plausible values disagree, the better cell read is kept but explicitly
    flagged as uncertain and noted; it is never changed silently. Conflicting
    cell passes leave the value blank.
    """
    value, status, note = validation.parse_speed_text(raw_text)
    if image is None or panel_box is None:
        if status == "ok":
            return value, "", []
        return None, note, ["speed"] if status == "invalid" else []
    notes: list[str] = []
    if status == "invalid" and note:
        notes.append(note)
    # Tight cell crop excludes the unit icon just left of the number.
    texts = _cell_ocr(image, panel_box, 410, 458, anchor_y - 34, anchor_y - 10,
                      tesseract_cmd, whitelist="0123456789.", scales=(4.0,))
    if status != "ok":
        # A second vertical window catches rows where the first crop cuts a glyph.
        texts += _cell_ocr(image, panel_box, 410, 458, anchor_y - 36, anchor_y - 8,
                           tesseract_cmd, whitelist="0123456789.", scales=(4.0,))
    candidates: dict[float, list[str]] = {}
    for text in texts:
        parsed, parsed_status, _parsed_note = validation.parse_speed_text(text)
        if parsed_status == "ok" and parsed is not None:
            candidates.setdefault(parsed, []).append(text)
    if len(candidates) == 1:
        winner = next(iter(candidates))
        reads = candidates[winner]
        if status == "ok" and value is not None:
            if abs(value - winner) < 1e-9:
                return winner, "", []
            # Two plausible readings disagree: do not silently pick one. Keep it
            # blank and flagged so the player can verify and edit it by hand.
            notes.append(f"speed conflict: list OCR '{raw_text}' vs cell '{reads[0]}'; "
                         "left blank until verified")
            return None, "; ".join(notes), ["speed"]
        if status == "invalid":
            notes.append(f"speed cell re-read '{raw_text}' as '{reads[0]}'")
            return winner, "; ".join(notes), ([] if len(reads) >= 2 else ["speed"])
        if len(reads) >= 2:
            notes.append(f"speed cell read as '{reads[0]}'")
            return winner, "; ".join(notes), []
        notes.append(f"speed cell suggests '{reads[0]}' but only one read agreed; left blank")
        return None, "; ".join(notes), ["speed"]
    if len(candidates) > 1:
        options = ", ".join(f"{item:g}" for item in sorted(candidates))
        notes.append(f"speed cell gives conflicting values ({options}); left blank")
    elif texts:
        notes.append(f"speed cell text was still invalid ('{texts[0][:20]}'); left blank")
    elif status == "ok":
        return value, "", []
    else:
        notes.append("speed cell could not be re-read; left blank")
    return None, "; ".join(notes), ["speed"]


def _resolve_health(initial_text: str, anchor_y: float, image, panel_box,
                    tesseract_cmd: str = "tesseract") -> tuple[dict, str, list[str]]:
    """Validate health and re-read one cell without guessing missing decimals."""
    parsed = validation.parse_health_text(initial_text)
    notes: list[str] = []
    uncertain: list[str] = []
    if parsed["status"] == "ok":
        return parsed, "", []
    if parsed["status"] == "invalid" and parsed.get("note"):
        notes.append(parsed["note"])
    texts = _cell_ocr(image, panel_box, 315, 405, anchor_y - 38, anchor_y - 8,
                      tesseract_cmd, whitelist="0123456789./%")
    valid: dict[tuple, dict] = {}
    invalid_texts: list[str] = []
    for text in texts:
        item = validation.parse_health_text(text)
        if item["status"] == "ok":
            key = (item.get("health_current"), item.get("health_max"),
                   item.get("health_percent"))
            valid.setdefault(key, item)
        elif item["status"] == "invalid":
            invalid_texts.append(text)
    if len(valid) == 1:
        winner = next(iter(valid.values()))
        if winner.get("health_current") is not None and winner.get("health_max") is not None:
            shown = f"{winner['health_current']:g}/{winner['health_max']:g}"
        else:
            shown = f"{winner.get('health_percent'):g}%"
        if initial_text:
            notes.append(f"health cell re-read as '{shown}'")
        else:
            notes.append(f"health cell read as '{shown}'")
        return winner, "; ".join(notes), []
    if len(valid) > 1:
        notes.append("health cell gives conflicting values; left blank")
        uncertain.append("health")
    elif invalid_texts:
        sample = invalid_texts[0]
        if sample not in notes:
            notes.append(f"health OCR '{sample[:30]}' is not a valid current/max pair; "
                         "left blank instead of guessing a decimal")
        uncertain.append("health")
    else:
        notes.append("health not readable; left blank")
        uncertain.append("health")
    return {"health_current": None, "health_max": None, "health_percent": None}, \
        "; ".join(notes), uncertain


def army_rows(words: list[dict], panel_box: tuple[int, int, int, int] | None = None,
              image=None, tesseract_cmd: str = "tesseract") -> tuple[list[dict], dict]:
    """Rebuild rows from the ARMIES list panel.

    Only values that appear in the panel are returned: army ID, name, unit
    fraction, health, speed, visible percent, visible numeric column, location,
    movement destination, timer and order/combat status. Unit type details and
    levels are not shown in this list, so they stay unknown and are requested
    separately by the advisor.
    """
    info = {"status": "unreadable", "rows": 0, "reason":
            "Army panel found, but no army rows were readable."}
    if not words:
        return [], info
    anchors = []
    for word in words:
        match = ARMY_ID_TOKEN.match((word.get("text") or "").strip())
        if match and word["x"] < 160 and word["y"] >= 40:
            anchors.append((word, match.group(1)))
    if not anchors:
        return [], info
    anchors.sort(key=lambda item: item[0]["y"])
    rows_out = []
    for index, (anchor, army_id) in enumerate(anchors):
        anchor_y = anchor["y"]
        upper = anchor_y - 44
        lower = anchor_y + 26
        if index > 0:
            upper = max(upper, anchors[index - 1][0]["y"] + 26)
        if index + 1 < len(anchors):
            lower = min(lower, (anchor_y + anchors[index + 1][0]["y"]) / 2 - 8)
        row_words = [word for word in words
                     if upper <= word["y"] <= lower
                     and not (word is anchor or (ARMY_ID_TOKEN.match((word.get("text") or "").strip())
                                                 and word["x"] < 160 and word is not anchor))]
        row_words.sort(key=lambda word: (word["y"], word["x"]))

        def band(x0: float, x1: float) -> list[dict]:
            return [word for word in row_words if x0 <= word["x"] < x1]

        def lines(found: list[dict], tolerance: float = 9.0) -> list[dict]:
            grouped: list[dict] = []
            for word in sorted(found, key=lambda item: (item["y"], item["x"])):
                centre = word["y"] + word["h"] / 2.0
                for line in grouped:
                    if abs(centre - line["centre"]) <= tolerance:
                        line["words"].append(word)
                        line["centre"] = sum(w["y"] + w["h"] / 2.0
                                             for w in line["words"]) / len(line["words"])
                        break
                else:
                    grouped.append({"centre": centre, "words": [word]})
            ordered: list[dict] = []
            for line in sorted(grouped, key=lambda item: item["centre"]):
                ordered.extend(sorted(line["words"], key=lambda item: item["x"]))
            return ordered

        army_name_stop = {"armies", "army", "idle", "moving", "refueling", "under",
                          "status", "id", "x"}
        name_parts = []
        for word in lines(band(132, 265)):
            text = (word.get("text") or "").strip()
            if not _army_text_token(text) or text.lower() in army_name_stop:
                continue
            if any(ch.isdigit() for ch in text) and not any(ch.isalpha() for ch in text):
                continue
            if float(word.get("conf") or 70) < 55:
                continue
            name_parts.append(text)
        name = " ".join(name_parts).strip()

        fraction_text = ""
        health_current = health_max = None
        health_pct = None
        speed = None
        condition_percent = None
        strength_value = None
        uncertain_fields: list[str] = []
        ocr_notes: list[str] = []
        fraction_words = sorted(band(245, 320), key=lambda w: w["x"])
        fraction_join = " ".join((w.get("text") or "").strip() for w in fraction_words)
        for token in re.findall(r"\d+\s*/\s*\d+", fraction_join):
            fraction_text = token.replace(" ", "")
            break
        unit_count = unit_capacity = None
        if fraction_text:
            match = ARMY_FRACTION.match(fraction_text)
            if match:
                unit_count = float(match.group(1))
                unit_capacity = float(match.group(2))
        health_words = sorted(band(315, 405), key=lambda w: w["x"])
        health_join = " ".join((w.get("text") or "").strip() for w in health_words)
        health_data, health_note, health_uncertain = _resolve_health(
            health_join, anchor_y, image, panel_box, tesseract_cmd)
        health_current = health_data.get("health_current")
        health_max = health_data.get("health_max")
        health_pct = health_data.get("health_percent")
        if health_note:
            ocr_notes.append(health_note)
        uncertain_fields.extend(health_uncertain)
        speed_raw = ""
        speed_words = sorted(band(400, 465), key=lambda w: w["x"])
        numeric_word = next((w for w in speed_words
                             if re.search(r"\d", (w.get("text") or ""))), None)
        if numeric_word is not None:
            speed_raw = (numeric_word.get("text") or "").strip()
        elif speed_words:
            speed_raw = (speed_words[0].get("text") or "").strip()
        speed, speed_note, speed_uncertain = _resolve_speed(
            speed_raw, anchor_y, image, panel_box, tesseract_cmd)
        if speed_note:
            ocr_notes.append(speed_note)
        uncertain_fields.extend(speed_uncertain)
        for word in band(455, 540):
            match = ARMY_PERCENT.match((word.get("text") or "").strip())
            if match:
                condition_percent = float(match.group(1))
                break
        for word in band(540, 610):
            text = (word.get("text") or "").strip()
            if re.fullmatch(r"\d+(?:\.\d+)?", text):
                strength_value = _army_number(text)
                break

        location_parts = []
        for word in lines(band(590, 730)):
            text = (word.get("text") or "").strip()
            if not _army_text_token(text, allow_parentheses=True):
                continue
            if float(word.get("conf") or 70) < 58:
                continue
            if not (text[0].isupper() or text.startswith("(")):
                continue
            location_parts.append(text)
        location = " ".join(location_parts).strip()

        status_words = [word for word in row_words if word["x"] >= 730]
        status_text = " ".join((word.get("text") or "").strip()
                              for word in sorted(status_words, key=lambda w: (w["y"], w["x"])))
        upper_status = status_text.upper()
        status = ""
        for candidate in ARMY_STATUS_WORDS:
            if candidate in upper_status:
                status = candidate
                break
        arrival_text = ""
        match = ARMY_TIMER.search(status_text)
        if match:
            arrival_text = match.group(0)
        arrival_seconds = _army_timer_seconds(arrival_text)
        destination_parts = []
        for word in sorted(status_words, key=lambda w: (w["y"], w["x"])):
            text = (word.get("text") or "").strip()
            if "(" in text or ")" in text:
                destination_parts.append(text)
        destination = " ".join(destination_parts).replace("(", "").replace(")", "").strip()
        if destination and destination.upper() in (status, ""):
            destination = ""

        confs = [float(word.get("conf") or word.get("confidence") or 70)
                 for word in row_words if word.get("text")]
        confidence = round(min(0.95, max(0.4, (sum(confs) / len(confs)) / 100.0)), 2) if confs else 0.6
        if name and army_id:
            confidence = max(confidence, 0.75)
        uncertain_fields = list(dict.fromkeys(uncertain_fields))
        if uncertain_fields:
            confidence = round(max(0.35, confidence - 0.06 * len(uncertain_fields)), 2)
        row = {
            "army_id": army_id,
            "army_ref": f"X{army_id}",
            "name": name or f"Army {army_id}",
            "unit_fraction_text": fraction_text,
            "unit_count": unit_count,
            "unit_capacity": unit_capacity,
            "health_current": health_current,
            "health_max": health_max,
            "health_percent": health_pct,
            "speed": speed,
            "condition_percent": condition_percent,
            "strength_value": strength_value,
            "location": location,
            "destination": destination,
            "arrival_text": arrival_text,
            "arrival_seconds": arrival_seconds,
            "status": status,
            "unit_types": [],
            "uncertain_fields": uncertain_fields,
            "ocr_notes": "; ".join(dict.fromkeys(ocr_notes)),
            "confidence": confidence,
        }
        rows_out.append(row)
    if rows_out:
        info = {"status": "read", "rows": len(rows_out), "reason": ""}
    return rows_out, info

# Words from titles, tabs, buttons and status labels. They are never province names.
NAME_STOP = {
    "provinces", "province", "administration", "tration", "build", "queue", "buildings",
    "building", "governor", "active", "premium", "options", "settings", "confirm", "cancel",
    "close", "back", "next", "previous", "more", "less", "filters", "items", "armies", "army",
    "stock", "market", "reports", "report", "espionage", "spies", "spy", "missions", "mission",
    "intelligence", "political", "relations", "all", "offers", "trades", "current", "executed",
    "orders", "buy", "sell", "food", "goods", "metal", "oil", "rare", "money", "manpower",
    "morale", "production", "daily", "hour", "resource", "resources", "name", "level",
    "division", "regiment", "squadron", "idle", "moving", "refueling", "attack", "under",
    "world", "news", "newspaper", "diplomacy", "coalition", "alliance", "research", "victory",
    "points", "ranking", "war", "peace", "trade", "map", "day", "time", "speed", "split",
    "return", "home", "profile", "menu", "game", "shop", "gold", "player", "nation", "country",
}


def find_panel(image: Image.Image, threshold: int = PANEL_MIN_LUMA,
               min_fraction: float = PANEL_MIN_FRACTION) -> dict | None:
    """Find the largest light panel rectangle with a cheap coarse grid scan.

    Returns {"box": (left, top, right, bottom), "fraction": bright area share} or None.
    """
    grey = image.convert("L")
    width, height = grey.size
    if width < 64 or height < 64:
        return None
    grid_w = PANEL_GRID
    grid_h = max(1, round(PANEL_GRID * height / width))
    data = grey.resize((grid_w, grid_h), Image.BOX).tobytes()
    mask = [value >= threshold for value in data]
    total = grid_w * grid_h
    seen = [False] * total
    best: list[int] | None = None
    for start in range(total):
        if not mask[start] or seen[start]:
            continue
        stack = [start]
        seen[start] = True
        cells: list[int] = []
        while stack:
            current = stack.pop()
            cells.append(current)
            cx, cy = current % grid_w, current // grid_w
            for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if 0 <= nx < grid_w and 0 <= ny < grid_h:
                    neighbour = ny * grid_w + nx
                    if mask[neighbour] and not seen[neighbour]:
                        seen[neighbour] = True
                        stack.append(neighbour)
        if best is None or len(cells) > len(best):
            best = cells
    if not best or len(best) < total * min_fraction:
        return None
    xs = [cell % grid_w for cell in best]
    ys = [cell // grid_w for cell in best]
    box = (max(0, min(xs) * width // grid_w), max(0, min(ys) * height // grid_h),
           min(width, (max(xs) + 1) * width // grid_w),
           min(height, (max(ys) + 1) * height // grid_h))
    if box[2] - box[0] < 80 or box[3] - box[1] < 80:
        return None
    return {"box": box, "fraction": round(len(best) / total, 3)}


def words_to_text(words: list[dict]) -> str:
    """Join word boxes into lines of text, left to right, top to bottom."""
    if not words:
        return ""
    rows: list[dict] = []
    for word in sorted(words, key=lambda item: (item["y"] + item["h"] / 2, item["x"])):
        centre = word["y"] + word["h"] / 2
        placed = False
        for row in rows:
            if abs(centre - row["centre"]) <= max(8.0, 0.6 * max(word["h"], row["height"])):
                row["words"].append(word)
                count = len(row["words"])
                row["centre"] = (row["centre"] * (count - 1) + centre) / count
                row["height"] = max(row["height"], word["h"])
                placed = True
                break
        if not placed:
            rows.append({"centre": centre, "height": word["h"], "words": [word]})
    rows.sort(key=lambda row: row["centre"])
    return "\n".join(" ".join(word["text"] for word in sorted(row["words"], key=lambda w: w["x"]))
                     for row in rows)


def read_panel(image: Image.Image, tesseract_cmd: str = "tesseract") -> dict | None:
    """Read an open panel: title strip (light text on dark bar) and light body."""
    found = find_panel(image)
    if not found:
        return None
    left, top, right, bottom = found["box"]
    strip_top = max(0, top - 52)
    strip_bottom = max(strip_top + 8, top - 2)
    title = ""
    try:
        strip = image.crop((left, strip_top, right, strip_bottom))
        title = ocr.read_text(strip, tesseract_cmd, psm=7, scale=TITLE_SCALE, invert=True)
    except Exception:                      # noqa: BLE001 - a failed title strip is not fatal
        title = ""
    body = image.crop((left, top, right, bottom))
    words = ocr.word_boxes(body, tesseract_cmd, psm=11, scale=LAYOUT_SCALE,
                           invert=False, min_conf=WORD_MIN_CONF)
    return {
        "box": found["box"],
        "fraction": found["fraction"],
        "title": " ".join(title.split()),
        "words": words,
        "text": words_to_text(words),
        "size": (right - left, bottom - top),
    }


def _clean_name_token(text: str, first: bool) -> str | None:
    cleaned = text.strip(" .,;:|[]")
    if not cleaned:
        return None
    if any(ch.isdigit() for ch in cleaned):
        return None
    if cleaned.lower() in NAME_STOP:
        return None
    if US_STATE.match(cleaned):
        return cleaned
    core = (cleaned.replace("-", "").replace("'", "").replace("’", "")
            .replace(".", ""))
    if not core.isalpha():
        return None
    if first:
        if len(core) < 3 or not cleaned[0].isupper():
            return None
        if not (cleaned.istitle() or cleaned.isupper()):
            return None
    else:
        if len(core) < 2 or not (cleaned[0].isupper() or cleaned.isupper()):
            return None
    return cleaned


def _number_value(token: str) -> float | None:
    if not NUMBER_TOKEN.match(token):
        return None
    cleaned = token.lstrip("+")
    if cleaned.startswith("-"):
        return None
    digits = cleaned.replace(",", "")
    try:
        value = float(digits)
    except ValueError:
        return None
    if not (0 < value < 10_000_000):
        return None
    return value


def morale_column_words(image: Image.Image, panel_box: tuple[int, int, int, int],
                        tesseract_cmd: str = "tesseract") -> list[dict]:
    """Read the narrow morale column as its own strip.

    A tall thin strip with 3x upscale reads the percentages much more reliably
    than the same cells inside the full panel. Words are returned in panel-body
    coordinates so the row parser can match them to province rows.
    """
    left, top, right, bottom = panel_box
    width = max(1, right - left)
    offset_y = 80
    strip_box = (left + int(width * 0.315), min(bottom, top + offset_y),
                 left + int(width * 0.405), bottom)
    if strip_box[2] - strip_box[0] < 20 or strip_box[3] - strip_box[1] < 20:
        return []
    words = ocr.word_boxes(image.crop(strip_box), tesseract_cmd, psm=11, scale=3.0,
                           invert=False, min_conf=30.0)
    out: list[dict] = []
    for word in words:
        text = word["text"].strip()
        if not MORALE_TOKEN.match(text):
            continue
        out.append({**word, "x": int(width * 0.33), "y": word["y"] + offset_y})
    return out


def province_rows(words: list[dict], panel_box: tuple[int, int, int, int]) -> tuple[list[dict], dict]:
    """Rebuild Province Administration rows from word boxes.

    Returns (rows, info). If the table cannot be read reliably, rows is empty
    and info["status"] is "unreadable" with a reason. No value is invented.
    """
    left, top, right, bottom = panel_box
    width = max(1, right - left)
    info = {"status": "unreadable", "rows": 0, "candidate_rows": 0, "skipped_rows": 0,
            "reason": "Province Administration table could not be read reliably."}
    if not words:
        return [], info

    def in_band(word: dict, band: tuple[float, float]) -> bool:
        return band[0] * width <= word["x"] <= band[1] * width

    # 1. Group words in the name column into text lines.
    clusters: list[dict] = []
    for word in sorted(words, key=lambda w: (w["y"] + w["h"] / 2, w["x"])):
        if not in_band(word, NAME_BAND):
            continue
        if word["y"] < HEADER_HEIGHT:
            continue
        centre = word["y"] + word["h"] / 2
        for cluster in clusters:
            if abs(centre - cluster["centre"]) <= ROW_NAME_TOLERANCE:
                cluster["words"].append(word)
                cluster["centre"] = sum(w["y"] + w["h"] / 2 for w in cluster["words"]) / len(cluster["words"])
                break
        else:
            clusters.append({"centre": centre, "words": [word]})

    rows: list[dict] = []
    seen_names: set[str] = set()
    for cluster in sorted(clusters, key=lambda item: item["centre"]):
        tokens: list[str] = []
        for index, word in enumerate(sorted(cluster["words"], key=lambda w: w["x"])):
            token = _clean_name_token(word["text"], first=(index == 0))
            if token is None:
                continue
            tokens.append(token)
        if not tokens or len(tokens) > 4:
            continue
        name = " ".join(tokens)
        if len(name) < 4 or name.lower() in NAME_STOP:
            continue
        info["candidate_rows"] += 1
        name_y = cluster["centre"]
        near = [word for word in words
                if abs((word["y"] + word["h"] / 2) - name_y) <= ROW_VALUE_TOLERANCE]

        morale = None
        morale_y = None
        production_tokens: list[dict] = []
        level = None
        for word in sorted(near, key=lambda w: w["x"]):
            text = word["text"].strip()
            if in_band(word, MORALE_BAND):
                match = MORALE_TOKEN.match(text)
                if match:
                    value = int(match.group(1))
                    if 0 <= value <= 100:
                        distance = abs((word["y"] + word["h"] / 2) - name_y)
                        if morale is None or distance < morale_y:
                            morale = value
                            morale_y = distance
                continue
            if in_band(word, PROD_BAND):
                if NUMBER_TOKEN.match(text):
                    production_tokens.append(word)
                continue
            if in_band(word, LEVEL_BAND):
                value = _number_value(text)
                if value is not None and value == int(value) and 1 <= value <= 30 and level is None:
                    level = int(value)
        production: list[float] = []
        index = 0
        while index < len(production_tokens):
            word = production_tokens[index]
            text = word["text"].strip()
            if index + 1 < len(production_tokens):
                # OCR can split "5,412" into "5," and "412". Join close fragments.
                nxt = production_tokens[index + 1]
                gap = nxt["x"] - (word["x"] + word["w"])
                if (re.fullmatch(r"[+\-]?\d[\d,]*[.,]", text)
                        and re.fullmatch(r"\d{3}", nxt["text"].strip()) and gap < 24):
                    combined = _number_value(text[:-1] + nxt["text"].strip())
                    if combined is not None:
                        production.append(combined)
                        index += 2
                        continue
            value = _number_value(text)
            if value is not None:
                production.append(value)
            index += 1
        if level is None:
            level_word = next((w for w in near if in_band(w, LEVEL_BAND)
                               and re.fullmatch(r"\d{1,2}\]?", w["text"].strip())), None)
            if level_word is not None:
                level = int(re.sub(r"\D", "", level_word["text"]))
        key = name.lower()
        if key in seen_names:
            continue
        if morale is None and not production:
            info["skipped_rows"] += 1
            continue
        seen_names.add(key)
        production = production[:3]
        rows.append({
            "name": name,
            "morale": morale,
            "production": production,
            "money": None,
            "level": level,
            "resource": None,
            "buildings": [],
            "raw": " ".join(word["text"] for word in sorted(near, key=lambda w: w["x"]))[:200],
            "confidence": 0.75 if morale is not None and production else 0.55,
            "complete": bool(morale is not None and production),
        })

    if len(rows) < MIN_TABLE_ROWS:
        info["rows"] = 0
        info["reason"] = ("Province Administration panel found, but the table rows were not "
                          "readable. Nothing was saved. Use Read with AI or open the panel again.")
        return [], info
    info.update({"status": "read", "rows": len(rows), "reason": ""})
    return rows, info
