"""Combat assessment between remembered armies.

This connects verified army compositions to the existing combat calculator. All
unit values and rules come from the versioned local ruleset. When a side is
incomplete, the assessment says so and lists the uncertainty; it never hides a
missing unit, level or health value.
"""
from __future__ import annotations

from . import analysis, combat, db, rules, validation

AIR_CATEGORIES = {"air"}
ARTILLERY_NAMES = {"artillery", "sp artillery", "rocket artillery",
                   "sp rocket artillery", "railroad gun"}
ARTILLERY_CATEGORIES = {"artillery"}

TERRAIN_LABELS = {
    "plains": "plains", "hills": "hills", "mountains": "mountains",
    "forest": "forest", "urban": "urban", "sea": "sea",
    "enemy_territory": "enemyTerritory",
}


def _campaign_rules(campaign_id: int, path=None) -> dict:
    with db.connect(path) as conn:
        row = conn.execute("SELECT game, doctrine, nation FROM campaign WHERE id = ?",
                           (int(campaign_id),)).fetchone()
    game = row["game"] if row else "call_of_war"
    doctrine = (row["doctrine"] if row else "") or "Allies"
    ruleset_row = db.active_ruleset(game, path=path)
    if ruleset_row is None:
        return {"ruleset": None, "units": [], "modifiers": {}, "doctrine": doctrine,
                "game": game, "source": "no ruleset in the database"}
    ruleset = dict(ruleset_row)
    units = db.units_for(ruleset["id"], doctrine, path=path)
    if not units:
        doctrine = "Allies"
        units = db.units_for(ruleset["id"], doctrine, path=path)
    try:
        modifiers = {item["key"]: item["value"]
                     for item in db.rules(ruleset["id"], "doctrine_modifiers", path=path)}
    except Exception:                     # noqa: BLE001 - modifiers are optional
        modifiers = {}
    return {"ruleset": ruleset, "units": units, "modifiers": modifiers,
            "doctrine": doctrine, "game": game, "source": ruleset.get("source", "")}


def _unit_key(unit: dict) -> str:
    return validation.normalise_key(unit.get("generic_name")) + "|" + \
        validation.normalise_key(unit.get("unit_name"))


def _find_unit(units: list[dict], name: str) -> list[dict]:
    wanted = validation.normalise_key(name)
    if not wanted:
        return []
    out = []
    for unit in units:
        generic = validation.normalise_key(unit.get("generic_name"))
        named = validation.normalise_key(unit.get("unit_name"))
        if wanted == generic or wanted == named:
            out.append(unit)
    if not out:
        # One safe fallback: singular/plural or a visible partial generic name.
        for unit in units:
            generic = validation.normalise_key(unit.get("generic_name"))
            if wanted and generic and (wanted in generic or generic in wanted):
                out.append(unit)
    return out


def _pick_unit(units: list[dict], name: str, level, uncertainty: list[str]) -> dict | None:
    found = _find_unit(units, name)
    if not found:
        return None
    unique: dict[str, dict] = {}
    for unit in found:
        unique[_unit_key(unit)] = unit
    choices = list(unique.values())
    generic = str(choices[0].get("generic_name") or name)
    if level is not None:
        exact = [u for u in choices if int(u.get("level") or 0) == int(level)]
        if exact:
            return exact[0]
        lowest = sorted(choices, key=lambda u: int(u.get("level") or 0))[0]
        uncertainty.append(
            f"{generic} level {level} is not in the local unit table; "
            f"calculation uses level {lowest.get('level')}")
        return lowest
    lowest = sorted(choices, key=lambda u: int(u.get("level") or 0))[0]
    uncertainty.append(
        f"{generic} level is not visible; calculation uses the minimum level "
        f"{lowest.get('level')}")
    return lowest


def _army_label(record: dict) -> str:
    return record.get("display_name") or record.get("name") or "Unknown army"


