"""Vision analysis with a local vision-language model (Ollama).

The model is told to separate what it sees from what it guesses. Anything that
is not visible must come back as unknown, never as an invented enemy army.
"""
from __future__ import annotations

import json
import re
import tempfile
import uuid
from pathlib import Path

from PIL import Image

from .ollama import Ollama, OllamaError, parse_json

MAX_IMAGE_WIDTH = 1536      # map labels are tiny, so a full frame needs more pixels
FOCUS_MIN_WIDTH = 768       # a small crop is enlarged so panel text stays readable


def _prepare_image(path: str, focus_box: tuple[int, int, int, int] | None = None,
                   max_width: int | None = None):
    """Crop (optional) and resize before the model sees it.

    Fewer image tokens means a faster, steadier answer. A focus crop is enlarged
    instead of shrunk, because the point of a crop is to read small panel text.
    """
    try:
        with Image.open(path) as image:
            working = image
            if focus_box:
                left, top, right, bottom = focus_box
                left, top = max(0, left), max(0, top)
                right, bottom = min(image.width, right), min(image.height, bottom)
                if right - left >= 60 and bottom - top >= 50:
                    working = image.crop((left, top, right, bottom))
            limit = max(640, int(max_width or MAX_IMAGE_WIDTH))
            if working.width > limit:
                ratio = limit / working.width
                size = (limit, max(1, int(working.height * ratio)))
            elif focus_box and working.width < FOCUS_MIN_WIDTH:
                ratio = FOCUS_MIN_WIDTH / working.width
                size = (FOCUS_MIN_WIDTH, max(1, int(working.height * ratio)))
            else:
                return path, None
            resized = working.resize(size, Image.LANCZOS)
            temp = Path(tempfile.gettempdir()) / f"lwc_vision_{uuid.uuid4().hex}.png"
            resized.save(temp, "PNG")
            return str(temp), temp
    except OSError:
        return path, None

SYSTEM_PROMPT = """You are a screen analyst for the strategy game Call of War (or Supremacy 1914).
You look at one screenshot and report only what is visible.

Hard rules:
- Never invent an army, a number, a country or a province. If you cannot read it, say null.
- Use evidence_class "observed" only for things you can literally see.
- Use "inferred" for a conclusion built from visible things, and say the reason in "note".
- Use "unknown" when the screenshot does not show the information.
- Confidence is 0.0-1.0 per item.
Return JSON only."""

SCHEMA = """{
"game": "call_of_war or supremacy_1914 or unknown",
"screen": "short name of this screen",
"day": "integer or null",
"resources": {"food": number, "goods": number, "metal": number, "oil": number,
  "rare": number, "money": number, "manpower": number},
"armies": [{"owner": "nation name", "relation": "self or enemy or ally or neutral or unknown",
  "province": "province name",
  "units": [{"type": "unit name", "count": number, "level": number, "hp_percent": number}],
  "confidence": 0.0 to 1.0, "evidence_class": "observed or inferred or unknown"}],
"provinces": [{"name": "province name", "owner": "nation name",
  "relation": "self or enemy or ally or neutral or unknown", "morale": number,
  "terrain": "plains or hills or mountains or forest or urban or sea or unknown",
  "confidence": 0.0 to 1.0, "evidence_class": "observed or inferred or unknown"}],
"diplomacy": [{"nation": "nation name",
  "relation": "war or peace or right_of_way or shared_map or shared_intel or alliance or unknown",
  "confidence": 0.0 to 1.0}],
"visible_enemy_movement": [{"direction": "direction of travel", "target": "target or null",
  "confidence": 0.0 to 1.0}],
"notes": "what is unclear, under 12 words"}"""

COMPACT_RULES = ("Return one JSON object. No spaces after colons or commas. No text before or after "
                 "the JSON. Use null for a field you cannot read. "
                 "Read every visible army panel, not just the selected one: a normal battle screen "
                 "shows your army and an enemy army, and both belong in \"armies\".")


def build_prompt(game: str, ocr_text: str = "", extra: str = "", focus: bool = False) -> str:
    game_label = {"call_of_war": "Call of War", "supremacy_1914": "Supremacy 1914"}.get(game, "a Bytro strategy game")
    parts = [
        f"Analyse this {game_label} screenshot.",
        "Read army panels, province panels, resource bars and diplomacy panels.",
        "resources are the stockpile numbers in the top bar (often written 21k or 1.3k/36k).",
        "Never use daily production numbers as stockpiles.",
        "If the top resource bar is not in the image, set every resource to null.",
        "Keep every text field under 12 words. Omit empty lists. List at most 6 armies",
        "and 6 provinces. Do not repeat a province that has no visible detail.",
        COMPACT_RULES,
        "Return JSON with exactly these keys:",
        SCHEMA,
    ]
    if focus:
        parts.append("This image is a crop of the screen, not the whole screen. Report only what is inside it. "
                     "Set fields you cannot see to null.")
    if ocr_text.strip():
        snippet = re.sub(r"\s+", " ", ocr_text)[:1200]
        parts.append(f"OCR text read from the same screenshot (may contain errors): {snippet}")
    if extra.strip():
        parts.append(f"User context: {extra.strip()[:400]}")
    return "\n".join(parts)


