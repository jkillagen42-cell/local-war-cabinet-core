"""Doctrine modifiers and unit table helpers on top of the database."""
from __future__ import annotations

import copy

ARMOR_CLASSES = (
    "unarmored", "light_armor", "heavy_armor", "airplane",
    "ship", "submarine", "buildings", "province_morale", "rocket",
)

TERRAINS = {
    "plains": "Plains",
    "hills": "Hills",
    "mountains": "Mountains",
    "forest": "Forest",
    "urban": "Urban (city)",
    "sea": "Sea",
    "enemy_territory": "Enemy territory",
}


def apply_doctrine(unit: dict, doctrine: str, modifiers: dict) -> dict:
    """Return a copy of a unit row with doctrine bonuses applied.

    Bonuses are additive percentages applied to the Allies baseline values.
    Doctrine data has confidence "estimated" (see ruleset notes), and the UI
    shows that label next to any number it produces.
    """
    if not modifiers or doctrine == "Allies" and not modifiers:
        return copy.deepcopy(unit)
    mods = modifiers.get(doctrine, {})
    overall = mods.get("overall", {})
    per_unit = mods.get("units", {}).get(unit["generic_name"], {})

    def dmg_bonus(armor: str) -> float:
        total = 0.0
        for source in (overall.get("dmg", {}), per_unit.get("dmg", {})):
            total += source.get("all", 0) + source.get(armor, 0)
        return total

    out = copy.deepcopy(unit)
    hp_bonus = overall.get("hp", 0) + per_unit.get("hp", 0)
    if hp_bonus:
        out["hitpoints"] = round(out["hitpoints"] * (1 + hp_bonus / 100.0), 2)
    for armor in ARMOR_CLASSES:
        bonus = dmg_bonus(armor)
        if bonus and armor in out["combat"]:
            for stance in ("attack", "defense"):
                value = out["combat"][armor].get(stance)
                if value:
                    out["combat"][armor][stance] = round(value * (1 + bonus / 100.0), 3)
    terrain_bonus = per_unit.get("terrain", {})
    for terrain, bonus in terrain_bonus.items():
        if terrain in out["terrain"]:
            current = out["terrain"][terrain].get("strength_modifier") or 0.0
            out["terrain"][terrain]["strength_modifier"] = round(current + bonus / 100.0, 3)
    cost_bonus = overall.get("cost", 0) + per_unit.get("cost", 0)
    if cost_bonus and out.get("costs"):
        out["costs"] = {k: round(v / (1 + cost_bonus / 100.0)) for k, v in out["costs"].items()}
    time_bonus = overall.get("time", 0) + per_unit.get("time", 0)
    if time_bonus and out.get("build_time_s"):
        out["build_time_s"] = round(out["build_time_s"] / (1 + time_bonus / 100.0))
    return out


def armour_class_of(unit: dict) -> str:
    return (unit.get("armor_class") or "Unarmored").lower().replace(" ", "_")


def best_targets(unit: dict, top: int = 3) -> list[tuple[str, float]]:
    """Armour classes this unit damages best (attack values)."""
    values = [(cls, unit["combat"].get(cls, {}).get("attack") or 0.0) for cls in ARMOR_CLASSES]
    values = [(cls, v) for cls, v in values if v > 0 and cls not in ("buildings", "province_morale")]
    values.sort(key=lambda item: item[1], reverse=True)
    return values[:top]


def counter_units(units: list[dict], target_armor: str, top: int = 3,
                  include_secret: bool = False) -> list[dict]:
    """Best practical counter units against an armour class.

    Ranked by damage per unit cost, not raw damage. Secret weapons are excluded by
    default: they have the highest numbers but need a Secret Lab and late research,
    so recommending them for a normal battle would be bad advice.
    """
    scored = []
    for unit in units:
        category = (unit.get("category") or "").lower()
        if category == "secret" and not include_secret:
            continue
        value = unit["combat"].get(target_armor, {}).get("attack") or 0.0
        if value <= 0:
            continue
        costs = unit.get("costs") or {}
        total_cost = sum(v for v in costs.values() if v) or 1000.0
        scored.append((value / (total_cost / 1000.0), value, unit))
    if not scored:
        return []
    scored.sort(key=lambda item: item[0], reverse=True)
    best_damage = max(item[1] for item in scored)
    candidates = [item for item in scored if item[1] >= best_damage * 0.5]
    picked, seen = [], set()
    for item in candidates:                 # one row per unit type, best value first
        name = item[2]["generic_name"]
        if name in seen:
            continue
        seen.add(name)
        picked.append(item)
        if len(picked) >= top:
            break
    return [
        {"unit": unit["generic_name"], "level": unit["level"], "damage": value,
         "hp": unit["hitpoints"], "costs": unit.get("costs", {}),
         "damage_per_1000_cost": round(ratio * 1000, 2)}
        for ratio, value, unit in picked
    ]