def _build_stacks(record: dict, context: dict, terrain: str,
                  uncertainty: list[str]) -> tuple[list, list[str], list[dict]]:
    stacks: list = []
    unresolved: list[str] = []
    supports: list[dict] = []
    units = context["units"]
    doctrine = context["doctrine"]
    modifiers = context["modifiers"]
    entries = record.get("unit_types") or []
    if not entries:
        uncertainty.append(f"{_army_label(record)}: composition is not visible")
        return stacks, unresolved, supports
    overall_hp = record.get("health_percent")
    if overall_hp is None and record.get("health_current") is not None and record.get("health_max"):
        overall_hp = round(100.0 * float(record["health_current"]) / float(record["health_max"]), 1)
    base_uncertainty = len(uncertainty)
    for entry in entries:
        name = str(entry.get("type") or "").strip()
        try:
            count = int(float(entry.get("count") or 0))
        except (TypeError, ValueError):
            count = 0
        if not name or count <= 0:
            unresolved.append(f"{name or 'unknown unit'} (quantity not visible)")
            uncertainty.append(f"{_army_label(record)}: quantity for {name or 'a unit'} is not visible")
            continue
        level = entry.get("level")
        unit = _pick_unit(units, name, level, uncertainty)
        if unit is None:
            unresolved.append(name)
            uncertainty.append(f"{_army_label(record)}: '{name}' is not in the local unit table")
            continue
        tuned = rules.apply_doctrine(unit, doctrine, modifiers)
        hp_pct = entry.get("hp_percent")
        if hp_pct is None:
            hp_pct = overall_hp
        if hp_pct is None:
            hp_pct = 100.0
            if len(uncertainty) <= base_uncertainty or not any(
                    "health" in item and _army_label(record) in item for item in uncertainty):
                uncertainty.append(
                    f"{_army_label(record)}: army health is not visible; "
                    "calculation assumes 100% hitpoints")
        hp_pct = max(0.1, min(100.0, float(hp_pct)))
        stack = combat.render_stack(tuned, int(tuned.get("level") or 1), count, hp_pct, terrain)
        stacks.append(stack)
        category = (unit.get("category") or "").lower()
        generic = validation.normalise_key(unit.get("generic_name"))
        if (unit.get("armor_class") or "").lower() == "airplane" or category in AIR_CATEGORIES:
            supports.append({"role": "air", "type": unit.get("generic_name"),
                             "count": count, "level": unit.get("level")})
        if category in ARTILLERY_CATEGORIES or generic in ARTILLERY_NAMES:
            supports.append({"role": "artillery", "type": unit.get("generic_name"),
                             "count": count, "level": unit.get("level")})
    if not stacks and not unresolved:
        uncertainty.append(f"{_army_label(record)}: no complete unit rows were visible")
    return stacks, unresolved, supports


def _terrain_notes(stacks: list, terrain: str, label: str) -> list[str]:
    notes = []
    seen = set()
    for stack in stacks:
        key = stack.unit_key
        if key in seen:
            continue
        seen.add(key)
        bonus = stack.terrain_strength.get(terrain)
        if bonus:
            notes.append(f"{label}: {stack.unit_key} has {bonus * 100:+.0f}% terrain strength "
                         f"on {terrain}")
        else:
            notes.append(f"{label}: no stored strength modifier for {stack.unit_key} on {terrain}")
    return notes


def _dominant_armor(stacks: list, record: dict, context: dict) -> tuple[str | None, dict]:
    counts: dict[str, float] = {}
    for entry in record.get("unit_types") or []:
        found = _find_unit(context["units"], str(entry.get("type") or ""))
        if not found:
            continue
        unit = found[0]
        cls = rules.armour_class_of(unit)
        counts[cls] = counts.get(cls, 0.0) + float(entry.get("count") or 0)
    if not counts:
        return None, {}
    return max(counts, key=counts.get), counts


def _active_counters(units: list[dict], friendly: list[dict], target: str) -> list[dict]:
    out = []
    for entry in friendly:
        name = str(entry.get("type") or "")
        found = _find_unit(units, name)
        if not found:
            continue
        unit = found[0]
        damage = ((unit.get("combat") or {}).get(target) or {}).get("attack") or 0
        if damage > 0:
            out.append({"type": unit.get("generic_name"), "count": entry.get("count"),
                        "level": entry.get("level"), "attack_vs_target": damage})
    return out


