"""Strategic analysis engine.

Rule-based and arithmetic first, so every recommendation is explainable and
repeatable. The language model only writes prose around these facts.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import combat, rules

PRIORITIES = ("Critical", "High", "Medium", "Low")


def _priority_rank(priority: str) -> int:
    return PRIORITIES.index(priority) if priority in PRIORITIES else len(PRIORITIES)


def rec(category, priority, title, evidence, action, benefit="", risk="", confidence="Moderate", stats=None):
    return {
        "category": category,
        "priority": priority,
        "title": title,
        "evidence": evidence,
        "action": action,
        "benefit": benefit,
        "risk": risk,
        "confidence": confidence,
        "stats": stats or {},
    }


def _confidence_label(score: float, stale: bool) -> str:
    if stale:
        return "Low (from old observation)"
    if score >= 0.8:
        return "High"
    if score >= 0.55:
        return "Moderate"
    return "Low"


def unit_index(units: list[dict]) -> dict[str, dict]:
    """Map lower-case names and generic names to a unit row (highest level wins)."""
    index: dict[str, dict] = {}
    for unit in units:
        for key in (unit["generic_name"].lower(), unit["unit_name"].lower()):
            current = index.get(key)
            if not current or unit["level"] >= current["level"]:
                index[key] = unit
    return index


def find_unit(name: str, units: list[dict], index: dict[str, dict] | None = None) -> dict | None:
    index = index or unit_index(units)
    key = (name or "").strip().lower()
    if key in index:
        return index[key]
    for candidate, unit in index.items():
        if key and (key in candidate or candidate in key):
            return unit
    return None


def army_stacks(army: dict, units: list[dict], doctrine: str, modifiers: dict) -> tuple[list, list[str]]:
    """Convert a vision/OCR army into combat stacks. Returns (stacks, unresolved names)."""
    stacks, unresolved = [], []
    index = unit_index(units)
    for entry in army.get("units", []):
        unit = find_unit(entry.get("type", ""), units, index)
        if not unit:
            unresolved.append(entry.get("type", "?"))
            continue
        tuned = rules.apply_doctrine(unit, doctrine, modifiers)
        level_row = next(
            (u for u in units if u["generic_name"] == tuned["generic_name"] and u["level"] == entry.get("level", 1)),
            None,
        )
        if level_row:
            tuned = rules.apply_doctrine(level_row, doctrine, modifiers)
        hp = entry.get("hp_percent") or 100.0
        stacks.append(combat.render_stack(tuned, tuned["level"], int(entry["count"]), hp))
    return stacks, unresolved


def _age_hours(observed_at: str) -> float:
    try:
        stamp = datetime.fromisoformat(observed_at)
    except ValueError:
        return 999.0
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds() / 3600.0


def analyser(state: dict, units: list[dict], doctrine: str, modifiers: dict,
             stale_after_hours: float = 6.0, changes: list[str] | None = None,
             campaign_id: int | None = None) -> list[dict]:
    """Produce prioritised recommendations from one intelligence picture.

    Everything here is arithmetic on observed data. The language model never adds
    facts, it only explains these lines in words.
    """
    recommendations: list[dict] = []
    changes = changes or []
    own = [a for a in state.get("armies", []) if a.get("relation") == "self"]
    enemy = [a for a in state.get("armies", []) if a.get("relation") == "enemy"]
    provinces = state.get("provinces", [])
    resources = state.get("resources", {}) or {}

    # --- 1. Duels: an enemy army and our army near each other -----------------
    for foe in enemy:
        foe_stacks, foe_missing = army_stacks(foe, units, doctrine, modifiers)
        if not foe_stacks:
            continue
        best = None
        for friend in own:
            mine, _ = army_stacks(friend, units, doctrine, modifiers)
            if not mine:
                continue
            sim = combat.monte_carlo(mine, foe_stacks, runs=120)
            score = sim["win_rate_pct"]
            if best is None or score > best[0]:
                best = (score, friend, mine, sim)
        if not best:
            continue
        win_rate, friend, mine, sim = best
        foe_desc = ", ".join(f"{u['type']} x{u['count']}" for u in foe.get("units", [])) or "unknown units"
        stale = _age_hours(foe.get("observed_at", "")) > stale_after_hours
        tag = "old sighting" if stale else "current sighting"
        if win_rate < 45:
            recommendations.append(
                rec(
                    "Military",
                    "Critical" if win_rate < 25 else "High",
                    f"Enemy force is stronger than your {friend.get('province') or 'nearby'} army",
                    f"{tag}: {foe.get('owner', 'enemy')} with {foe_desc} in "
                    f"{foe.get('province') or 'an unlabelled province'}. Simulated win chance for your "
                    f"{', '.join(u['type'] + ' x' + str(u['count']) for u in friend.get('units', []))}: "
                    f"{win_rate:.0f}% over {sim['runs']} runs.",
                    "Reinforce with units that damage the enemy's armour class, or pull back behind a "
                    "fortified province centre before the next combat round.",
                    f"Raising your damage output above the enemy's raises the win chance; the simulation "
                    f"puts your surviving hitpoints at {sim['attacker_hp_pct_p10']:.0f}-"
                    f"{sim['attacker_hp_pct_p90']:.0f}% when you win.",
                    "Numbers are from one screenshot. Hidden reinforcements are not visible and cannot be "
                    "counted. Combat has a -20%..+20% roll each round.",
                    _confidence_label(float(foe.get("confidence") or 0.4), stale),
                    {"win_rate_pct": round(win_rate, 1), "sim": sim, "unresolved_units": foe_missing},
                )
            )
        elif win_rate > 75:
            recommendations.append(
                rec(
                    "Military",
                    "Medium",
                    f"Favourable attack opportunity against {foe.get('owner', 'enemy')}",
                    f"{tag}: {foe_desc} at {foe.get('province') or 'unknown province'}. Your nearest army "
                    f"wins {win_rate:.0f}% of {sim['runs']} simulated battles.",
                    "Attack while the composition stays the same. Confirm the enemy has no reinforcement "
                    "within one combat round (30 minutes).",
                    "A favourable loss ratio now can remove a threat before it grows.",
                    "The enemy may retreat or be reinforced. Attacking costs movement time.",
                    _confidence_label(foe.get("confidence", 0.4), stale),
                    {"win_rate_pct": round(win_rate, 1), "sim": sim},
                )
            )

    # --- 2. Weakest border ----------------------------------------------------
    own_provinces = [p for p in provinces if p.get("relation") == "self"]
    if own_provinces:
        garrison: dict[str, float] = {}
        for friend in own:
            name = (friend.get("province") or "").lower()
            strength = sum(
                (find_unit(u.get("type", ""), units) or {}).get("hitpoints", 10) * (u.get("count") or 0)
                for u in friend.get("units", [])
            )
            garrison[name] = garrison.get(name, 0.0) + strength
        weakest = sorted(own_provinces, key=lambda p: garrison.get((p.get("name") or "").lower(), 0.0))
        target = weakest[0]
        strength = garrison.get((target.get("name") or "").lower(), 0.0)
        neighbours = [a for a in enemy]
        if strength <= 0 or neighbours:
            recommendations.append(
                rec(
                    "Military",
                    "High" if strength <= 0 and neighbours else "Medium",
                    f"Exposed province: {target.get('name')}",
                    f"{target.get('name')} is yours, terrain {target.get('terrain')}, morale "
                    f"{target.get('morale') if target.get('morale') is not None else 'unknown'}%, "
                    f"garrison strength {strength:.0f}. Visible enemy armies: {len(neighbours)}.",
                    "Move a garrison into the province centre, or keep a mobile reserve one province back.",
                    "A garrison at the province centre prevents instant conquest and forces a battle.",
                    "Splitting forces weakens your main attack. Balance both needs.",
                    _confidence_label(target.get("confidence", 0.4), False),
                    {"garrison_strength": strength, "visible_enemy_armies": len(neighbours)},
                )
            )

    # --- 3. Enemy composition and counters ------------------------------------
    armour_counts: dict[str, float] = {}
    index = unit_index(units)
    for foe in enemy:
        for entry in foe.get("units", []):
            unit = find_unit(entry.get("type", ""), units, index)
            if not unit:
                continue
            cls = rules.armour_class_of(unit)
            armour_counts[cls] = armour_counts.get(cls, 0.0) + (entry.get("count") or 0)
    if armour_counts:
        total = sum(armour_counts.values()) or 1
        dominant = max(armour_counts, key=armour_counts.get)
        counters = rules.counter_units(units, dominant, top=4)
        share = armour_counts[dominant] / total * 100
        recommendations.append(
            rec(
                "Military",
                "High" if share > 50 else "Medium",
                f"Build counter-units against {dominant.replace('_', ' ')}",
                f"Visible enemy composition: "
                + ", ".join(f"{k.replace('_', ' ')} {v * 100 / total:.0f}%" for k, v in armour_counts.items())
                + f". Dominant class: {dominant.replace('_', ' ')} at {share:.0f}%.",
                "Produce "
                + ", ".join(
                    f"{c['unit']} L{c['level']} ({c['damage']:g} damage vs {dominant.replace('_', ' ')}, "
                    f"{c['damage_per_1000_cost']:g} damage per 1000 resources)"
                    for c in counters)
                + ". Conventional units only; secret weapons need a Secret Lab.",
                "High damage per unit against the class the enemy fields most.",
                "Composition can change. These are the units seen, not the units that exist.",
                "Moderate",
                {"composition": armour_counts, "counters": counters},
            )
        )

    # --- 4. Economy ----------------------------------------------------------
    warnings = []
    for resource in ("food", "goods", "metal", "oil", "rare", "money", "manpower"):
        value = resources.get(resource)
        if value is None:
            continue
        if value <= 0:
            warnings.append(f"{resource} is exhausted")
    if warnings:
        recommendations.append(
            rec(
                "Economy",
                "Critical",
                "Resource shortage stops production",
                "; ".join(warnings) + ".",
                "Pause non-essential builds and trade or conquer the missing resource type.",
                "Production resumes and upkeep stays paid.",
                "Selling resources on the market loses value.",
                "Moderate",
                {"resources": resources},
            )
        )
    cheap = [u for u in units if u.get("costs") and u["costs"].get("manpower")]
    if cheap and resources:
        cheapest = min(cheap, key=lambda u: sum(v for v in u["costs"].values() if v))
        affordable = [
            r for r in ("food", "goods", "metal", "money", "manpower")
            if resources.get(r) is not None
            and resources[r] < cheapest["costs"].get(r, 0) * 5
        ]
        if affordable:
            recommendations.append(
                rec(
                    "Economy",
                    "Medium",
                    f"Stock is low against production cost ({', '.join(affordable)})",
                    f"Lowest-cost unit available is {cheapest['generic_name']} L{cheapest['level']} at "
                    + ", ".join(f"{k} {v}" for k, v in cheapest["costs"].items() if v) + ".",
                    "Keep at least five production runs of each resource in stock before starting a new "
                    "unit line or building upgrade.",
                    "Prevents a stalled production queue during a fight.",
                    "The screenshot may not show your full income; check the province list.",
                    "Low",
                    {"cheapest_unit": cheapest["generic_name"], "low_resources": affordable},
                )
            )

    # --- 5. Morale and uprisings --------------------------------------------
    for province in own_provinces:
        morale = province.get("morale")
        if morale is None or morale >= 30:
            continue
        recommendations.append(
            rec(
                "Military",
                "High",
                f"Uprising risk in {province.get('name')}",
                f"Morale {morale:.0f}% is below the 30% uprising threshold.",
                "Station a garrison (strength 10 or more removes the uprising chance at 25% morale) and "
                "add a propaganda office if the province matters.",
                "Holding the province keeps its production and blocks an easy enemy landing.",
                "Garrison troops are not available at the front.",
                "High",
                {"morale": morale},
            )
        )

    # --- 5b. Enemy provinces that look empty --------------------------------
    enemy_provinces = [p for p in provinces if p.get("relation") == "enemy"]
    enemy_tiles = {(a.get("province") or "").lower() for a in enemy}
    occupied_tiles = {(a.get("province") or "").lower() for a in state.get("armies", [])}
    for province in enemy_provinces:
        name = (province.get("name") or "").lower()
        if (name and name not in enemy_tiles and name not in occupied_tiles
                and (province.get("morale") or 100) < 60
                and (province.get("confidence") or 0) >= 0.7):
            recommendations.append(
                rec(
                    "Military",
                    "Low",
                    f"Possible opening at {province.get('name')}",
                    f"{province.get('name')} is an enemy province with morale "
                    f"{province.get('morale')}% and no enemy army is visible on it in this capture. "
                    "That is an absence of evidence, not proof that it is empty.",
                    "Scout the province with a cheap fast unit before you commit. If it stays empty, "
                    "a small force can take the province centre.",
                    "Low-morale provinces are also close to uprising and are cheap to flip.",
                    "Enemy units may be hidden behind fog, bunkers level 3+, or outside the screen.",
                    "Low (absence of evidence)",
                    {"morale": province.get("morale"), "terrain": province.get("terrain")},
                )
            )
            break

    # --- 5c. Defensive positions that are worth keeping ---------------------
    strong_terrain = {"mountains": 0.5, "forest": 0.2, "urban": 0.5, "hills": 0.2}
    for province in own_provinces:
        terrain = province.get("terrain") or ""
        if terrain not in strong_terrain:
            continue
        strength = sum(
            (find_unit(u.get("type", ""), units) or {}).get("hitpoints", 10) * (u.get("count") or 0)
            for friend in own
            if (friend.get("province") or "").lower() == (province.get("name") or "").lower()
            for u in friend.get("units", [])
        )
        if strength <= 0:
            continue
        bonus = strong_terrain[terrain] * 100
        recommendations.append(
            rec(
                "Military",
                "Medium",
                f"Hold {province.get('name')} - good defensive ground",
                f"Your garrison in {province.get('name')} has about {strength:.0f} hitpoints and the "
                f"terrain is {terrain} (+{bonus:.0f}% strength for many units).",
                "Fight the defence in this province rather than in open plains next to it. Terrain "
                "strength raises damage and is free.",
                "The same units do more damage on this ground, so fewer units are needed to hold.",
                "Artillery is weak here; keep the guns one province back.",
                "Moderate",
                {"terrain_bonus_percent": bonus, "garrison_hitpoints": strength},
            )
        )
        break

    # --- 5d. What the enemy did since the last look -------------------------
    activity = [c for c in changes if "army" in c.lower() or "no longer visible" in c.lower()]
    if activity:
        recommendations.append(
            rec(
                "Intelligence",
                "High",
                "Enemy activity changed since the last look",
                "; ".join(activity[:4]) + ("." if not activity[-1].endswith(".") else ""),
                "Re-check the affected border before you move. A formation that disappeared may "
                "have moved toward you and is simply out of the current view.",
                "A quick reaction beats a surprise attack on a weak province.",
                "Movement direction is not visible; the enemy may also have retreated.",
                "Moderate",
                {"changes": activity[:6]},
            )
        )

    # --- 5e. Coalition and ally exposure ------------------------------------
    allies = [entry for entry in state.get("diplomacy", []) if entry.get("relation") == "alliance"]
    for ally in allies[:2]:
        enemy_neighbours = [a for a in enemy if a.get("owner") and ally.get("nation") in str(a.get("owner"))]
        recommendations.append(
            rec(
                "Diplomacy",
                "Medium" if enemy_neighbours else "Low",
                f"Coalition check: {ally.get('nation')}",
                f"{ally.get('nation')} is an ally. "
                + (f"Visible enemy forces of that nation: {len(enemy_neighbours)}." if enemy_neighbours
                   else "No enemy army of that nation is visible in this capture."),
                "Ask the ally to hold its border and tell you which provinces it cannot defend. "
                "Cover the gap yourself only if it borders your core.",
                "A shared front stops the enemy from concentrating on one of you.",
                "An ally may not answer, or may use the information for its own plans.",
                "Low",
                {"ally": ally.get("nation"), "visible_enemy_armies": len(enemy_neighbours)},
            )
        )
        break

    # --- 6. Diplomacy -------------------------------------------------------
    for entry in state.get("diplomacy", []):
        relation = entry.get("relation", "unknown")
        if relation == "war":
            continue
        if relation in ("peace", "unknown"):
            recommendations.append(
                rec(
                    "Diplomacy",
                    "Medium",
                    f"Open border with {entry.get('nation')}",
                    f"Relation with {entry.get('nation')} is '{relation}'. No right of way or alliance is "
                    "visible.",
                    "Offer a non-aggression pact or right of way to secure that border, or keep a defensive "
                    "stack behind it.",
                    "One secure border frees troops for the main front.",
                    "Diplomacy can fail and reveal your intentions.",
                    "Low",
                    {"relation": relation},
                )
            )

    # --- 7. Old intelligence ------------------------------------------------
    stale = [a for a in enemy if _age_hours(a.get("observed_at", "")) > stale_after_hours]
    if stale:
        recommendations.append(
            rec(
                "Intelligence",
                "Medium",
                f"{len(stale)} enemy sighting(s) are older than {stale_after_hours:.0f} hours",
                "Old sightings: " + ", ".join(
                    f"{a.get('owner')} at {a.get('province') or 'unknown'} "
                    f"({_age_hours(a.get('observed_at', '')):.0f}h ago)" for a in stale[:4]
                ) + ". Positions are not assumed to still hold.",
                "Take a fresh screenshot of those areas before you plan around them.",
                "Prevents planning against empty provinces.",
                "A new screenshot costs one capture and one model call.",
                "High",
                {"stale_armies": len(stale)},
            )
        )

    if state.get("partial_region"):
        recommendations.append(
            rec(
                "Intelligence",
                "Low",
                "Only part of the screen was read",
                "The last capture was a crop of the changed area, so items outside it are old.",
                "Press Analyze (full screen) before you make a big decision.",
                "A full read removes doubt about what else moved.",
                "A full read takes longer than a crop.",
                "High",
                {},
            )
        )

    if state.get("unresolved_units"):
        recommendations.append(
            rec(
                "Intelligence",
                "Low",
                "Some unit names could not be matched",
                "Unmatched: " + ", ".join(sorted(set(state["unresolved_units"]))[:8]),
                "Correct these names in the manual correction panel so the calculator can use them.",
                "Correct names make the combat numbers reliable.",
                "None beyond a minute of typing.",
                "High",
                {"unresolved": state["unresolved_units"]},
            )
        )

    if campaign_id is not None:
        try:
            from . import command
            recommendations = command.apply_command_context(
                campaign_id, recommendations, state=state)
        except Exception:                 # noqa: BLE001 - context must not break analysis
            pass
    recommendations.sort(key=lambda r: _priority_rank(r["priority"]))
    return recommendations


def build_state(result: dict, intel: list[dict] | None = None,
                manual_notes: str = "") -> dict:
    """Combine a fresh vision result with remembered intelligence."""
    state = {
        "armies": [],
        "provinces": [],
        "diplomacy": list(result.get("diplomacy", [])),
        "resources": result.get("resources", {}),
        "day": result.get("day"),
        "notes": result.get("notes", ""),
        "manual_notes": manual_notes,
        "partial_region": bool(result.get("partial_region")),
        "unresolved_units": [],
    }
    for army in result.get("armies", []):
        state["armies"].append({**army, "observed_at": result.get("observed_at", "")})
    for province in result.get("provinces", []):
        state["provinces"].append(province)
    if intel:
        for item in intel:
            if item.get("kind") != "army" or item.get("stale"):
                continue
            if any(a.get("province") == item.get("province") for a in state["armies"]):
                continue
            state["armies"].append(
                {
                    "owner": item.get("owner") or "unknown",
                    "relation": item.get("relation") or "enemy",
                    "province": item.get("province"),
                    "units": item.get("units") or [],
                    "confidence": item.get("confidence", 0.3),
                    "evidence_class": "inferred",
                    "note": "remembered from an earlier observation",
                    "observed_at": item.get("observed_at", ""),
                }
            )
    return state


def summary_line(recommendations: list[dict]) -> str:
    if not recommendations:
        return "No urgent action from the current picture."
    top = recommendations[0]
    return f"{top['priority']}: {top['title']}"


def resolve_answer(question: str, state: dict, recommendations: list[dict]) -> str:
    """Deterministic answer used when the language model is unavailable."""
    q = question.lower()
    if "weakest" in q and "border" in q:
        own = [p for p in state.get("provinces", []) if p.get("relation") == "self"]
        if own:
            return "Weakest listed province: " + min(own, key=lambda p: p.get("morale") or 0).get("name", "?")
        return "No own provinces are visible in the last capture."
    if "produce" in q:
        for recommendation in recommendations:
            if "counter" in recommendation["title"].lower():
                return recommendation["action"]
        return "The last capture does not show enough enemy composition to choose production."
    if "win" in q or "army" in q:
        for recommendation in recommendations:
            if "win chance" in recommendation.get("evidence", "").lower() or "simulated win" in recommendation.get("evidence", "").lower():
                return recommendation["evidence"]
        return "No duel could be simulated from the last capture."
    if recommendations:
        top = recommendations[0]
        return f"{top['title']}. {top['action']} ({top['evidence']})"
    return "Analyse a screenshot first. There is no grounded picture to answer from."