RELATIONS = {"self", "enemy", "ally", "neutral", "unknown"}
TERRAINS = {"plains", "hills", "mountains", "forest", "urban", "sea", "unknown"}
DIPLOMACY = {"war", "peace", "right_of_way", "shared_map", "shared_intel", "alliance", "unknown"}


def analyse(
    client: Ollama,
    model: str,
    image_path: str,
    game: str,
    ocr_text: str = "",
    extra: str = "",
    keep_loaded: bool = False,
    detail: str = "full",
    focus_box: tuple[int, int, int, int] | None = None,
    num_ctx: int | None = 4096,
    image_width: int | None = None,
) -> tuple[dict, str, str]:
    """Return (structured result, raw model text, error).

    detail="focus" with focus_box reads only that crop, so a small panel gets more
    pixels per character and the model has less to look at.
    """
    if not Path(image_path).exists():
        return {}, "", f"The screenshot file is missing: {image_path}"
    focus = detail == "focus" and focus_box is not None
    prompt = build_prompt(game, ocr_text, extra, focus=focus)
    prepared, temp = _prepare_image(image_path, focus_box if focus else None, image_width)
    if num_ctx:
        # A large leftover context from another run makes the model spill to the CPU.
        client.ensure_context(model, num_ctx)
    try:
        raw = client.generate(
            model,
            prompt,
            images=[prepared],
            system=SYSTEM_PROMPT,
            json_mode=True,
            num_predict=1000,
            keep_loaded=keep_loaded,
            num_ctx=num_ctx,
        )
    except OllamaError as exc:
        return {}, "", str(exc)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    data, truncated = parse_json(raw)
    if not data:
        return {}, raw, "The vision model did not return JSON. Try again or use manual entry."
    result = normalise(data)
    warning = ""
    if truncated:
        warning = ("The model reply was cut off, so fields after the cut are missing. "
                   "Correct the picture by hand or analyse again.")
        result["notes"] = (result.get("notes") or "") + " [reply truncated]"
    if focus:
        result["partial_region"] = True
        result["notes"] = (result.get("notes") or "") + " [only the changed region was read]"
        if warning:
            warning += " Only the changed region was read."
        else:
            warning = "Only the changed region was read."
    if not result["armies"] and not result["provinces"]:
        return result, raw, warning or ("The model returned no readable armies or provinces. "
                                        "Zoom the game in, or correct the values by hand.")
    return result, raw, warning


def _num(value, low=0.0, high=1e9):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out < low or out > high:
        return None
    return out


def _conf(value, default=0.5):
    out = _num(value, 0.0, 1.0)
    return default if out is None else out