def assess(campaign_id: int, friendly_record_id: int, opposing_record_id: int,
           friendly_attacks: bool = True, friendly_terrain: str = "plains",
           opposing_terrain: str = "plains", friendly_home: bool = False,
           opposing_home: bool = False, friendly_protection_pct: float = 0.0,
           opposing_protection_pct: float = 0.0, runs: int = 120,
           doctrine: str | None = None, path=None) -> dict:
    """Compare two remembered armies with the sourced combat rules."""
    from . import military
    friendly = military.get_army(int(friendly_record_id), path=path)
    opposing = military.get_army(int(opposing_record_id), path=path)
    if friendly is None or opposing is None:
        raise ValueError("Both army records must exist in the campaign memory.")
    if int(friendly.get("campaign_id")) != int(campaign_id) or \
            int(opposing.get("campaign_id")) != int(campaign_id):
        raise ValueError("Both army records must belong to this campaign.")
    moment = military._now_dt()
    friendly = military._decorate_army(friendly, moment, military.DEFAULT_STALE_HOURS)
    opposing = military._decorate_army(opposing, moment, military.DEFAULT_STALE_HOURS)
    friendly_terrain = friendly_terrain if friendly_terrain in rules.TERRAINS else "plains"
    opposing_terrain = opposing_terrain if opposing_terrain in rules.TERRAINS else "plains"
    context = _campaign_rules(campaign_id, path=path)
    if doctrine:
        context["doctrine"] = doctrine
        context["units"] = (db.units_for(context["ruleset"]["id"], doctrine, path=path)
                            if context.get("ruleset") else [])
    ruleset = context.get("ruleset") or {}
    uncertainty: list[str] = []
    if not friendly.get("confirmed") or not opposing.get("confirmed"):
        uncertainty.append("One or both armies are provisional observations; confirm the "
                           "records before relying on the estimate.")
    for record in (friendly, opposing):
        if record.get("freshness") != "current":
            uncertainty.append(f"{_army_label(record)} is outdated; its last known "
                               "composition may have changed.")
        if record.get("source_kind") == "map_counter":
            uncertainty.append(f"{_army_label(record)} is a map counter without composition.")
    uncertainty.append("Combat rolls a random factor of -20% to +20% each round, so a "
                       "single battle can differ from the estimate.")
    uncertainty.append("Hidden reinforcements, forts and unobserved terrain effects are "
                       "not included.")
    if not context.get("units"):
        uncertainty.append("No unit table is available for this game; per-unit damage "
                           "cannot be calculated.")
    friendly_stacks, friendly_unresolved, friendly_support = _build_stacks(
        friendly, context, friendly_terrain, uncertainty)
    opposing_stacks, opposing_unresolved, opposing_support = _build_stacks(
        opposing, context, opposing_terrain, uncertainty)
    ok = bool(friendly_stacks and opposing_stacks and context.get("units"))
    if not ok:
        missing_friendly = not friendly_stacks
        missing_opposing = not opposing_stacks
        return {
            "ok": False, "campaign_id": int(campaign_id),
            "friendly": _summary(friendly), "opposing": _summary(opposing),
            "friendly_attacks": bool(friendly_attacks),
            "friendly_terrain": friendly_terrain, "opposing_terrain": opposing_terrain,
            "friendly_home": bool(friendly_home), "opposing_home": bool(opposing_home),
            "unresolved": {"friendly": friendly_unresolved, "opposing": opposing_unresolved},
            "missing": ([f"{_army_label(friendly)} has no usable composition"] if missing_friendly else [])
                       + ([f"{_army_label(opposing)} has no usable composition"] if missing_opposing else []),
            "uncertainty": uncertainty,
            "ruleset": {key: ruleset.get(key) for key in
                        ("id", "name", "game_version", "source", "verified_on", "notes")},
            "doctrine": context.get("doctrine"),
            "support": {"friendly": friendly_support, "opposing": opposing_support},
            "terrain_notes": [], "counters": [], "defensive_advantages": [],
            "error": ("Composition is incomplete for one or both armies. Open the Army "
                      "Information panel for the named army and collect the unit table."),
        }

    # Direction: the combat simulator's attacker/defender map to friendly/opposing.
    if friendly_attacks:
        attacker, defender = friendly_stacks, opposing_stacks
        terrain_attack, terrain_defence = friendly_terrain, opposing_terrain
        attacker_home, defender_home = friendly_home, opposing_home
        attacker_protection, defender_protection = friendly_protection_pct, opposing_protection_pct
    else:
        attacker, defender = opposing_stacks, friendly_stacks
        terrain_attack, terrain_defence = opposing_terrain, friendly_terrain
        attacker_home, defender_home = opposing_home, friendly_home
        attacker_protection, defender_protection = opposing_protection_pct, friendly_protection_pct
    runs = max(1, min(int(runs or 120), 2000))
    kwargs = dict(terrain_attack=terrain_attack, terrain_defence=terrain_defence,
                  attacker_home=attacker_home, defender_home=defender_home,
                  attacker_reduction_pct=attacker_protection,
                  defender_reduction_pct=defender_protection)
    single = combat.simulate_battle(attacker, defender, **kwargs)
    sim = combat.monte_carlo(attacker, defender, runs=runs, seed=1234, **kwargs)
    if friendly_attacks:
        friendly_win = sim["win_rate_pct"]
        opposing_win = sim["loss_rate_pct"]
        friendly_hp_range = (sim["attacker_hp_pct_p10"], sim["attacker_hp_pct_p90"])
        opposing_hp_range = (sim["defender_hp_pct_p10"], sim["defender_hp_pct_p90"])
    else:
        friendly_win = sim["loss_rate_pct"]
        opposing_win = sim["win_rate_pct"]
        friendly_hp_range = (sim["defender_hp_pct_p10"], sim["defender_hp_pct_p90"])
        opposing_hp_range = (sim["attacker_hp_pct_p10"], sim["attacker_hp_pct_p90"])

    def effective(stacks: list, terrain: str, home: bool) -> dict:
        att, _ = combat.damage_potential(stacks, "attack", terrain, home)
        dfs, _ = combat.damage_potential(stacks, "defense", terrain, home)
        return {
            "visible_hp": round(sum(s.count * s.hp_each for s in stacks), 1),
            "attack_potential": round(sum(att.values()), 2),
            "defense_potential": round(sum(dfs.values()), 2),
            "unit_count": int(sum(s.count for s in stacks)),
        }
    friendly_eff = effective(friendly_stacks, friendly_terrain, friendly_home)
    opposing_eff = effective(opposing_stacks, opposing_terrain, opposing_home)
    ratio = None
    if opposing_eff["visible_hp"] > 0:
        ratio = round(friendly_eff["visible_hp"] / opposing_eff["visible_hp"], 2)

    dominant, armor_counts = _dominant_armor(opposing_stacks, opposing, context)
    counters = []
    if dominant:
        for item in rules.counter_units(context["units"], dominant, top=4):
            counters.append({**item, "target_class": dominant})
    active_counters = _active_counters(context["units"], friendly.get("unit_types") or [],
                                       dominant) if dominant else []
    terrain_notes = []
    terrain_notes.extend(_terrain_notes(friendly_stacks, friendly_terrain, "Friendly"))
    terrain_notes.extend(_terrain_notes(opposing_stacks, opposing_terrain, "Opposing"))
    defensive = []
    if defending_record_terrain := (opposing_terrain if friendly_attacks else friendly_terrain):
        defensive.append(f"Defender fights on {defending_record_terrain}; terrain strength "
                         "modifiers are applied from the local rules.")
    if (opposing_home if friendly_attacks else friendly_home):
        defensive.append("Home defence adds +15% damage potential and +15% damage reduction.")
    fort = opposing_protection_pct if friendly_attacks else friendly_protection_pct
    if fort:
        defensive.append(f"Fortification reduction of {fort:g}% is applied to incoming damage.")
    side_warning = ""
    if opposing.get("side") in ("friendly", "allied"):
        side_warning = (f"Opposing army is classified as {opposing.get('side')}. This is an "
                        "informational comparison, not a hostile plan.")
    return {
        "ok": True, "campaign_id": int(campaign_id),
        "friendly": _summary(friendly), "opposing": _summary(opposing),
        "friendly_attacks": bool(friendly_attacks),
        "friendly_terrain": friendly_terrain, "opposing_terrain": opposing_terrain,
        "friendly_home": bool(friendly_home), "opposing_home": bool(opposing_home),
        "runs": runs, "friendly_win_pct": round(friendly_win, 1),
        "opposing_win_pct": round(opposing_win, 1),
        "inconclusive_pct": round(sim["inconclusive_pct"], 1),
        "rounds_median": sim["rounds_median"],
        "friendly_hp_range": [round(value, 1) for value in friendly_hp_range],
        "opposing_hp_range": [round(value, 1) for value in opposing_hp_range],
        "single_battle": {
            "outcome": single["outcome"], "rounds": single["rounds"],
            "attacker_hp_remaining_pct": round(single["attacker_hp_remaining_pct"], 1),
            "defender_hp_remaining_pct": round(single["defender_hp_remaining_pct"], 1),
        },
        "sim": sim,
        "effectiveness": {
            "friendly": friendly_eff, "opposing": opposing_eff,
            "visible_hp_ratio_friendly_to_opposing": ratio,
        },
        "support": {"friendly": friendly_support, "opposing": opposing_support},
        "air_support": {
            "friendly": [item for item in friendly_support if item["role"] == "air"],
            "opposing": [item for item in opposing_support if item["role"] == "air"],
        },
        "artillery_support": {
            "friendly": [item for item in friendly_support if item["role"] == "artillery"],
            "opposing": [item for item in opposing_support if item["role"] == "artillery"],
        },
        "dominant_opposing_armor": dominant,
        "opposing_armor_mix": armor_counts,
        "counters": counters,
        "active_counters": active_counters,
        "terrain_notes": terrain_notes,
        "defensive_advantages": defensive,
        "unresolved": {"friendly": friendly_unresolved, "opposing": opposing_unresolved},
        "missing": [],
        "uncertainty": uncertainty,
        "side_warning": side_warning,
        "ruleset": {key: ruleset.get(key) for key in
                    ("id", "name", "game_version", "source", "verified_on", "notes")},
        "doctrine": context.get("doctrine"),
    }


