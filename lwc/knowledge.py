"""Offline Call of War knowledge base audit and provenance report.

This module reads the bundled ruleset JSON directly, so it works without a
database, game window or network. It reports what is verified, what is
estimated or qualitative, and what is explicitly unknown. Nothing missing is
filled with an invented number.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent / "data" / "cow_rules.json"

TOPIC_LABELS = {
    "unit_statistics": "Unit statistics and levels",
    "doctrine_modifiers": "Doctrine modifiers",
    "building_costs": "Building costs and construction times",
    "research_costs": "Research costs and durations",
    "research_mechanics": "Research and upgrade mechanics",
    "production_prerequisites": "Production prerequisites and build rules",
    "terrain_modifiers": "Terrain modifiers",
    "combat_mechanics": "Combat mechanics and ranges",
    "fortifications": "Fortifications and bunkers",
    "resource_production": "Resource production and market",
    "morale": "Morale and uprisings",
    "victory_conditions": "Victory conditions",
    "building_effects": "Building effects and resource types",
}


def load_ruleset(path: Path | str | None = None) -> dict:
    target = Path(path) if path else DATA_PATH
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def sources(data: dict | None = None) -> list[dict]:
    ruleset = data if data is not None else load_ruleset()
    listed = ruleset.get("sources")
    if isinstance(listed, list) and listed:
        return [dict(item) for item in listed]
    meta = ruleset.get("ruleset") or {}
    return [{"url": meta.get("source", ""), "title": meta.get("name", ""),
             "verified_on": meta.get("verified_on", ""), "used_for": "ruleset"}] if meta else []


def _topic(topic: str, status: str, basis: str, uncertainty: list[str] | None = None,
           source: str = "") -> dict:
    return {"topic": topic, "label": TOPIC_LABELS.get(topic, topic.replace("_", " ")),
            "status": status, "basis": basis, "uncertainty": uncertainty or [],
            "source": source}


def coverage(path: Path | str | None = None) -> dict:
    """Summarise ruleset coverage with explicit uncertainty for every topic."""
    data = load_ruleset(path)
    meta = data.get("ruleset") or {}
    rules = data.get("rules") or {}
    units = data.get("units") or []
    buildings = data.get("buildings") or []
    topics: list[dict] = []

    # Units and levels.
    levels = sorted({int(u.get("level") or 0) for u in units if u.get("level") is not None})
    by_generic: dict[str, set[int]] = defaultdict(set)
    doctrine_counts: Counter = Counter()
    null_terrain_attack = null_terrain_speed = terrain_entries = 0
    missing_hp = missing_combat = 0
    for unit in units:
        by_generic[str(unit.get("generic_name") or "")].add(int(unit.get("level") or 0))
        doctrine_counts[str(unit.get("doctrine") or "")] += 1
        if not unit.get("hitpoints"):
            missing_hp += 1
        if not unit.get("combat"):
            missing_combat += 1
        for terrain in (unit.get("terrain") or {}).values():
            if not isinstance(terrain, dict):
                continue
            terrain_entries += 1
            if terrain.get("attack_modifier") is None:
                null_terrain_attack += 1
            if terrain.get("speed_modifier") is None:
                null_terrain_speed += 1
    complete_generics = sum(1 for name, seen in by_generic.items()
                            if set(range(1, max(levels or [1]) + 1)) <= seen)
    unit_keys: Counter = Counter()
    key_rows: dict[tuple, list[dict]] = defaultdict(list)
    for unit in units:
        key = (str(unit.get("generic_name") or ""), int(unit.get("level") or 0),
               str(unit.get("doctrine") or ""))
        unit_keys[key] += 1
        key_rows[key].append(unit)
    duplicate_details = []
    for key, count in unit_keys.items():
        if count <= 1:
            continue
        rows = key_rows[key]
        duplicate_details.append({
            "generic_name": key[0], "level": key[1], "doctrine": key[2], "rows": count,
            "armor_classes": sorted({str(row.get("armor_class")) for row in rows}),
            "unit_names": sorted({str(row.get("unit_name")) for row in rows}),
            "note": ("Duplicate source key differs in "
                     + (", ".join(sorted({str(row.get("armor_class")) for row in rows}))
                        if len({str(row.get("armor_class")) for row in rows}) > 1
                        else "duplicate rows")),
        })
    unique_unit_keys = len(unit_keys)
    unit_uncertainty = []
    if duplicate_details:
        unit_uncertainty.append(
            f"{len(units)} source rows collapse to {unique_unit_keys} unique (generic_name, level, "
            "doctrine) keys. Duplicate keys: "
            + ", ".join(f"{row['generic_name']} L{row['level']} {row['doctrine']} "
                        f"(armor classes: {'/'.join(row['armor_classes'])})"
                        for row in duplicate_details)
            + ". The database stores one row per key; treat the differing armor class as uncertain "
              "until verified in the game panel.")
    if null_terrain_attack or null_terrain_speed:
        unit_uncertainty.append(
            f"Terrain attack modifier is null for {null_terrain_attack}/{terrain_entries} unit-terrain "
            f"rows and speed modifier is null for {null_terrain_speed}/{terrain_entries}; exact "
            "per-unit terrain numbers are in the unit details panel.")
    if len(doctrine_counts) <= 1:
        unit_uncertainty.append("Only Allies baseline rows are stored; other doctrines are derived.")
    topics.append(_topic(
        "unit_statistics",
        "verified" if units and not missing_hp and not missing_combat else "partial",
        (f"{len(units)} unit rows, {len(by_generic)} generic unit types, levels {levels or 'none'}, "
         f"{complete_generics} generic types with every level 1-{max(levels or [1])}; "
         f"doctrines in rows: {dict(doctrine_counts)}; missing hitpoints {missing_hp}, "
         f"missing combat table {missing_combat}."),
        unit_uncertainty,
        meta.get("source", "")))

    doctrine_rules = rules.get("doctrine_modifiers") or {}
    topics.append(_topic(
        "doctrine_modifiers", "estimated" if doctrine_rules else "unknown",
        f"{len(doctrine_rules)} doctrine modifier rows: {', '.join(sorted(doctrine_rules))}.",
        ["Official wiki publishes doctrine bonuses as images; values are cow-calc readings."],
        "https://wiki.callofwar.com/wiki/DOCTRINES (official wiki, edited 2024-03-06)"))

    numeric_buildings = [b for b in buildings if b.get("costs")]
    topics.append(_topic(
        "building_costs", "verified" if len(numeric_buildings) == len(buildings) and buildings
        else ("partial" if numeric_buildings else "unknown"),
        (f"{len(numeric_buildings)}/{len(buildings)} buildings have numeric costs; "
         "construction_time_s is null unless observed."),
        ["Exact building costs and construction times are not published as text on the official "
         "wiki; they must be read from the in-game build menu."],
        "https://wiki.callofwar.com/wiki/BUILDINGS (official wiki, edited 2021-06-16)"))

    research_rules = rules.get("research") or {}
    cost_status = research_rules.get("numeric_cost_status") or {}
    topics.append(_topic(
        "research_costs", "unknown",
        "Numeric research costs and durations are recorded as unknown, not guessed.",
        [str(cost_status.get("comment") or
             "Exact research costs and durations appear only in the in-game research details panel.")],
        "https://wiki.callofwar.com/wiki/RESEARCH (official wiki, edited 2022-01-04)"))

    topics.append(_topic(
        "research_mechanics", "verified" if research_rules else "unknown",
        f"{len(research_rules)} research rule entries: concurrent projects, prerequisites, "
        "elite blueprints, upgrade fractions, supply drops.",
        [], "https://wiki.callofwar.com/wiki/RESEARCH (official wiki, edited 2022-01-04)"))

    production_rules = rules.get("production_prerequisites") or {}
    topics.append(_topic(
        "production_prerequisites", "verified" if production_rules else "unknown",
        (f"{len(production_rules)} production rule entries; building prerequisites recorded for "
         f"{sum(1 for b in buildings if b.get('prerequisite'))}/{len(buildings)} buildings."),
        ["Minimum production time usually occurs when building level equals unit level; some "
         "late-unlocked units differ."],
        "https://wiki.callofwar.com/wiki/CONSTRUCTION_%26_PRODUCTION (official wiki, edited 2023-04-13)"))

    building_resources = [b for b in buildings if b.get("resource_types")]
    topics.append(_topic(
        "building_effects", "verified" if building_resources else "unknown",
        f"{len(building_resources)}/{len(buildings)} buildings have effect text, province type "
        "and required resource types.",
        ["Numeric effects per building level are shown in the in-game building details popup."],
        "https://wiki.callofwar.com/wiki/BUILDINGS (official wiki, edited 2021-06-16)"))

    terrain_rules = rules.get("terrain") or {}
    topics.append(_topic(
        "terrain_modifiers", "qualitative" if terrain_rules else "unknown",
        (f"{len(terrain_rules)} terrain rule entries; qualitative effects for plains, forest/hills, "
         f"mountains and sea. Unit-terrain rows: {terrain_entries}; "
         f"{terrain_entries - null_terrain_attack} have an attack modifier."),
        ["Exact per-unit terrain values are shown in the unit details panel, not wiki text."],
        "https://wiki.callofwar.com/wiki/TERRAIN (official wiki, edited 2020-12-17)"))

    combat_rules = rules.get("combat") or {}
    range_rules = rules.get("ranges_km") or {}
    topics.append(_topic(
        "combat_mechanics", "verified" if combat_rules else "unknown",
        f"{len(combat_rules)} combat rules and {len(range_rules)} unit range entries.",
        ["Combat has a random roll; estimates never promise victory."],
        "https://wiki.callofwar.com/wiki/COMBAT (official wiki, edited 2025-10-29)"))

    fort_rules = rules.get("fortifications") or {}
    topics.append(_topic(
        "fortifications", "qualitative" if fort_rules else "unknown",
        f"{len(fort_rules)} fortification rule entries; Bunkers (urban) and Fortifications (rural) "
        "damage reduction, level 3 composition hiding and scout reveal.",
        ["Exact damage reduction percentages per level are not published in wiki text."],
        "https://wiki.callofwar.com/wiki/BUILDINGS (official wiki, edited 2021-06-16)"))

    resource_rules = rules.get("resource_production") or {}
    topics.append(_topic(
        "resource_production", "qualitative" if resource_rules else "unknown",
        f"{len(resource_rules)} resource production entries; building resource types for "
        f"{len(building_resources)} buildings.",
        ["Exact production formulas are not published in wiki text; observe stockpiles and production."],
        "https://wiki.callofwar.com/wiki/RESOURCES_%26_MARKET (official wiki, edited 2020-12-17)"))

    morale_rules = rules.get("morale") or {}
    topics.append(_topic(
        "morale", "verified" if morale_rules else "unknown",
        f"{len(morale_rules)} morale rule entries (range, target, shift, revolt, capital and "
        "propaganda modifiers).",
        ["Wiki says below 30% can revolt; FAQ says 31% or less may revolt. Both are kept."],
        "https://wiki.callofwar.com/wiki/MORALE_%26_UPRISINGS (official wiki, edited 2024-03-07)"))

    victory_rules = rules.get("victory_conditions") or {}
    topics.append(_topic(
        "victory_conditions", "verified" if victory_rules else "unknown",
        f"{len(victory_rules)} victory condition entries (VP threshold, timeout, retirement, Dominion).",
        ["VP thresholds vary by scenario; check the Newspaper and Game Info. Typical 45%/65% "
         "values are from the FAQ and marked estimated."],
        "https://wiki.callofwar.com/wiki/VICTORY_CONDITIONS (official wiki, edited 2020-12-18)"))

    gaps = []
    for item in topics:
        if item["status"] not in ("verified",):
            for note in item["uncertainty"]:
                gaps.append({"topic": item["topic"], "label": item["label"],
                             "status": item["status"], "gap": note})
    counts = Counter(item["status"] for item in topics)
    return {
        "ruleset": dict(meta),
        "offline_path": str(DATA_PATH),
        "offline_available": bool(meta),
        "topics": topics,
        "gaps": gaps,
        "status_counts": dict(counts),
        "units": len(units), "unique_unit_keys": unique_unit_keys,
        "duplicate_unit_keys": duplicate_details,
        "buildings": len(buildings),
        "sources": sources(data),
        "rules_categories": {name: len(entries) for name, entries in rules.items()},
        "verified_on": meta.get("verified_on", ""),
        "note": ("Offline knowledge audit. Unknown and estimated items are labelled; missing "
                 "statistics are never invented."),
    }


def text(path: Path | str | None = None) -> str:
    data = coverage(path)
    meta = data["ruleset"]
    lines = [
        "CALL OF WAR KNOWLEDGE BASE (offline)",
        f"Ruleset: {meta.get('id', 'missing')} | {meta.get('name', '')}",
        f"Game version: {meta.get('game_version', '')}",
        f"Verified: {data['verified_on'] or 'unknown'} | Offline file: {data['offline_path']}",
        f"Units: {data['units']} | Buildings: {data['buildings']} | "
        f"Topics: {len(data['topics'])} ({', '.join(f'{k}={v}' for k, v in sorted(data['status_counts'].items()))})",
        "",
        "COVERAGE BY TOPIC",
    ]
    for item in data["topics"]:
        lines.append(f"[{item['status'].upper()}] {item['label']}: {item['basis']}")
        for note in item["uncertainty"]:
            lines.append(f"    Uncertainty: {note}")
    lines.append("")
    lines.append("SOURCES")
    for source in data["sources"]:
        edited = f", edited {source.get('edited')}" if source.get("edited") else ""
        lines.append(f"- {source.get('title', 'source')}: {source.get('url', '')}"
                     f"{edited}; verified {source.get('verified_on', '')}; "
                     f"used for {source.get('used_for', 'rules')}"
                     + (f" [{source.get('confidence')}]" if source.get("confidence") else ""))
    lines.append("")
    lines.append("UNRESOLVED GAPS (kept unknown, never invented)")
    if data["gaps"]:
        for gap in data["gaps"]:
            lines.append(f"- {gap['label']}: {gap['gap']}")
    else:
        lines.append("- None.")
    if data.get("duplicate_unit_keys"):
        lines.append("")
        lines.append("DUPLICATE UNIT KEYS IN SOURCE DATA (not silently resolved)")
        for item in data["duplicate_unit_keys"]:
            lines.append(f"- {item['generic_name']} level {item['level']} ({item['doctrine']}): "
                         f"{item['rows']} rows; armor classes {', '.join(item['armor_classes'])}; "
                         f"names {', '.join(item['unit_names'])}. {item['note']}.")
    lines.append("")
    lines.append(data["note"])
    return "\n".join(lines)