def normalise(data: dict) -> dict:
    """Clamp model output to allowed values. Bad fields become unknown."""
    out = {
        "game": data.get("game") if data.get("game") in ("call_of_war", "supremacy_1914") else "unknown",
        "screen": str(data.get("screen") or "")[:200],
        "day": _num(data.get("day"), 0, 9999),
        "resources": {},
        "selection": {},
        "armies": [],
        "provinces": [],
        "diplomacy": [],
        "visible_enemy_movement": [],
        "notes": str(data.get("notes") or "")[:400],
    }
    resources = data.get("resources") or {}
    for key in ("food", "goods", "metal", "oil", "rare", "money", "manpower"):
        out["resources"][key] = _num(resources.get(key)) if isinstance(resources, dict) else None

    selection = data.get("selection") or {}
    if isinstance(selection, dict):
        out["selection"] = {
            "kind": selection.get("kind") if selection.get("kind") in ("army", "province", "none") else "none",
            "name": str(selection.get("name") or "") or None,
            "owner": str(selection.get("owner") or "") or None,
        }

    for army in data.get("armies") or []:
        if not isinstance(army, dict):
            continue
        units = []
        for unit in army.get("units") or []:
            if not isinstance(unit, dict):
                continue
            name = str(unit.get("type") or "").strip()
            count = _num(unit.get("count"), 1, 5000)
            if not name or count is None:
                continue
            units.append(
                {
                    "type": name[:40],
                    "count": int(count),
                    "level": int(_num(unit.get("level"), 1, 7) or 1),
                    "hp_percent": _num(unit.get("hp_percent"), 1, 100),
                }
            )
        if not units:
            continue
        relation = army.get("relation") if army.get("relation") in RELATIONS else "unknown"
        out["armies"].append(
            {
                "owner": str(army.get("owner") or "unknown")[:40],
                "relation": relation,
                "province": str(army.get("province") or "") or None,
                "units": units,
                "confidence": _conf(army.get("confidence"), 0.4),
                "evidence_class": army.get("evidence_class")
                if army.get("evidence_class") in ("observed", "inferred", "unknown")
                else "inferred",
                "note": str(army.get("note") or "")[:200],
            }
        )

    for province in data.get("provinces") or []:
        if not isinstance(province, dict):
            continue
        name = str(province.get("name") or "").strip()
        if not name:
            continue
        terrain = str(province.get("terrain") or "unknown").lower()
        out["provinces"].append(
            {
                "name": name[:60],
                "owner": str(province.get("owner") or "") or None,
                "relation": province.get("relation") if province.get("relation") in RELATIONS else "unknown",
                "morale": _num(province.get("morale"), 0, 100),
                "terrain": terrain if terrain in TERRAINS else "unknown",
                "confidence": _conf(province.get("confidence"), 0.4),
                "evidence_class": province.get("evidence_class")
                if province.get("evidence_class") in ("observed", "inferred", "unknown")
                else "inferred",
            }
        )

    for entry in data.get("diplomacy") or []:
        if not isinstance(entry, dict) or not entry.get("nation"):
            continue
        relation = str(entry.get("relation") or "unknown").lower().replace(" ", "_")
        out["diplomacy"].append(
            {
                "nation": str(entry["nation"])[:40],
                "relation": relation if relation in DIPLOMACY else "unknown",
                "confidence": _conf(entry.get("confidence"), 0.4),
            }
        )

    for move in data.get("visible_enemy_movement") or []:
        if not isinstance(move, dict):
            continue
        out["visible_enemy_movement"].append(
            {
                "direction": str(move.get("direction") or "")[:40],
                "target": str(move.get("target") or "")[:60] or None,
                "confidence": _conf(move.get("confidence"), 0.35),
            }
        )
    return out


def merge(base: dict, fresh: dict) -> dict:
    """Combine an older full-frame result with a fresh reading of one changed region.

    A crop cannot see the whole screen, so nothing is deleted. Items that the crop
    shows again replace their older copy; everything else is kept and stays marked
    with the time it was really seen.
    """
    import copy

    out = copy.deepcopy(base) if base else {}
    for key in ("game", "screen"):
        if fresh.get(key) and fresh.get(key) != "unknown":
            out[key] = fresh[key]
    if fresh.get("day") is not None:
        out["day"] = fresh["day"]
    out["resources"] = dict(out.get("resources") or {})
    for key, value in (fresh.get("resources") or {}).items():
        if value is not None:
            out["resources"][key] = value
    if fresh.get("selection"):
        out["selection"] = fresh["selection"]

    for key, ident in (
        ("armies", lambda a: ((a.get("owner") or "").lower(), (a.get("province") or "").lower())),
        ("provinces", lambda p: (p.get("name") or "").lower()),
        ("diplomacy", lambda d: (d.get("nation") or "").lower()),
    ):
        existing = list(out.get(key) or [])
        index = {ident(item): i for i, item in enumerate(existing) if any(ident(item))}
        for item in fresh.get(key) or []:
            key_id = ident(item)
            if key_id in index:
                existing[index[key_id]] = item
            else:
                existing.append(item)
                index[key_id] = len(existing) - 1
        out[key] = existing

    out["visible_enemy_movement"] = list(out.get("visible_enemy_movement") or []) \
        + list(fresh.get("visible_enemy_movement") or [])
    notes = "; ".join(
        part for part in (str(out.get("notes") or "").strip(), str(fresh.get("notes") or "").strip())
        if part
    )
    out["notes"] = notes[:400]
    out["partial_region"] = True
    return out


def summarise(result: dict) -> str:
    """One-line description used in history rows and logs."""
    armies = len(result.get("armies", []))
    provinces = len(result.get("provinces", []))
    own = sum(1 for a in result.get("armies", []) if a.get("relation") == "self")
    enemy = sum(1 for a in result.get("armies", []) if a.get("relation") == "enemy")
    return (
        f"{result.get('screen') or 'screen'}: {provinces} provinces, "
        f"{own} own armies, {enemy} enemy armies seen"
    )