def _summary(record: dict) -> dict:
    return {
        "id": record.get("id"), "army_id": record.get("army_id"),
        "name": record.get("name"), "display_name": _army_label(record),
        "owner": record.get("owner"), "coalition": record.get("coalition"),
        "side": record.get("side"), "location": record.get("location"),
        "freshness": record.get("freshness"), "confidence": record.get("confidence"),
        "confirmed": record.get("confirmed"), "source_kind": record.get("source_kind"),
        "unit_types": record.get("unit_types") or [],
        "health_percent": record.get("health_percent"),
    }


def assessment_text(report: dict) -> str:
    lines = ["ARMY COMBAT ASSESSMENT (advisory only; local rules) "]
    friendly = report.get("friendly") or {}
    opposing = report.get("opposing") or {}
    lines.append(f"Friendly: {friendly.get('display_name')} [{friendly.get('side')}, "
                 f"{friendly.get('freshness')}] at {friendly.get('location') or 'unknown'}")
    lines.append(f"Opposing: {opposing.get('display_name')} [{opposing.get('side')}, "
                 f"{opposing.get('freshness')}] at {opposing.get('location') or 'unknown'}")
    lines.append(f"Doctrine: {report.get('doctrine')}  |  Friendly attacks: "
                 f"{'yes' if report.get('friendly_attacks') else 'no'}")
    lines.append(f"Terrain: friendly {report.get('friendly_terrain')}, "
                 f"opposing {report.get('opposing_terrain')}")
    ruleset = report.get("ruleset") or {}
    if ruleset.get("id"):
        lines.append(f"Ruleset: {ruleset.get('id')} ({ruleset.get('verified_on')})")
    if not report.get("ok"):
        lines.append("")
        lines.append("Assessment unavailable: " + (report.get("error") or "missing data"))
        for item in report.get("missing") or []:
            lines.append(f"- {item}")
        for item in report.get("unresolved", {}).get("friendly") or []:
            lines.append(f"- Unresolved friendly unit: {item}")
        for item in report.get("unresolved", {}).get("opposing") or []:
            lines.append(f"- Unresolved opposing unit: {item}")
    else:
        lines.append("")
        lines.append(f"Estimated friendly battle win chance: {report['friendly_win_pct']:.1f}% "
                     f"over {report['runs']} simulated battles.")
        lines.append(f"Opposing win chance (includes mutual destruction): "
                     f"{report['opposing_win_pct']:.1f}%  |  Inconclusive: "
                     f"{report['inconclusive_pct']:.1f}%")
        lines.append(f"Median battle length: {report['rounds_median']} rounds "
                     f"(30 minutes each).")
        lines.append(f"Friendly remaining hitpoints when the friendly side wins: "
                     f"{report['friendly_hp_range'][0]:.0f}-{report['friendly_hp_range'][1]:.0f}%.")
        lines.append(f"Opposing remaining hitpoints when the opposing side wins: "
                     f"{report['opposing_hp_range'][0]:.0f}-{report['opposing_hp_range'][1]:.0f}%.")
        eff = report["effectiveness"]
        lines.append(f"Estimated visible hitpoints: friendly {eff['friendly']['visible_hp']:.0f}, "
                     f"opposing {eff['opposing']['visible_hp']:.0f} "
                     f"(ratio {eff['visible_hp_ratio_friendly_to_opposing']}).")
        lines.append(f"Estimated attack potential: friendly "
                     f"{eff['friendly']['attack_potential']:.1f}, opposing "
                     f"{eff['opposing']['attack_potential']:.1f}. Defense potential: friendly "
                     f"{eff['friendly']['defense_potential']:.1f}, opposing "
                     f"{eff['opposing']['defense_potential']:.1f}.")
        if report.get("side_warning"):
            lines.append("WARNING: " + report["side_warning"])
        support = report.get("support") or {}
        for side in ("friendly", "opposing"):
            air = [f"{item['type']} x{item['count']} L{item['level']}" for item in support.get(side, [])
                   if item["role"] == "air"]
            art = [f"{item['type']} x{item['count']} L{item['level']}" for item in support.get(side, [])
                   if item["role"] == "artillery"]
            lines.append(f"{side.title()} air support: {', '.join(air) or 'none visible'}")
            lines.append(f"{side.title()} artillery support: {', '.join(art) or 'none visible'}")
        if report.get("dominant_opposing_armor"):
            lines.append(f"Opposing dominant armour class: {report['dominant_opposing_armor']}")
        if report.get("active_counters"):
            text = ", ".join(f"{item['type']} x{item['count']} "
                             f"(attack {item['attack_vs_target']:g})"
                             for item in report["active_counters"])
            lines.append(f"Friendly units that counter it: {text}")
        else:
            lines.append("Friendly units that counter the opposing armour class: none visible")
        if report.get("counters"):
            text = ", ".join(f"{item['unit']} L{item['level']} "
                             f"(damage {item['damage']:g} vs {item['target_class']})"
                             for item in report["counters"])
            lines.append(f"Practical production counters: {text}")
        if report.get("terrain_notes"):
            lines.append("Terrain considerations:")
            lines.extend("  - " + note for note in report["terrain_notes"])
        if report.get("defensive_advantages"):
            lines.append("Defensive advantages applied:")
            lines.extend("  - " + note for note in report["defensive_advantages"])
    if report.get("uncertainty"):
        lines.append("")
        lines.append("Uncertainty and limits:")
        for item in report["uncertainty"]:
            lines.append(f"- {item}")
    if report.get("unresolved", {}).get("friendly"):
        lines.append("Unresolved friendly units: " + ", ".join(report["unresolved"]["friendly"]))
    if report.get("unresolved", {}).get("opposing"):
        lines.append("Unresolved opposing units: " + ", ".join(report["unresolved"]["opposing"]))
    lines.append("")
    lines.append("Advisory only. Final decisions stay with the player. Capability is not "
                 "hostile intent.")
    return "\n".join(lines)


def short_summary(report: dict) -> str:
    if not report.get("ok"):
        return "Combat assessment unavailable: composition is incomplete."
    return (f"Friendly win chance {report['friendly_win_pct']:.0f}% over {report['runs']} runs "
            f"(median {report['rounds_median']} rounds; terrain {report['friendly_terrain']} "
            f"vs {report['opposing_terrain']}; opposing armour "
            f"{report.get('dominant_opposing_armor') or 'unknown'}).")
