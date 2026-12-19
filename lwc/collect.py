"""Turn screenshots and recordings into proposed campaign intelligence.

The collector runs after collection, never during it. Each image is sorted by
screen name, read with the cheapest tool that works, and turned into records the
user can review before they enter the campaign database.

Cheap first: OCR and the specialised parsers. The vision model is used only for
screens where the text reader cannot do the job, and only when the user asks for
it, so a recording never starts a queue of model calls.
"""
from __future__ import annotations

import time
from pathlib import Path

from PIL import Image

from . import army_detail, classify, mapread, ocr, panel as panelread, reports

VISION_SCREENS = {"army_info", "strategic_map", "combat_report", "newspaper", "diplomacy",
                  "coalition", "research", "military_production", "construction",
                  "resource_overview", "victory_points", "stock_market"}
TEXT_SCREENS = {"province_admin", "espionage", "diplomacy", "coalition", "combat_report",
                "victory_points"}


def read_clock_text(path: str | Path, tesseract_cmd: str = "tesseract") -> str:
    """Read only the top game strip for the day and speed. One small OCR job."""
    try:
        with Image.open(path) as image:
            height = max(24, min(140, int(image.height * 0.12)))
            strip = image.crop((0, 0, image.width, height))
            for psm in (11, 6):
                text = ocr.read_text(strip, tesseract_cmd, psm=psm, scale=2.0,
                                     invert=True)
                lowered = (text or "").lower()
                if "day" in lowered or "speed" in lowered:
                    return text
    except Exception:                                  # noqa: BLE001 - clock is optional
        return ""
    return ""

UNREADABLE_TABLE = ("Province Administration panel found, but the table rows were not readable. "
                    "Nothing was saved. Use Read with AI or open the panel again.")


def _full_frame_text(image, tesseract_cmd: str) -> str:
    """One light OCR pass for a map frame with no open panel.

    The map is dark with light labels, so the polarity follows the brightness.
    This replaces four slow full-frame passes for the common map view.
    """
    grey = image.convert("L")
    sample = grey.resize((32, 16), Image.BOX).tobytes()
    mean = sum(sample) / max(1, len(sample))
    words = ocr.word_boxes(image, tesseract_cmd, psm=11, scale=1.0,
                           invert=mean < 128, min_conf=20.0)
    return panelread.words_to_text(words)


def read_screen(path: str | Path, tesseract_cmd: str = "tesseract") -> dict:
    """Read one image, panel first, and name the screen. No model call."""
    started = time.time()
    try:
        with Image.open(path) as image:
            panel = panelread.read_panel(image, tesseract_cmd)
            if panel:
                body_text = panelread.words_to_text(panel.get("words") or [])
                title = panel.get("title") or ""
                text = (title + "\n" + body_text).strip() if title else body_text
                decision = classify.classify(text, Path(path).stem)
                if decision["screen"] == "strategic_map":
                    # A panel is open: the map behind it is not the subject of this frame.
                    decision = {"screen": "unknown", "label": "Unknown screen",
                                "confidence": 0.25, "scores": decision.get("scores", {}),
                                "alternatives": [], "panel_title": decision.get("panel_title"),
                                "reason": "A game panel is open, but its type was not recognised."}
                item = {
                    "path": str(path), "text": text, "ok": bool(text.strip()), "error": None,
                    "screen": decision["screen"], "label": decision["label"],
                    "confidence": decision["confidence"], "classification": decision,
                    "reader": "panel OCR",
                    "panel": {"box": list(panel["box"]), "title": title,
                              "fraction": panel.get("fraction")},
                    "panel_words": panel.get("words") or [],
                }
                if decision["screen"] == "province_admin":
                    extra = panelread.morale_column_words(image, panel["box"], tesseract_cmd)
                    rows, info = panelread.province_rows(
                        (panel.get("words") or []) + extra, panel["box"])
                    item["province_rows"] = rows
                    item["table"] = info
                    if info.get("status") != "read":
                        item["note"] = info.get("reason") or UNREADABLE_TABLE
                elif decision["screen"] == "army_info":
                    rows, info = panelread.army_rows(
                        panel.get("words") or [], panel["box"], image=image,
                        tesseract_cmd=tesseract_cmd)
                    item["army_rows"] = rows
                    item["army_table"] = info
                    if rows:
                        item["note"] = (f"{len(rows)} army row(s) read from the panel; "
                                        "unit types and levels are not shown in this list")
                    else:
                        # No ARMIES rows: try the individual Army Information layout.
                        detail, detail_info = army_detail.parse_army_detail(
                            panel.get("words") or [], panel["box"], title=title,
                            image=image, tesseract_cmd=tesseract_cmd)
                        item["army_detail_info"] = detail_info
                        if detail:
                            item["army_detail"] = detail
                            item["note"] = (
                                f"Army Information panel read: "
                                f"{len(detail.get('unit_types') or [])} unit row(s), "
                                f"missing: {', '.join(detail_info.get('missing') or []) or 'none'}")
                        elif detail_info.get("reason"):
                            item["note"] = detail_info["reason"]
            else:
                text = _full_frame_text(image, tesseract_cmd)
                decision = classify.classify(text, Path(path).stem)
                item = {
                    "path": str(path), "text": text, "ok": bool(text.strip()), "error": None,
                    "screen": decision["screen"], "label": decision["label"],
                    "confidence": decision["confidence"], "classification": decision,
                    "reader": "full OCR",
                }
    except OSError as exc:
        return {"path": str(path), "error": f"Cannot open image: {exc}", "text": "",
                "screen": "unknown", "label": "Unknown", "confidence": 0.0, "records": [],
                "seconds": round(time.time() - started, 2), "reader": "none"}
    item["seconds"] = round(time.time() - started, 2)
    return item


