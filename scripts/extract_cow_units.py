"""Extract Call of War unit statistics from the MIT-licensed cow-calc data files.

Source : https://github.com/agokule/cow-calc (MIT, (c) agokule), src/data/units/**
          data mirrors the in-game unit info panels for Call of War 2.0.
Output : lwc/data/cow_units.json

This script only *reads text* from a local clone of that repository. No third-party
code is executed. Re-run it after re-cloning the upstream repo to update data.

Usage:
    python scripts/extract_cow_units.py /path/to/cow-calc
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "lwc" / "data" / "cow_units.json"

CLASS_MAP = {
    "Unarmored": "unarmored",
    "LightArmor": "light_armor",
    "HeavyArmor": "heavy_armor",
    "Airplane": "airplane",
    "Ship": "ship",
    "Submarine": "submarine",
    "Buildings": "buildings",
    "ProvinceMorale": "province_morale",
    "Rocket": "rocket",
}

TERRAINS = ["plains", "hills", "mountains", "forest", "urban", "sea", "enemyTerritory"]


def num(value: str):
    value = value.strip()
    if value == "null":
        return None
    return float(value) if "." in value else int(value)


def parse_file(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    generic = re.search(r"genericName:\s*'([^']+)'", text)
    if not generic:
        return {}
    name = generic.group(1)

    variants = []
    for doctrine, body in doctrine_bodies(text):
        for chunk in top_level_objects(body):
            u = parse_variant(chunk, doctrine, name)
            if u:
                variants.append(u)
    return {"generic_name": name, "category": path.parent.name, "variants": variants}


def doctrine_bodies(text: str):
    """Yield (doctrine, array_body) for each doctrine key in a unit data file."""
    for m in re.finditer(r"['\"]?(Allies|Axis|Comintern|Pan-Asian)['\"]?:\s*\[", text):
        start = m.end()
        depth = 1
        i = start
        while i < len(text) and depth:
            if text[i] == "[":
                depth += 1
            elif text[i] == "]":
                depth -= 1
            i += 1
        yield m.group(1), text[start : i - 1]


def top_level_objects(body: str):
    """Split an array body into its top-level {...} objects."""
    objects = []
    depth = 0
    start = None
    for i, ch in enumerate(body):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                objects.append(body[start : i + 1])
                start = None
    return objects


def parse_variant(chunk: str, doctrine: str, generic: str):
    if "unitName" not in chunk or "combatStatistics" not in chunk:
        return None
    m_name = re.search(r"unitName:\s*'([^']+)'", chunk)
    m_level = re.search(r"level:\s*(\d+)", chunk)
    m_type = re.search(r"type:\s*'([^']+)'", chunk)
    m_avg = re.search(r"averageDamage:\s*([\d.]+)", chunk)
    m_hp = re.search(r"hitpoints:\s*([\d.]+)", chunk)
    if not (m_name and m_level and m_type and m_hp):
        return None

    costs = {}
    m_costs = re.search(r"costs:\s*\{([^}]*)\}", chunk)
    if m_costs:
        for key, val in re.findall(r"(\w+):\s*([\d.]+)", m_costs.group(1)):
            costs[key] = num(val)
    m_time = re.search(r"minTimeInSeconds:\s*([\d.]+)", chunk)

    combat = {}
    # combatStatistics block ends at the closing brace before terrainEffects
    m_combat = re.search(r"combatStatistics:\s*\{(.*?)\n\s*\},\s*\n\s*terrainEffects", chunk, re.S)
    if m_combat:
        for cls, atk, dfn in re.findall(
            r"vs(\w+):\s*\{\s*attack:\s*([\d.]+),\s*defense:\s*(null|[\d.]+)", m_combat.group(1)
        ):
            key = CLASS_MAP.get(cls)
            if key:
                combat[key] = {"attack": num(atk), "defense": num(dfn)}

    terrain = {}
    m_terrain = re.search(r"terrainEffects:\s*\{(.*?)\n\s*\},?\s*\n\s*\}", chunk, re.S)
    if m_terrain:
        for t in TERRAINS:
            m_t = re.search(
                t + r":\s*\{\s*health:\s*(\w+),\s*attackModifier:\s*(\w+),\s*speedModifier:\s*(\w+),\s*strengthModifier:\s*(\w+)",
                m_terrain.group(1),
            )
            if m_t:
                terrain[t] = {
                    "health": num(m_t.group(1)),
                    "attack_modifier": num(m_t.group(2)),
                    "speed_modifier": num(m_t.group(3)),
                    "strength_modifier": num(m_t.group(4)),
                }

    special = []
    m_special = re.search(r"specialProperties:\s*\[([^\]]*)\]", chunk)
    if m_special:
        special = re.findall(r"'([^']+)'", m_special.group(1))

    return {
        "generic_name": generic,
        "unit_name": m_name.group(1),
        "level": int(m_level.group(1)),
        "doctrine": doctrine,
        "armor_class": m_type.group(1),
        "average_damage": num(m_avg.group(1)) if m_avg else None,
        "hitpoints": num(m_hp.group(1)),
        "costs": costs,
        "min_time_seconds": num(m_time.group(1)) if m_time else None,
        "combat": combat,
        "terrain": terrain,
        "special": special,
    }


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1]) / "src" / "data" / "units"
    files = sorted(p for p in src.rglob("*.ts") if p.name != "index.ts")
    units = [u for f in files if (parsed := parse_file(f)) for u in [parsed]]
    total = sum(len(u["variants"]) for u in units)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "game": "call_of_war",
                "game_version": "Call of War 2.0 (unit data as published by cow-calc, extracted 2026-12-13)",
                "source": "https://github.com/agokule/cow-calc (MIT)",
                "unit_types": units,
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT} : {len(units)} unit types, {total} level/doctrine variants")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