def records_from(item: dict, campaign_owner: str = "") -> list[dict]:
    """Parsed records for a screen that has a specialised parser."""
    screen = item.get("screen")
    text = item.get("text", "")
    source = item.get("path", "")
    if screen == "province_admin":
        table = item.get("table")
        if table is not None:
            rows = item.get("province_rows") or []
            item["rows"] = rows
            if table.get("status") != "read" or len(rows) < 2:
                # Never fall back to map labels on a panel screen.
                item["unreadable"] = True
                item["note"] = table.get("reason") or UNREADABLE_TABLE
                return []
            return reports.province_records(rows, source=source, owner=campaign_owner)
        # Legacy text-only input (old saved items, plain text tests).
        rows = reports.parse_province_admin(text)
        item["rows"] = rows
        if len(rows) >= 2:
            return reports.province_records(rows, source=source, owner=campaign_owner)
        item["unreadable"] = True
        item["note"] = UNREADABLE_TABLE
        return []
    if screen == "espionage":
        found = reports.parse_espionage(text, frame=int(item.get("frame", 0) or 0))
        item["reports"] = found
        return reports.report_records(found, source=source)
    if screen in ("diplomacy", "coalition"):
        records = reports.parse_diplomacy_records(
            text, source=source, observed_at=item.get("observed_at"), screen=screen)
        item["diplomacy_records"] = records
        return records
    if screen == "combat_report":
        records = reports.parse_battle_records(
            text, source=source, observed_at=item.get("observed_at"), screen=screen)
        item["battle_records"] = records
        return records
    if screen == "victory_points":
        standings = reports.parse_standings_records(
            text, source=source, observed_at=item.get("observed_at"), screen=screen)
        if standings:
            item["standings_records"] = standings
            return standings
        provinces = mapread.find_provinces(text)
        item["map_provinces"] = provinces
        return mapread.province_records(provinces, source=source,
                                        observed_at=item.get("observed_at"))
    if screen == "strategic_map":
        provinces = mapread.find_provinces(text)
        item["map_provinces"] = provinces
        return mapread.province_records(provinces, source=source,
                                        observed_at=item.get("observed_at"))
    return []


def vision_records(item: dict, client, model: str, num_ctx: int = 4096,
                   keep_loaded: bool = True, image_width: int | None = None) -> dict:
    """Read one image with the vision model. Returns records plus the raw answer."""
    from . import vision

    state, raw, error = vision.analyse(
        client, model, item["path"], "call_of_war", ocr_text=item.get("text", "")[:1000],
        keep_loaded=keep_loaded, num_ctx=num_ctx, image_width=image_width)
    item["vision"] = state
    item["vision_error"] = error
    out: list[dict] = []
    source = item["path"]
    for army in state.get("armies", []):
        units = ", ".join(
            f"{unit.get('type')} x{unit.get('count')}"
            + (f" (lvl {unit.get('level')})" if unit.get("level") else "")
            for unit in army.get("units", [])) or "unknown units"
        out.append({
            "category": "foreign" if army.get("relation") in ("enemy", "neutral") else "domestic",
            "kind": "army", "subject": army.get("owner") or "unknown army",
            "attribute": army.get("province") or "",
            "value": units, "confidence": army.get("confidence", 0.5),
            "evidence_class": army.get("evidence_class", "observed"),
            "source": source, "screen": item.get("screen"), "data": {"units": army.get("units")},
        })
    for province in state.get("provinces", []):
        if province.get("morale") is None:
            continue
        out.append({
            "category": "domestic" if province.get("relation") == "self" else "foreign",
            "kind": "province", "subject": province.get("name") or "unknown province",
            "attribute": "morale", "value": f"{province['morale']}%",
            "numeric": float(province["morale"]),
            "confidence": province.get("confidence", 0.5),
            "evidence_class": province.get("evidence_class", "observed"),
            "source": source, "screen": item.get("screen"),
        })
    for pair in state.get("diplomacy", []):
        out.append({
            "category": "foreign", "kind": "diplomacy", "subject": pair.get("nation") or "unknown",
            "attribute": "relation", "value": pair.get("relation") or "unknown",
            "confidence": pair.get("confidence", 0.5), "evidence_class": "observed",
            "source": source, "screen": item.get("screen"),
        })
    if state.get("resources"):
        for name, value in state["resources"].items():
            if value is None:
                continue
            out.append({
                "category": "domestic", "kind": "resource", "subject": name,
                "attribute": "stockpile", "value": f"{value:,.0f}", "numeric": float(value),
                "confidence": 0.6, "evidence_class": "observed",
                "source": source, "screen": item.get("screen"),
            })
    return {"records": out, "state": state, "error": error}


def records_from_state(state: dict, source: str = "", screen: str = "") -> list[dict]:
    """Records for one live-analysis result (same rules as the vision path)."""
    item = {"path": source, "screen": screen or state.get("screen") or "live", "text": ""}
    saved = item.copy()
    item["vision"] = state
    out: list[dict] = []
    for army in state.get("armies", []):
        units = ", ".join(
            f"{unit.get('type')} x{unit.get('count')}"
            + (f" (lvl {unit.get('level')})" if unit.get("level") else "")
            for unit in army.get("units", [])) or "unknown units"
        out.append({
            "category": "foreign" if army.get("relation") in ("enemy", "neutral") else "domestic",
            "kind": "army", "subject": army.get("owner") or "unknown army",
            "attribute": army.get("province") or "", "value": units,
            "confidence": army.get("confidence", 0.5),
            "evidence_class": army.get("evidence_class", "observed"),
            "source": source, "screen": saved["screen"],
            "data": {"units": army.get("units")},
        })
    for province in state.get("provinces", []):
        if province.get("morale") is None:
            continue
        out.append({
            "category": "domestic" if province.get("relation") == "self" else "foreign",
            "kind": "province", "subject": province.get("name") or "unknown province",
            "attribute": "morale", "value": f"{province['morale']}%",
            "numeric": float(province["morale"]),
            "confidence": province.get("confidence", 0.5),
            "evidence_class": province.get("evidence_class", "observed"),
            "source": source, "screen": saved["screen"],
        })
    for pair in state.get("diplomacy", []):
        out.append({
            "category": "foreign", "kind": "diplomacy",
            "subject": pair.get("nation") or "unknown", "attribute": "relation",
            "value": pair.get("relation") or "unknown",
            "confidence": pair.get("confidence", 0.5), "evidence_class": "observed",
            "source": source, "screen": saved["screen"],
        })
    for name, value in (state.get("resources") or {}).items():
        if value is None:
            continue
        out.append({
            "category": "domestic", "kind": "resource", "subject": name,
            "attribute": "stockpile", "value": f"{value:,.0f}", "numeric": float(value),
            "confidence": 0.6, "evidence_class": "observed",
            "source": source, "screen": saved["screen"],
        })
    return out


def group_frames(items: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for item in items:
        groups.setdefault(item.get("screen", "unknown"), []).append(item)
    return groups


def reconstruct_espionage_items(items: list[dict]) -> list[dict]:
    """Merge espionage frames and return the report list for review."""
    items = sorted(items, key=lambda item: int(item.get("frame", 0) or 0))
    texts = [item.get("text", "") for item in items]
    merged = reports.reconstruct_espionage(texts)
    return merged


def espionage_records(merged: list[dict], source: str = "") -> list[dict]:
    return reports.report_records(merged, source=source)


def status_line(item: dict) -> str:
    screen = classify.label_for(item.get("screen", "unknown"))
    if item.get("records"):
        return f"{screen}: {len(item['records'])} records"
    if item.get("error"):
        return f"{screen}: {item['error']}"
    if item.get("unreadable"):
        return f"{screen}: table not readable (no records saved)"
    if item.get("note"):
        return f"{screen}: {item['note']}"
    return f"{screen}: nothing readable"
