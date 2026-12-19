"""Offline strategic practice simulator for the Training Academy.

CPU-first, deterministic, turn-based sandbox. It reuses the versioned Call of
War ruleset id and known mechanics, but it is explicitly a reduced simulation:
missing mechanics are listed per scenario and never presented as the real game
engine. It never reads or controls the game.
"""
from __future__ import annotations

import copy
import random

SIM_VERSION = "academy-sim-1.0"
RULESET_ID = "cow-2.0-2026.12"
DIFFICULTIES = ("easy", "normal", "hard")
SPEEDS = ("normal", "accelerated")
DEFAULT_TURNS = 12

# Exactly the thirteen requested practice areas.
SCENARIO_CATEGORIES = (
    ("economic_development", "Economic development"),
    ("resource_management", "Resource management"),
    ("research_priorities", "Research priorities"),
    ("military_production", "Military production"),
    ("defensive_planning", "Defensive planning"),
    ("offensive_planning", "Offensive planning"),
    ("army_composition", "Army composition"),
    ("combat_simulation", "Combat simulation"),
    ("territorial_expansion", "Territorial expansion"),
    ("diplomacy", "Diplomacy"),
    ("coalition_strategy", "Coalition strategy"),
    ("victory_point_management", "Victory-point management"),
    ("long_term_strategic_planning", "Long-term strategic planning"),
)

COMMON_INCOMPLETE = (
    "Hidden enemy units, fog of war and player skill are represented by simple defence numbers.",
    "Combat uses one deterministic strength comparison with a small seeded roll, not the full unit-by-unit battle engine.",
    "Numeric building and research costs/times are not published on the official wiki; this sandbox uses labelled practice values only.",
    "Stock Market depth, morale influences, weather, terrain details and supply lines are simplified.",
    "Diplomacy and coalition behaviour is rule-based, not other human players.",
)

SCENARIOS: dict[str, dict] = {
    "economic_development": {
        "title": "Build the home industry",
        "objective": "Reach a stable economy with strong infrastructure in owned provinces.",
        "focus_actions": ("develop_economy", "manage_resources"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Province building slots and construction queue timing are simplified.",),
        "override": {"max_turns": 12, "resources": {"food": 2600, "goods": 1800, "metal": 1400,
                                                      "oil": 500, "rare": 700, "manpower": 1800,
                                                      "money": 2600, "war_bonds": 300},
                     "provinces": [("Holton", True, 2, 2, 65, 0),
                                   ("Topeka", True, 3, 1, 72, 0),
                                   ("Fairview", False, 1, 1, 55, 0),
                                   ("Redland", False, 1, 2, 48, 0)]},
    },
    "resource_management": {
        "title": "Keep the stockpiles alive",
        "objective": "Avoid resource shortages and finish with positive food and metal flow.",
        "focus_actions": ("manage_resources", "develop_economy"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Resource production formulas are practice approximations.",),
        "override": {"max_turns": 10, "resources": {"food": 900, "goods": 700, "metal": 650,
                                                      "oil": 220, "rare": 400, "manpower": 800,
                                                      "money": 600, "war_bonds": 50},
                     "rates": {"food": (110, 120), "metal": (70, 60)},
                     "military": {"infantry": 10, "tanks": 2, "artillery": 1, "air": 0, "navy": 0}},
    },
    "research_priorities": {
        "title": "Choose research that pays",
        "objective": "Advance useful research levels without wasting resources.",
        "focus_actions": ("research", "develop_economy"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Research costs, durations and blueprint persistence are not simulated in full.",),
        "override": {"resources": {"food": 2400, "goods": 1600, "metal": 1400, "oil": 500,
                                   "rare": 800, "manpower": 1000, "money": 2200, "war_bonds": 200},
                     "research": {"infantry": 0, "industry": 0, "doctrine": 0}},
    },
    "military_production": {
        "title": "Turn industry into an army",
        "objective": "Produce a capable force while keeping resource flow positive.",
        "focus_actions": ("produce_unit", "manage_resources"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Unit production queues and build-queue purchases are not simulated.",),
        "override": {"resources": {"food": 3200, "goods": 2400, "metal": 2200, "oil": 700,
                                   "rare": 700, "manpower": 2600, "money": 2000, "war_bonds": 200},
                     "military": {"infantry": 6, "tanks": 0, "artillery": 0, "air": 0, "navy": 0}},
    },
    "defensive_planning": {
        "title": "Hold the border",
        "objective": "Fortify key provinces and keep the home territory secure.",
        "focus_actions": ("fortify", "train_readiness"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Bunker level-3 hiding and scouting rules are simplified.",),
        "override": {"provinces": [("Holton", True, 3, 1, 68, 0),
                                   ("Topeka", True, 3, 1, 75, 0),
                                   ("Riverton", True, 2, 0, 60, 0),
                                   ("Redland", False, 1, 3, 50, 0),
                                   ("Ashford", False, 1, 2, 52, 0)],
                     "diplomacy": {"relations": {"Redland": "war", "Ashford": "neutral"},
                                   "coalition": []}},
    },
    "offensive_planning": {
        "title": "Take the contested province",
        "objective": "Prepare and win a limited offensive without breaking agreements.",
        "focus_actions": ("train_readiness", "attack"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Combat rounds, armour classes and random rolls are simplified.",),
        "override": {"provinces": [("Holton", True, 3, 2, 72, 0),
                                   ("Topeka", True, 2, 1, 65, 0),
                                   ("Redland", False, 3, 2, 55, 0),
                                   ("Ashford", False, 1, 1, 50, 0)],
                     "military": {"infantry": 14, "tanks": 4, "artillery": 3, "air": 1, "navy": 0},
                     "diplomacy": {"relations": {"Redland": "war", "Ashford": "peace"},
                                   "coalition": []}},
    },
    "army_composition": {
        "title": "Balance the stack",
        "objective": "Build a combined-arms force instead of one unit type.",
        "focus_actions": ("rebalance_army", "produce_unit"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Exact unit stats from the ruleset shape practice costs only.",),
        "override": {"military": {"infantry": 22, "tanks": 0, "artillery": 0, "air": 0, "navy": 0},
                     "resources": {"food": 3000, "goods": 2200, "metal": 2600, "oil": 700,
                                   "rare": 800, "manpower": 2200, "money": 2400, "war_bonds": 100}},
    },
    "combat_simulation": {
        "title": "Practice limited battles",
        "objective": "Win favourable engagements and avoid avoidable losses.",
        "focus_actions": ("train_readiness", "attack"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Only aggregate strength is compared, not each unit type and armour class.",),
        "override": {"provinces": [("Holton", True, 2, 2, 70, 0),
                                   ("Topeka", True, 2, 1, 68, 0),
                                   ("Redland", False, 2, 3, 52, 0),
                                   ("Ashford", False, 2, 2, 50, 0)],
                     "military": {"infantry": 12, "tanks": 5, "artillery": 3, "air": 0, "navy": 0},
                     "diplomacy": {"relations": {"Redland": "war", "Ashford": "war"},
                                   "coalition": []}},
    },
    "territorial_expansion": {
        "title": "Expand into neutral land",
        "objective": "Grow territory carefully while keeping enough defence at home.",
        "focus_actions": ("expand", "fortify"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Movement times and province adjacency are simplified.",),
        "override": {"provinces": [("Holton", True, 2, 2, 72, 0),
                                   ("Topeka", True, 1, 1, 65, 0),
                                   ("Fairview", None, 1, 1, 50, 0),
                                   ("Ashford", None, 2, 1, 48, 0),
                                   ("Riverton", False, 2, 2, 55, 0)],
                     "diplomacy": {"relations": {"Redland": "peace", "Ashford": "neutral"},
                                   "coalition": []}},
    },
    "diplomacy": {
        "title": "Keep one border quiet",
        "objective": "Secure a non-aggression agreement and avoid unnecessary war.",
        "focus_actions": ("diplomacy", "develop_economy"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Other nations react by simple relationship thresholds, not real negotiation.",),
        "override": {"diplomacy": {"relations": {"West Texas": "peace", "Redland": "war", "Ashford": "neutral"},
                                   "neighbors": ["West Texas", "Redland", "Ashford"],
                                   "coalition": []},
                     "resources": {"food": 2200, "goods": 1600, "metal": 1400, "oil": 500,
                                   "rare": 700, "manpower": 1500, "money": 2000, "war_bonds": 200}},
    },
    "coalition_strategy": {
        "title": "Make the coalition work",
        "objective": "Coordinate with an ally and share the defensive burden.",
        "focus_actions": ("coordinate_coalition", "diplomacy"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Allies are scripted; shared victory and coalition chat are simplified.",),
        "override": {"diplomacy": {"relations": {"West Texas": "ally", "Redland": "war", "Ashford": "neutral"},
                                   "neighbors": ["West Texas", "Redland", "Ashford"],
                                   "coalition": ["West Texas"]},
                     "provinces": [("Holton", True, 2, 2, 70, 0),
                                   ("Topeka", True, 2, 1, 68, 0),
                                   ("Redland", False, 2, 3, 52, 0)]},
    },
    "victory_point_management": {
        "title": "Control the victory points",
        "objective": "Hold and secure the provinces that matter for victory.",
        "focus_actions": ("secure_victory_points", "fortify"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Victory threshold and hidden points are not known; practice uses recorded VP only.",),
        "override": {"provinces": [("Holton", True, 5, 2, 72, 0),
                                   ("Topeka", True, 4, 2, 68, 0),
                                   ("Redland", False, 5, 2, 55, 0),
                                   ("Ashford", False, 3, 1, 50, 0)],
                     "diplomacy": {"relations": {"Redland": "war", "Ashford": "neutral"},
                                   "coalition": []}},
    },
    "long_term_strategic_planning": {
        "title": "Plan past the next battle",
        "objective": "Balance economy, research, defence and expansion over many turns.",
        "focus_actions": ("plan", "develop_economy", "research", "diplomacy", "fortify"),
        "incomplete_mechanics": COMMON_INCOMPLETE + ("Scenario runs 16 turns; real campaign events are not simulated.",),
        "override": {"max_turns": 16,
                     "provinces": [("Holton", True, 3, 2, 70, 0),
                                   ("Topeka", True, 2, 1, 68, 0),
                                   ("Riverton", True, 1, 1, 62, 0),
                                   ("Redland", False, 3, 2, 52, 0),
                                   ("Fairview", None, 1, 1, 50, 0)],
                     "diplomacy": {"relations": {"Redland": "war", "West Texas": "peace", "Ashford": "neutral"},
                                   "neighbors": ["Redland", "West Texas", "Ashford"],
                                   "coalition": []}},
    },
}

for _key, _category in SCENARIO_CATEGORIES:
    SCENARIOS[_key]["key"] = _key
    SCENARIOS[_key]["category"] = _category
    SCENARIOS[_key]["version"] = SIM_VERSION
    SCENARIOS[_key]["ruleset_id"] = RULESET_ID


def _base_provinces() -> list[dict]:
    return [
        {"name": "Holton", "owner": "player", "victory_points": 3, "resource": "food",
         "infra": 1, "forts": 0, "morale": 70, "defense": 6, "protected": False},
        {"name": "Topeka", "owner": "player", "victory_points": 2, "resource": "metal",
         "infra": 1, "forts": 0, "morale": 68, "defense": 5, "protected": False},
        {"name": "Fairview", "owner": "neutral", "victory_points": 1, "resource": "goods",
         "infra": 1, "forts": 0, "morale": 55, "defense": 4, "protected": False},
        {"name": "Redland", "owner": "Redland", "victory_points": 3, "resource": "oil",
         "infra": 1, "forts": 1, "morale": 55, "defense": 8, "protected": False},
    ]


def scenario_list() -> list[dict]:
    return [dict(SCENARIOS[key]) for key, _label in SCENARIO_CATEGORIES]


def scenario_info(key: str) -> dict:
    return copy.deepcopy(SCENARIOS.get(key) or SCENARIOS["economic_development"])


def new_state(scenario_key: str = "economic_development", difficulty: str = "normal",
              seed: int | None = None) -> dict:
    """Create a fresh practice state for one training campaign."""
    scenario = scenario_info(scenario_key)
    if difficulty not in DIFFICULTIES:
        difficulty = "normal"
    seed_value = int(seed if seed is not None else 20261217)
    override = scenario.get("override") or {}
    provinces = _base_provinces()
    if override.get("provinces"):
        provinces = []
        for name, owned, vp, _dummy, morale, forts in override["provinces"]:
            if owned is True:
                owner = "player"
            elif owned is None:
                owner = "neutral"
            else:
                owner = name if name in ("Redland", "Ashford", "Riverton") else "Redland"
            provinces.append({
                "name": name, "owner": owner, "victory_points": int(vp),
                "resource": "food" if name == "Holton" else "metal" if name == "Topeka" else "goods",
                "infra": 1, "forts": int(forts), "morale": int(morale),
                "defense": 4 + int(vp) + (2 if owner != "player" and owner != "neutral" else 0),
                "protected": False,
            })
    relations = {"Redland": "war", "West Texas": "peace", "Ashford": "neutral"}
    relations.update((override.get("diplomacy") or {}).get("relations") or {})
    neighbors = (override.get("diplomacy") or {}).get("neighbors") or list(relations)
    coalition = list((override.get("diplomacy") or {}).get("coalition") or [])
    resources = {"food": 2200, "goods": 1800, "metal": 1500, "oil": 500, "rare": 700,
                 "manpower": 1600, "money": 1800, "war_bonds": 200}
    resources.update(override.get("resources") or {})
    rates = {"food": (110, 60), "metal": (70, 40), "goods": (55, 25), "oil": (25, 15),
             "rare": (20, 10), "manpower": (25, 8)}
    rates.update(override.get("rates") or {})
    military = {"infantry": 8, "tanks": 1, "artillery": 1, "air": 0, "navy": 0}
    military.update(override.get("military") or {})
    research = {"infantry": 0, "industry": 0, "doctrine": 0}
    research.update(override.get("research") or {})
    scenario_incomplete = list(scenario.get("incomplete_mechanics") or COMMON_INCOMPLETE)
    state = {
        "sim_version": SIM_VERSION,
        "ruleset_id": RULESET_ID,
        "scenario": scenario["key"],
        "category": scenario["category"],
        "title": scenario["title"],
        "objective": scenario["objective"],
        "scenario_version": scenario.get("version", SIM_VERSION),
        "difficulty": difficulty,
        "seed": seed_value,
        "turn": 0,
        "max_turns": int(override.get("max_turns", DEFAULT_TURNS)),
        "nation": "Rust Belt",
        "provinces": provinces,
        "resources": resources,
        "base_production": rates,
        "research": research,
        "research_progress": {"infantry": 0, "industry": 0, "doctrine": 0},
        "military": military,
        "readiness": 70,
        "supply": 80,
        "economy_score": 0,
        "battle_wins": 0,
        "battle_losses": 0,
        "diplomacy": {"relations": relations, "neighbors": neighbors, "coalition": coalition,
                      "agreements": []},
        "visibility": {"army_observed": False, "diplomacy_observed": True,
                       "market_observed": False, "province_observed": True},
        "flags": {"rationing": 0, "plan_bonus": 0, "plan": ""},
        "score": 0,
        "score_history": [],
        "action_history": [],
        "mechanics": {
            "ruleset_id": RULESET_ID,
            "available": [
                "Turn-based resource production and consumption",
                "Province infrastructure and fortification levels",
                "Research progress and unit production costs (labelled practice values)",
                "Aggregate strength combat with seeded random roll",
                "Agreement guard and simple diplomacy thresholds",
                "Victory-point control and long-term planning score",
            ],
            "incomplete": scenario_incomplete,
        },
        "objective_progress": 0.0,
    }
    state["score"] = score_state(state)
    return state


def difficulty_modifiers(difficulty: str) -> dict:
    if difficulty == "easy":
        return {"production": 1.12, "enemy_defense": 0.85, "enemy_pressure": 0.5, "label": "easy"}
    if difficulty == "hard":
        return {"production": 0.92, "enemy_defense": 1.18, "enemy_pressure": 1.4, "label": "hard"}
    return {"production": 1.0, "enemy_defense": 1.0, "enemy_pressure": 1.0, "label": "normal"}


def _owned(state) -> list[dict]:
    return [province for province in state["provinces"] if province["owner"] == "player"]


def military_strength(state) -> float:
    army = state["military"]
    research = state.get("research") or {}
    base = (army.get("infantry", 0) * 3 + army.get("tanks", 0) * 9
            + army.get("artillery", 0) * 5 + army.get("air", 0) * 10
            + army.get("navy", 0) * 8)
    multiplier = 1.0 + 0.10 * research.get("infantry", 0) + 0.05 * research.get("doctrine", 0)
    return round(base * multiplier * (0.7 + 0.3 * state.get("readiness", 70) / 100.0), 1)


def economy_strength(state) -> float:
    owned = _owned(state)
    infra = sum(province["infra"] for province in owned)
    military = state["military"]
    upkeep = (military.get("infantry", 0) * 2 + military.get("tanks", 0) * 5
              + military.get("artillery", 0) * 3 + military.get("air", 0) * 5)
    stock = sum(max(0, state["resources"].get(key, 0)) for key in
                ("food", "goods", "metal", "oil", "rare")) / 300.0
    return round(infra * 4 + stock + state.get("economy_score", 0) - upkeep * 0.25, 1)


def victory_points(state) -> int:
    return sum(province.get("victory_points", 0) for province in _owned(state))


def objective_progress(state) -> float:
    scenario = state.get("scenario")
    owned = _owned(state)
    resources = state["resources"]
    mil = state["military"]
    target = 75.0
    if scenario == "economic_development":
        value = sum(p["infra"] for p in owned) * 5 + economy_strength(state)
    elif scenario == "resource_management":
        food = max(0, resources.get("food", 0))
        metal = max(0, resources.get("metal", 0))
        value = (min(food, 2500) + min(metal, 2000)) / 60.0
    elif scenario == "research_priorities":
        value = sum(state["research"].values()) * 12 + sum(state["research_progress"].values()) * 0.15
    elif scenario == "military_production":
        value = sum(mil.values()) * 2.2 + military_strength(state) * 0.4
    elif scenario == "defensive_planning":
        value = sum(p["forts"] for p in owned) * 8 + len(owned) * 7 + state.get("readiness", 0) * 0.25
    elif scenario == "offensive_planning":
        captured = sum(1 for p in owned if p["name"] in ("Redland", "Ashford"))
        value = captured * 22 + state.get("battle_wins", 0) * 10
    elif scenario == "army_composition":
        total = max(1, sum(mil.values()))
        balance = 1.0 - min(1.0, abs(mil.get("infantry", 0) / total - 0.55) * 2
                            + abs(mil.get("tanks", 0) / total - 0.22) * 2
                            + abs(mil.get("artillery", 0) / total - 0.20) * 2)
        value = balance * 65 + total * 1.0
    elif scenario == "combat_simulation":
        value = state.get("battle_wins", 0) * 20 - state.get("battle_losses", 0) * 6 + state.get("readiness", 0) * 0.3
    elif scenario == "territorial_expansion":
        value = len(owned) * 16 + victory_points(state) * 3
    elif scenario == "diplomacy":
        agreements = len(state["diplomacy"].get("agreements") or [])
        peace = sum(1 for value in state["diplomacy"]["relations"].values() if value in ("peace", "ally"))
        value = agreements * 20 + peace * 10 - (8 if state["diplomacy"]["relations"].get("Redland") == "peace" else 0)
    elif scenario == "coalition_strategy":
        coalition = len(state["diplomacy"].get("coalition") or [])
        coord = state["flags"].get("coalition_coordination", 0)
        allies = sum(1 for relation in state["diplomacy"]["relations"].values()
                     if relation == "ally")
        value = coalition * 18 + coord * 12 + allies * 5
    elif scenario == "victory_point_management":
        value = victory_points(state) * 9 + sum(p["forts"] for p in owned
                                                if p["victory_points"] >= 4) * 6
    elif scenario == "long_term_strategic_planning":
        value = state["score"] * 0.35 + len(owned) * 6 + sum(state["research"].values()) * 5
    else:
        value = state["score"]
    state["objective_progress"] = round(max(0.0, min(100.0, value / target * 100.0)), 1)
    return state["objective_progress"]


def score_state(state) -> float:
    resources = state["resources"]
    owned = _owned(state)
    research = sum(state.get("research", {}).values())
    stock = sum(max(0, resources.get(key, 0)) for key in
                ("food", "goods", "metal", "oil", "rare")) / 400.0
    ally_bonus = 3.0 if state["diplomacy"].get("relations", {}).get("West Texas") == "ally" else 0.0
    return round(len(owned) * 5 + sum(p["infra"] for p in owned) * 1.5
                 + sum(p["forts"] for p in owned) * 1.5 + victory_points(state) * 1.5
                 + economy_strength(state) * 0.15 + military_strength(state) * 0.20
                 + research * 2.0 + stock + ally_bonus
                 + state.get("battle_wins", 0) * 2.0
                 - state.get("battle_losses", 0) * 1.0, 2)


def allowed_actions() -> list[str]:
    return ["develop_economy", "manage_resources", "research", "produce_unit", "fortify",
            "attack", "rebalance_army", "train_readiness", "expand", "diplomacy",
            "coordinate_coalition", "secure_victory_points", "plan"]


ACTION_LABELS = {
    "develop_economy": "Develop province economy",
    "manage_resources": "Manage resources and reserves",
    "research": "Advance research",
    "produce_unit": "Produce military units",
    "fortify": "Fortify a province",
    "attack": "Attack a province",
    "rebalance_army": "Balance army composition",
    "train_readiness": "Train readiness and supply",
    "expand": "Expand into neutral land",
    "diplomacy": "Diplomacy action",
    "coordinate_coalition": "Coordinate coalition",
    "secure_victory_points": "Secure victory points",
    "plan": "Set long-term plan",
}


def _spend(state, costs: dict) -> tuple[bool, list[str]]:
    missing = []
    for key, amount in costs.items():
        if amount > 0 and state["resources"].get(key, 0) < amount:
            missing.append(key)
    if missing:
        return False, missing
    for key, amount in costs.items():
        state["resources"][key] = state["resources"].get(key, 0) - amount
    return True, []


def _change_relation(state, name: str, value: str) -> None:
    state["diplomacy"]["relations"][name] = value


def step(state: dict, action: dict | None, difficulty: str | None = None) -> dict:
    """Apply one practice action and return the new state plus measured outcome."""
    previous = copy.deepcopy(state)
    new_state_value = copy.deepcopy(state)
    action = dict(action or {})
    kind = action.get("kind") or "plan"
    target = action.get("target")
    difficulty_key = difficulty or new_state_value.get("difficulty", "normal")
    mods = difficulty_modifiers(difficulty_key)
    new_state_value["difficulty"] = difficulty_key
    new_state_value["turn"] = int(new_state_value.get("turn", 0)) + 1
    mistakes: list[str] = []
    notes: list[str] = []
    rng = random.Random(f"{new_state_value.get('seed')}:{new_state_value['turn']}:{kind}")

    # Production and consumption for this turn.
    rates = new_state_value.get("base_production") or {}
    ration = 0.85 if new_state_value["flags"].get("rationing", 0) > 0 else 1.0
    if new_state_value["flags"].get("rationing", 0) > 0:
        new_state_value["flags"]["rationing"] -= 1
    owned = _owned(new_state_value)
    infra_total = sum(province["infra"] for province in owned)
    for resource, pair in rates.items():
        production, consumption = pair
        if resource in ("food", "metal", "goods"):
            production = production * (1.0 + 0.10 * new_state_value["research"].get("industry", 0))
            production = production * (1.0 + 0.04 * infra_total)
        production *= mods["production"]
        consumption *= ration + 0.015 * sum(new_state_value["military"].values())
        new_state_value["resources"][resource] = round(
            new_state_value["resources"].get(resource, 0) + production - consumption, 1)
        if new_state_value["resources"][resource] < 0:
            mistakes.append(f"resource_shortage:{resource}")

    # Per-action effects.
    if kind == "develop_economy":
        province = next((p for p in owned if not target or p["name"] == target), owned[0] if owned else None)
        if province and province["infra"] < 5:
            ok, missing = _spend(new_state_value, {"money": 120, "goods": 80, "metal": 60})
            if ok:
                province["infra"] += 1
                new_state_value["economy_score"] = new_state_value.get("economy_score", 0) + 2
                notes.append(f"{province['name']} infrastructure raised to {province['infra']}.")
            else:
                mistakes.append("insufficient_resources:" + ",".join(missing))
        else:
            mistakes.append("no_valid_target")
    elif kind == "manage_resources":
        new_state_value["flags"]["rationing"] = 2
        for resource in ("food", "metal"):
            new_state_value["resources"][resource] = new_state_value["resources"].get(resource, 0) + 40
        notes.append("Rationing set for two turns; reserves protected.")
    elif kind == "research":
        field = target if target in new_state_value["research"] else "infantry"
        ok, missing = _spend(new_state_value, {"money": 150, "rare": 40})
        if ok:
            gain = 32 + rng.randint(0, 12)
            new_state_value["research_progress"][field] = new_state_value["research_progress"].get(field, 0) + gain
            if new_state_value["research_progress"][field] >= 100 and new_state_value["research"][field] < 3:
                new_state_value["research"][field] += 1
                new_state_value["research_progress"][field] = 0
                notes.append(f"Research {field} reached level {new_state_value['research'][field]}.")
            else:
                notes.append(f"Research {field} progress {new_state_value['research_progress'][field]}%.")
        else:
            mistakes.append("insufficient_resources:" + ",".join(missing))
    elif kind == "produce_unit":
        unit = target if target in new_state_value["military"] else "infantry"
        cost = ("food", "goods", "metal", "manpower", "money")
        unit_cost = {"infantry": {"food": 80, "goods": 40, "metal": 30, "manpower": 70, "money": 30},
                     "tanks": {"goods": 90, "metal": 120, "oil": 30, "manpower": 60, "money": 80},
                     "artillery": {"goods": 70, "metal": 100, "oil": 20, "manpower": 50, "money": 60},
                     "air": {"goods": 80, "metal": 90, "oil": 40, "manpower": 40, "money": 100},
                     "navy": {"goods": 100, "metal": 120, "oil": 40, "manpower": 60, "money": 110}}[unit]
        ok, missing = _spend(new_state_value, unit_cost)
        if ok:
            count = max(1, int(round(mods["production"])))
            new_state_value["military"][unit] = new_state_value["military"].get(unit, 0) + count
            notes.append(f"{count} {unit} added to the army.")
        else:
            mistakes.append("insufficient_resources:" + ",".join(missing))
    elif kind == "fortify":
        province = next((p for p in owned if not target or p["name"] == target), owned[0] if owned else None)
        if province and province["forts"] < 3:
            ok, missing = _spend(new_state_value, {"metal": 80, "goods": 50})
            if ok:
                province["forts"] += 1
                notes.append(f"{province['name']} fortification level {province['forts']}.")
            else:
                mistakes.append("insufficient_resources:" + ",".join(missing))
        else:
            mistakes.append("no_valid_target")
    elif kind == "attack":
        province = next((p for p in new_state_value["provinces"]
                         if p["owner"] not in ("player", "neutral") and (not target or p["name"] == target)),
                        None)
        relation = new_state_value["diplomacy"]["relations"].get(province["owner"]) if province else None
        if province is None:
            mistakes.append("no_valid_target")
        elif province.get("protected") or relation in ("peace", "ally", "non_aggression"):
            mistakes.append(f"agreement_violation:{province['owner']}")
            notes.append("Attack refused because the agreement guard protects this side.")
        else:
            strength = military_strength(new_state_value)
            defence = (province["defense"] + province["forts"] * 4) * mods["enemy_defense"]
            if strength >= defence * (0.85 + rng.random() * 0.3):
                province["owner"] = "player"
                province["morale"] = max(35, province["morale"] - 10)
                new_state_value["battle_wins"] += 1
                new_state_value["readiness"] = max(30, new_state_value["readiness"] - 8)
                notes.append(f"{province['name']} captured.")
            else:
                new_state_value["battle_losses"] += 1
                new_state_value["readiness"] = max(20, new_state_value["readiness"] - 15)
                new_state_value["military"]["infantry"] = max(
                    0, new_state_value["military"].get("infantry", 0) - 2)
                mistakes.append("battle_loss:" + province["name"])
                notes.append(f"Attack on {province['name']} failed.")
    elif kind == "rebalance_army":
        ok, missing = _spend(new_state_value, {"money": 100, "goods": 60})
        if ok:
            mil = new_state_value["military"]
            total = sum(mil.values())
            if total:
                want_inf = max(1, round(total * 0.55))
                want_tank = max(1, round(total * 0.25)) if total >= 4 else mil.get("tanks", 0)
                want_art = max(1, round(total * 0.20)) if total >= 4 else mil.get("artillery", 0)
                mil["tanks"] = max(mil.get("tanks", 0), want_tank)
                mil["artillery"] = max(mil.get("artillery", 0), want_art)
                mil["infantry"] = max(1, want_inf)
                notes.append("Army composition rebalanced toward combined arms.")
            else:
                mistakes.append("no_valid_target")
        else:
            mistakes.append("insufficient_resources:" + ",".join(missing))
    elif kind == "train_readiness":
        ok, missing = _spend(new_state_value, {"food": 60, "money": 50})
        if ok:
            new_state_value["readiness"] = min(100, new_state_value["readiness"] + 12)
            new_state_value["supply"] = min(100, new_state_value["supply"] + 10)
            new_state_value["visibility"]["army_observed"] = True
            notes.append("Readiness and supply improved.")
        else:
            mistakes.append("insufficient_resources:" + ",".join(missing))
    elif kind == "expand":
        province = next((p for p in new_state_value["provinces"]
                         if p["owner"] == "neutral" and (not target or p["name"] == target)), None)
        if province is None:
            mistakes.append("no_valid_target")
        else:
            ok, missing = _spend(new_state_value, {"food": 80, "manpower": 60, "money": 60})
            if not ok:
                mistakes.append("insufficient_resources:" + ",".join(missing))
            else:
                strength = military_strength(new_state_value) * 0.65
                defence = province["defense"] * mods["enemy_defense"]
                if strength >= defence * (0.8 + rng.random() * 0.3):
                    province["owner"] = "player"
                    province["morale"] = 55
                    notes.append(f"{province['name']} settled and added to the nation.")
                else:
                    mistakes.append("expansion_failed:" + province["name"])
                    notes.append(f"Expansion into {province['name']} failed.")
    elif kind == "diplomacy":
        neighbor = target if target in new_state_value["diplomacy"]["relations"] else "West Texas"
        if new_state_value["diplomacy"]["relations"].get(neighbor) not in ("peace", "ally"):
            ok, missing = _spend(new_state_value, {"money": 70})
            if not ok:
                mistakes.append("insufficient_resources:" + ",".join(missing))
            elif new_state_value["diplomacy"]["relations"].get(neighbor) == "war":
                _change_relation(new_state_value, neighbor, "peace")
                notes.append(f"Ceasefire agreed with {neighbor}.")
            elif rng.random() < 0.75 + (0.1 if new_state_value["difficulty"] == "easy" else -0.1 if new_state_value["difficulty"] == "hard" else 0):
                _change_relation(new_state_value, neighbor, "peace")
                if neighbor not in new_state_value["diplomacy"]["agreements"]:
                    new_state_value["diplomacy"]["agreements"].append(neighbor)
                notes.append(f"Non-aggression agreement recorded with {neighbor}.")
            else:
                mistakes.append(f"diplomacy_rejected:{neighbor}")
                notes.append(f"{neighbor} rejected the proposal.")
        else:
            for province in new_state_value["provinces"]:
                if province["owner"] == neighbor and neighbor in new_state_value["diplomacy"]["agreements"]:
                    province["protected"] = True
            notes.append(f"Relations with {neighbor} remain peaceful and protected.")
    elif kind == "coordinate_coalition":
        coalition = new_state_value["diplomacy"].get("coalition") or []
        neighbor = target if target in coalition else (coalition[0] if coalition else "West Texas")
        if neighbor not in coalition:
            if new_state_value["diplomacy"]["relations"].get(neighbor) == "ally":
                coalition.append(neighbor)
            else:
                mistakes.append(f"not_an_ally:{neighbor}")
        if coalition:
            new_state_value["flags"]["coalition_coordination"] = min(
                5, new_state_value.get("flags", {}).get("coalition_coordination", 0) + 1)
            new_state_value["readiness"] = min(100, new_state_value["readiness"] + 4)
            notes.append(f"Coalition coordination with {neighbor} improved.")
    elif kind == "secure_victory_points":
        province = next((p for p in owned if p["victory_points"] >= 3
                         and (not target or p["name"] == target)), owned[0] if owned else None)
        if province:
            ok, missing = _spend(new_state_value, {"money": 90, "manpower": 40})
            if ok:
                province["forts"] = min(3, province["forts"] + (0 if province["name"] == "Holton" and province["forts"] >= 3 else 1))
                province["morale"] = min(95, province["morale"] + 4)
                new_state_value["flags"]["vp_focus"] = province["name"]
                notes.append(f"Victory-point province {province['name']} secured.")
            else:
                mistakes.append("insufficient_resources:" + ",".join(missing))
        else:
            mistakes.append("no_valid_target")
    elif kind == "plan":
        plan_name = target or "balanced_growth"
        new_state_value["flags"]["plan"] = plan_name
        new_state_value["flags"]["plan_bonus"] = 3
        new_state_value["economy_score"] = new_state_value.get("economy_score", 0) + 1
        notes.append(f"Long-term plan '{plan_name}' set for three turns.")
    else:
        mistakes.append(f"unknown_action:{kind}")

    if new_state_value["flags"].get("plan_bonus", 0) > 0:
        new_state_value["flags"]["plan_bonus"] -= 1
        new_state_value["resources"]["money"] = new_state_value["resources"].get("money", 0) + 10

    # Enemy pressure: hard difficulty can reduce readiness, but never invents hidden facts.
    if mods["enemy_pressure"] > 1.0 and kind != "fortify" and rng.random() < 0.15:
        new_state_value["readiness"] = max(20, new_state_value["readiness"] - 4)
        notes.append("Enemy pressure reduced readiness slightly.")
    for province in new_state_value["provinces"]:
        if province["owner"] == "player":
            province["morale"] = max(20, min(95, province["morale"] + (1 if province["morale"] < 70 else -1)))

    new_state_value["action_history"].append(kind)
    new_state_value["score"] = score_state(new_state_value)
    progress = objective_progress(new_state_value)
    actual = {
        "score": new_state_value["score"],
        "score_delta": round(new_state_value["score"] - previous["score"], 2),
        "objective_progress": progress,
        "objective_delta": round(progress - objective_progress(previous), 1),
        "turn": new_state_value["turn"],
        "resources": dict(new_state_value["resources"]),
        "military_strength": military_strength(new_state_value),
        "victory_points": victory_points(new_state_value),
        "owned_provinces": len(_owned(new_state_value)),
        "mistakes": mistakes,
        "notes": notes,
        "events": [],
        "difficulty": difficulty_key,
        "simulation_version": SIM_VERSION,
    }
    new_state_value["score_history"].append({"turn": new_state_value["turn"],
                                             "score": new_state_value["score"],
                                             "objective_progress": progress})
    return {"state": new_state_value, "actual": actual, "mistakes": mistakes,
            "notes": notes, "event": "; ".join(notes) or "Turn processed."}


def expected_for(action: dict | None) -> dict:
    """Simple expected outcome used for decision records (not a promise)."""
    action = action or {}
    kind = action.get("kind") or "plan"
    table = {
        "develop_economy": {"score_delta": 1.5, "objective_delta": 3.0},
        "manage_resources": {"score_delta": 1.0, "objective_delta": 2.0},
        "research": {"score_delta": 0.8, "objective_delta": 4.0},
        "produce_unit": {"score_delta": 1.2, "objective_delta": 3.0},
        "fortify": {"score_delta": 1.0, "objective_delta": 3.0},
        "attack": {"score_delta": 2.5, "objective_delta": 6.0},
        "rebalance_army": {"score_delta": 1.0, "objective_delta": 3.0},
        "train_readiness": {"score_delta": 0.7, "objective_delta": 2.0},
        "expand": {"score_delta": 2.0, "objective_delta": 5.0},
        "diplomacy": {"score_delta": 1.0, "objective_delta": 4.0},
        "coordinate_coalition": {"score_delta": 1.0, "objective_delta": 4.0},
        "secure_victory_points": {"score_delta": 1.5, "objective_delta": 4.0},
        "plan": {"score_delta": 0.8, "objective_delta": 2.0},
    }
    expected = dict(table.get(kind, {"score_delta": 0.5, "objective_delta": 1.0}))
    expected["action"] = kind
    expected["target"] = action.get("target")
    expected["basis"] = "simulator heuristic; not a real-game guarantee"
    return expected


def auto_action(state: dict) -> tuple[dict, str, list[str]]:
    """Choose one practice action using the scenario focus and visible state."""
    scenario = scenario_info(state.get("scenario", "economic_development"))
    focus = list(scenario.get("focus_actions") or ("develop_economy",))
    resources = state["resources"]
    action_kind = None
    target = None
    reasoning = "Use the scenario focus and visible practice state."

    if state.get("turn", 0) >= state.get("max_turns", DEFAULT_TURNS):
        return ({"kind": "plan", "target": "review"}, "Review the completed exercise.",
                ["develop_economy", "diplomacy"])

    attack_target = next((p for p in state["provinces"]
                          if p["owner"] not in ("player", "neutral")
                          and state["diplomacy"]["relations"].get(p["owner"]) == "war"),
                         None)
    if any(resources.get(key, 0) < 300 for key in ("food", "metal")):
        action_kind = "manage_resources"
        reasoning = "Food or metal is low; protect reserves before spending."
    elif state["military"].get("infantry", 0) + state["military"].get("tanks", 0) < 3 and "produce_unit" in allowed_actions():
        action_kind = "produce_unit"
        target = "infantry"
        reasoning = "The army is very small; build a basic force."
    else:
        for candidate in focus:
            if candidate == "attack":
                if (attack_target
                        and military_strength(state) >= attack_target["defense"] * 0.9):
                    action_kind = "attack"
                    target = attack_target["name"]
                    reasoning = f"Visible enemy defence at {target} is within our practice strength."
                    break
                # Not strong enough yet: keep looking for a preparation action.
                if attack_target:
                    action_kind = "produce_unit"
                    target = "infantry"
                    reasoning = (f"Visible defence at {attack_target['name']} is too strong; "
                                 "build strength before attacking.")
                    break
            if candidate == "expand":
                neutral = next((p for p in state["provinces"] if p["owner"] == "neutral"), None)
                if neutral:
                    action_kind = "expand"
                    target = neutral["name"]
                    reasoning = f"Neutral {target} is available for careful expansion."
                    break
            if candidate == "diplomacy":
                for name, relation in state["diplomacy"]["relations"].items():
                    if relation == "neutral":
                        action_kind = "diplomacy"
                        target = name
                        reasoning = f"Improve relations with neutral {name} to reduce threats."
                        break
                if action_kind == "diplomacy":
                    break
            if candidate == "coordinate_coalition":
                coalition = state["diplomacy"].get("coalition") or []
                if coalition:
                    action_kind = "coordinate_coalition"
                    target = coalition[0]
                    reasoning = f"Coordinate defence with coalition partner {coalition[0]}."
                    break
            if candidate == "plan":
                action_kind = "plan"
                target = "balanced_growth"
                reasoning = "Set a long-term balanced growth plan before spending."
                break
            if candidate == "secure_victory_points":
                vp = max(_owned(state), key=lambda p: p["victory_points"], default=None)
                if vp and any(p["forts"] < 3 for p in _owned(state)
                              if p["victory_points"] >= 3):
                    action_kind = "secure_victory_points"
                    target = vp["name"]
                    reasoning = f"Protect {vp['name']} because it carries victory points."
                    break
            if candidate in ("develop_economy", "fortify", "research", "rebalance_army",
                              "train_readiness", "manage_resources", "produce_unit"):
                if candidate == "develop_economy" and not any(p["infra"] < 5 for p in _owned(state)):
                    continue
                if candidate == "fortify" and not any(p["forts"] < 3 for p in _owned(state)):
                    continue
                if candidate == "train_readiness" and "attack" in focus and state.get("readiness", 70) >= 80:
                    continue
                if (candidate == "manage_resources" and "develop_economy" in focus
                        and resources.get("food", 0) > 600 and resources.get("metal", 0) > 600):
                    continue
                action_kind = candidate
                if candidate == "research":
                    target = ("industry" if state["research"].get("industry", 0)
                              <= state["research"].get("infantry", 0) else "infantry")
                elif candidate == "produce_unit":
                    target = "infantry" if state["military"].get("infantry", 0) < 10 else "artillery"
                elif candidate == "develop_economy":
                    options = [p for p in _owned(state) if p["infra"] < 5]
                    target = (max(options, key=lambda p: p["infra"])["name"]
                              if options else None)
                elif candidate == "fortify":
                    options = [p for p in _owned(state) if p["forts"] < 3]
                    target = (max(options, key=lambda p: p["victory_points"])["name"]
                              if options else None)
                reasoning = f"Follow scenario focus: {ACTION_LABELS.get(candidate, candidate)}."
                break
    if action_kind is None:
        if attack_target and "attack" in focus and state["military"].get("infantry", 0) < 4:
            action_kind = "produce_unit"
            target = "infantry"
            reasoning = "The attack needs more strength; produce infantry first."
        elif any(p["infra"] < 5 for p in _owned(state)) and (
                "attack" in focus or "develop_economy" in focus):
            action_kind = "develop_economy"
            options = [p for p in _owned(state) if p["infra"] < 5]
            target = max(options, key=lambda p: p["infra"])["name"] if options else None
            reasoning = "No attack target remains; improve the economy for later turns."
        elif "produce_unit" in focus or "attack" in focus:
            action_kind = "produce_unit"
            target = "infantry" if state["military"].get("infantry", 0) < 10 else "artillery"
            reasoning = "No attack target remains; build a reserve force and supply."
        else:
            action_kind = "train_readiness" if "train_readiness" in focus else "manage_resources"
            reasoning = "Fallback preparation action from the scenario focus."
    alternatives = [item for item in focus if item != action_kind][:3] or ["develop_economy", "fortify"]
    return {"kind": action_kind, "target": target}, reasoning, alternatives


def evaluate_exercise(state: dict) -> dict:
    progress = objective_progress(state)
    turns = state.get("turn", 0)
    max_turns = max(1, state.get("max_turns", DEFAULT_TURNS))
    completion = min(1.0, turns / max_turns)
    score = round(progress * 0.7 + state.get("score", 0) * 0.3, 1)
    if state.get("battle_losses", 0) >= 3:
        status = "needs_review"
    elif turns < max_turns:
        status = "in_progress"
    elif progress >= 65:
        status = "passed"
    elif progress >= 40:
        status = "partial"
    else:
        status = "failed"
    return {"scenario": state.get("scenario"), "category": state.get("category"),
            "turn": turns, "max_turns": max_turns, "completion": round(completion, 2),
            "objective_progress": progress, "score": score, "status": status,
            "mistakes": state.get("battle_losses", 0), "simulation_version": SIM_VERSION,
            "incomplete_mechanics": list((state.get("mechanics") or {}).get("incomplete") or [])}


# ------------------------------------------- strategy alternatives and long-term

STRATEGY_NAMES = ("balanced", "economy_first", "defense_first", "aggressive", "diplomatic")
LEARNED_STRATEGY = "learned"
STRATEGY_LABELS = {
    "balanced": "Balanced scenario policy",
    "economy_first": "Economy and research first",
    "defense_first": "Defence and readiness first",
    "aggressive": "Build force, then attack with visible strength",
    "diplomatic": "Diplomacy and coalition first",
    "learned": "Learned policy from training experience",
}

ACTION_COSTS = {
    "develop_economy": {"money": 120, "goods": 80, "metal": 60},
    "manage_resources": {},
    "research": {"money": 150, "rare": 40},
    "fortify": {"metal": 80, "goods": 50},
    "attack": {},
    "rebalance_army": {"money": 100, "goods": 60},
    "train_readiness": {"food": 60, "money": 50},
    "expand": {"food": 80, "manpower": 60, "money": 60},
    "diplomacy": {"money": 70},
    "coordinate_coalition": {},
    "secure_victory_points": {"money": 90, "manpower": 40},
    "plan": {},
}
UNIT_COSTS = {
    "infantry": {"food": 80, "goods": 40, "metal": 30, "manpower": 70, "money": 30},
    "tanks": {"goods": 90, "metal": 120, "oil": 30, "manpower": 60, "money": 80},
    "artillery": {"goods": 70, "metal": 100, "oil": 20, "manpower": 50, "money": 60},
    "air": {"goods": 80, "metal": 90, "oil": 40, "manpower": 40, "money": 100},
    "navy": {"goods": 100, "metal": 120, "oil": 40, "manpower": 60, "money": 110},
}


def _can_afford_action(state, kind: str, target: str | None) -> bool:
    if kind == "produce_unit":
        costs = UNIT_COSTS.get(target or "infantry", UNIT_COSTS["infantry"])
    else:
        costs = ACTION_COSTS.get(kind, {})
    resources = state.get("resources") or {}
    return all(float(resources.get(key, 0) or 0) >= float(amount)
               for key, amount in costs.items() if amount > 0)


def candidate_actions(state: dict) -> list[dict]:
    """Deterministic list of practice actions available in this state."""
    relations = (state.get("diplomacy") or {}).get("relations") or {}
    candidates: list[dict] = []
    seen: set[tuple] = set()

    def add(kind: str, target=None) -> None:
        key = (kind, target)
        if key not in seen:
            seen.add(key)
            candidates.append({"kind": kind, "target": target})

    infra_target = _infra_target(state)
    if infra_target:
        add("develop_economy", infra_target)
    add("manage_resources")
    research = state.get("research") or {}
    research_target = ("industry" if research.get("industry", 0) <= research.get("infantry", 0)
                       else "infantry")
    add("research", research_target)
    for unit in ("infantry", "artillery", "tanks"):
        add("produce_unit", unit)
    fort_target = _fort_target(state)
    if fort_target:
        add("fortify", fort_target)
    for province in state.get("provinces") or []:
        owner = province.get("owner")
        if owner not in ("player", "neutral") and relations.get(owner) == "war":
            add("attack", province.get("name"))
    add("rebalance_army")
    add("train_readiness")
    expanded = False
    for province in state.get("provinces") or []:
        if province.get("owner") == "neutral" and not expanded:
            add("expand", province.get("name"))
            expanded = True
    for name, relation in relations.items():
        if relation in ("neutral", "war"):
            add("diplomacy", name)
    for ally in (state.get("diplomacy") or {}).get("coalition") or []:
        add("coordinate_coalition", ally)
    owned = _owned(state)
    if owned:
        vp = max(owned, key=lambda p: p["victory_points"])
        add("secure_victory_points", vp["name"])
    add("plan", "balanced_growth")
    return candidates or [{"kind": "manage_resources", "target": None}, {"kind": "plan"}]


def action_features(state: dict, action: dict) -> list[float]:
    """Fixed-length numeric features of one state-action pair for the learned policy."""
    kind = action.get("kind") or "plan"
    target = action.get("target")
    focus = set(scenario_info(state.get("scenario", "economic_development"))
                .get("focus_actions") or ())
    resources = state.get("resources") or {}
    food = float(resources.get("food", 0) or 0)
    metal = float(resources.get("metal", 0) or 0)
    low = 1.0 if min(food, metal) < 300 else 0.0
    pressure = max(0.0, min(1.0, (700.0 - min(food, metal)) / 700.0))
    owned = _owned(state)
    turn = int(state.get("turn", 0))
    max_turns = max(1, int(state.get("max_turns", DEFAULT_TURNS)))
    progress_frac = min(1.0, turn / max_turns)
    infra_room = sum(max(0, 5 - int(p["infra"])) for p in owned)
    infra_room_norm = min(1.0, infra_room / max(1.0, len(owned) * 4.0))
    fort_room = sum(max(0, 3 - int(p["forts"])) for p in owned)
    fort_room_norm = min(1.0, fort_room / max(1.0, len(owned) * 3.0))
    vp_room = sum(max(0, 3 - int(p["forts"])) for p in owned if p["victory_points"] >= 3)
    vp_room_norm = min(1.0, vp_room / 6.0)
    military = state.get("military") or {}
    total_mil = sum(int(value or 0) for value in military.values())
    army_small = max(0.0, min(1.0, (4.0 - total_mil) / 4.0))
    strength = military_strength(state)
    relations = (state.get("diplomacy") or {}).get("relations") or {}
    war_province = next(
        (p for p in state.get("provinces") or []
         if p["owner"] not in ("player", "neutral") and relations.get(p["owner"]) == "war"
         and (not target or p["name"] == target)), None)
    war_def = ((war_province["defense"] + war_province["forts"] * 4) if war_province else 8.0)
    attack_margin = max(-1.0, min(2.0, (strength - war_def) / 10.0))
    total_mil_safe = max(1, total_mil)
    inf_share = military.get("infantry", 0) / total_mil_safe
    tank_share = military.get("tanks", 0) / total_mil_safe
    art_share = military.get("artillery", 0) / total_mil_safe
    imbalance = min(1.0, abs(inf_share - 0.55) + abs(tank_share - 0.25) + abs(art_share - 0.20))
    research_total = sum(int(value or 0) for value in (state.get("research") or {}).values())
    research_gap = max(0.0, min(1.0, (6.0 - research_total) / 6.0))
    readiness_gap = max(0.0, min(1.0, (90.0 - float(state.get("readiness", 70))) / 50.0))
    neutral_exists = 1.0 if any(p["owner"] == "neutral" for p in state.get("provinces") or []) else 0.0
    neutral_relation = 1.0 if any(value == "neutral" for value in relations.values()) else 0.0
    coalition_exists = 1.0 if ((state.get("diplomacy") or {}).get("coalition") or []) else 0.0
    plan_unset = 1.0 if not ((state.get("flags") or {}).get("plan")) else 0.0
    rationing = 1.0 if int((state.get("flags") or {}).get("rationing", 0) or 0) > 0 else 0.0
    is_neutral_diplomacy = (kind == "diplomacy" and relations.get(target) == "neutral")
    is_war_diplomacy = (kind == "diplomacy" and relations.get(target) == "war")

    features: list[float] = [1.0]
    features.extend(1.0 if kind == name else 0.0 for name in allowed_actions())
    features.append(1.0 if kind in focus else 0.0)
    features.append(1.0 if _can_afford_action(state, kind, target) else 0.0)
    interactions = [
        low if kind == "manage_resources" else 0.0,
        pressure if kind == "manage_resources" else 0.0,
        rationing if kind == "manage_resources" else 0.0,
        infra_room_norm if kind == "develop_economy" else 0.0,
        fort_room_norm if kind == "fortify" else 0.0,
        1.0 if kind == "research" and _can_afford_action(state, kind, target) else 0.0,
        army_small if kind == "produce_unit" else 0.0,
        attack_margin if kind == "attack" else 0.0,
        attack_margin if kind == "produce_unit" else 0.0,
        neutral_exists if kind == "expand" else 0.0,
        neutral_relation if kind == "diplomacy" else 0.0,
        1.0 if is_neutral_diplomacy else 0.0,
        1.0 if is_war_diplomacy else 0.0,
        coalition_exists if kind == "coordinate_coalition" else 0.0,
        readiness_gap if kind == "train_readiness" else 0.0,
        readiness_gap if kind == "attack" else 0.0,
        vp_room_norm if kind == "secure_victory_points" else 0.0,
        imbalance if kind == "rebalance_army" else 0.0,
        research_gap if kind == "research" else 0.0,
        plan_unset if kind == "plan" else 0.0,
        progress_frac if kind == "develop_economy" else 0.0,
        progress_frac if kind == "produce_unit" else 0.0,
        1.0 if kind == "produce_unit" and target == "infantry" else 0.0,
        1.0 if kind == "produce_unit" and target == "artillery" else 0.0,
        1.0 if kind == "produce_unit" and target == "tanks" else 0.0,
        1.0 if kind == "research" and target == "industry" else 0.0,
    ]
    features.extend(float(value) for value in interactions)
    return features


def feature_count() -> int:
    probe = new_state("economic_development", "normal", 1)
    return len(action_features(probe, {"kind": "plan", "target": "balanced_growth"}))


def _dot(weights, features) -> float:
    limit = min(len(weights), len(features))
    total = 0.0
    for index in range(limit):
        total += float(weights[index]) * float(features[index])
    return total


def learned_action(state: dict, weights) -> tuple[dict, str]:
    """Pick the available practice action with the highest learned linear score."""
    candidates = candidate_actions(state)
    best_action = candidates[0]
    best_score = None
    for action in candidates:
        score = _dot(weights, action_features(state, action))
        if best_score is None or score > best_score + 1e-12:
            best_score = score
            best_action = action
    label = ACTION_LABELS.get(best_action.get("kind"), best_action.get("kind"))
    return best_action, (f"Learned policy selected {label.lower()} from visible practice "
                         "state features (trained from simulator experience).")
LONG_TERM_SCENARIO = "long_term_strategic_planning"
LONG_TERM_TURNS = 48


def _infra_target(state):
    options = [p for p in _owned(state) if p["infra"] < 5]
    return max(options, key=lambda p: p["infra"])["name"] if options else None


def _fort_target(state):
    options = [p for p in _owned(state) if p["forts"] < 3]
    return max(options, key=lambda p: p["victory_points"])["name"] if options else None


def _war_target(state):
    return next((p for p in state["provinces"]
                 if p["owner"] not in ("player", "neutral")
                 and state["diplomacy"]["relations"].get(p["owner"]) == "war"), None)


def strategy_action(state: dict, strategy: str = "balanced",
                    weights=None) -> tuple[dict, str, list[str]]:
    """One practice action from a named strategy; alternatives are other names."""
    if strategy == LEARNED_STRATEGY:
        alternatives = list(STRATEGY_NAMES)
        if weights:
            action, reasoning = learned_action(state, weights)
            return action, reasoning, alternatives
        action, reasoning, _old = auto_action(state)
        return action, reasoning, alternatives
    if strategy not in STRATEGY_NAMES:
        strategy = "balanced"
    alternatives = [name for name in STRATEGY_NAMES if name != strategy]
    if strategy == "balanced":
        action, reasoning, _old = auto_action(state)
        return action, reasoning, alternatives
    if state.get("turn", 0) >= state.get("max_turns", DEFAULT_TURNS):
        return ({"kind": "plan", "target": "review"},
                "Review the completed practice state; the practice state shows the turn limit.",
                alternatives)
    resources = state.get("resources") or {}
    target = _war_target(state)
    if any(resources.get(key, 0) < 300 for key in ("food", "metal")):
        return ({"kind": "manage_resources", "target": None},
                "The visible practice state shows low food or metal; protect reserves first.",
                alternatives)
    if strategy == "economy_first":
        target_name = _infra_target(state)
        if target_name:
            return ({"kind": "develop_economy", "target": target_name},
                    f"The visible practice state shows {target_name} can grow; improve the economy.",
                    alternatives)
        if state["research"].get("industry", 0) <= 4 and resources.get("money", 0) > 300:
            return ({"kind": "research", "target": "industry"},
                    "The visible practice state shows research can improve production; fund industry.",
                    alternatives)
        if any(p["infra"] < 5 for p in _owned(state)):
            return ({"kind": "develop_economy", "target": _infra_target(state)},
                    "The visible practice state still has building room; keep developing.",
                    alternatives)
        return ({"kind": "manage_resources", "target": None},
                "The visible practice state has no economy action left; hold reserves and supply.",
                alternatives)
    if strategy == "defense_first":
        target_name = _fort_target(state)
        if target_name:
            return ({"kind": "fortify", "target": target_name},
                    f"The visible practice state shows {target_name} needs defence; fortify it.",
                    alternatives)
        if state.get("readiness", 70) < 90:
            return ({"kind": "train_readiness", "target": None},
                    "The visible practice state shows readiness is below 90; train and supply.",
                    alternatives)
        return ({"kind": "produce_unit", "target": "infantry"},
                "The visible practice state shows defence is ready; add a reserve force.",
                alternatives)
    if strategy == "aggressive":
        if target and military_strength(state) >= target["defense"] * 0.9:
            return ({"kind": "attack", "target": target["name"]},
                    f"The visible practice state shows enough strength against {target['name']}; attack.",
                    alternatives)
        if state["military"].get("infantry", 0) < 12 or not target:
            return ({"kind": "produce_unit", "target": "infantry"},
                    "The visible practice state shows the force is not ready; produce infantry first.",
                    alternatives)
        if state.get("readiness", 70) < 85:
            return ({"kind": "train_readiness", "target": None},
                    "The visible practice state shows the force exists but needs readiness; train first.",
                    alternatives)
        neutral = next((p for p in state["provinces"] if p["owner"] == "neutral"), None)
        if neutral:
            return ({"kind": "expand", "target": neutral["name"]},
                    f"The visible practice state shows neutral {neutral['name']}; expand carefully.",
                    alternatives)
        return ({"kind": "produce_unit", "target": "artillery"},
                "The visible practice state shows no attack target; build artillery strength.",
                alternatives)
    if strategy == "diplomatic":
        for name, relation in state["diplomacy"]["relations"].items():
            if relation == "neutral":
                return ({"kind": "diplomacy", "target": name},
                        f"The visible practice state shows neutral {name}; improve relations first.",
                        alternatives)
        coalition = state["diplomacy"].get("coalition") or []
        if coalition:
            return ({"kind": "coordinate_coalition", "target": coalition[0]},
                    f"The visible practice state shows coalition partner {coalition[0]}; coordinate.",
                    alternatives)
        target_name = _infra_target(state)
        if target_name:
            return ({"kind": "develop_economy", "target": target_name},
                    f"The visible practice state shows {target_name} can grow; develop safely.",
                    alternatives)
        return ({"kind": "manage_resources", "target": None},
                "The visible practice state has no diplomatic action; protect resources.",
                alternatives)
    action, reasoning, _old = auto_action(state)
    return action, reasoning, alternatives


def simulate_plan(state: dict, strategy: str = "balanced", turns: int = 4,
                  weights=None) -> dict:
    """Evaluate a strategy in a private copy of the state; no records are changed."""
    sim = copy.deepcopy(state)
    start_score = float(sim.get("score") or 0.0)
    decisions = []
    mistakes = []
    limit = max(1, int(turns))
    for _ in range(limit):
        if int(sim.get("turn", 0)) >= int(sim.get("max_turns", DEFAULT_TURNS)):
            break
        action, reasoning, _alts = strategy_action(sim, strategy, weights=weights)
        result = step(sim, action, sim.get("difficulty"))
        sim = result["state"]
        mistakes.extend(result["mistakes"])
        decisions.append({"turn": sim["turn"], "action": action.get("kind"),
                          "target": action.get("target"), "outcome": list(result["notes"]),
                          "mistakes": list(result["mistakes"])})
    score = score_state(sim)
    allowed = strategy in STRATEGY_NAMES or (strategy == LEARNED_STRATEGY and bool(weights))
    return {
        "strategy": strategy if allowed else "balanced",
        "label": STRATEGY_LABELS.get(strategy, strategy),
        "turns": len(decisions),
        "score": score,
        "score_delta": round(score - start_score, 2),
        "objective_progress": objective_progress(sim),
        "mistakes": mistakes,
        "mistake_count": len(mistakes),
        "decisions": decisions,
        "simulation_version": SIM_VERSION,
        "incomplete_mechanics": list((sim.get("mechanics") or {}).get("incomplete") or []),
    }



def compare_strategies(state: dict, strategies: list[str] | None = None,
                       turns: int = 4, weights=None) -> dict:
    """Compare named strategies on the same state and return the best first."""
    names = list(strategies or STRATEGY_NAMES)
    allowed = set(STRATEGY_NAMES)
    if weights:
        allowed.add(LEARNED_STRATEGY)
    results = [simulate_plan(state, name, turns, weights=weights)
               for name in names if name in allowed]
    for item in results:
        objective = float(item.get("objective_progress") or 0.0)
        score = float(item.get("score") or 0.0)
        item["combined_score"] = round(
            objective * 0.6 + score * 0.4 - item.get("mistake_count", 0) * 3.0
            + max(-20.0, min(20.0, float(item.get("score_delta") or 0))) * 0.2, 2)
    results.sort(key=lambda item: (-item["combined_score"], item["strategy"]))
    if results:
        results[0]["chosen"] = True
    return {"chosen": results[0] if results else None, "alternatives": results,
            "note": "Compared by private offline simulation; expected values are not promises.",
            "simulation_version": SIM_VERSION}


def long_term_state(seed: int | None = None, difficulty: str = "normal") -> dict:
    """Fresh persistent long-term campaign state with multi-area objectives."""
    state = new_state(LONG_TERM_SCENARIO, difficulty if difficulty in DIFFICULTIES else "normal", seed)
    state["max_turns"] = LONG_TERM_TURNS
    state["long_term"] = True
    state["mechanics"] = dict(state.get("mechanics") or {})
    incomplete = list(state["mechanics"].get("incomplete") or [])
    extra = ("Long-term campaign condenses many turns into practice turns; real player activity, "
             "alliances and seasonal events are simplified.")
    if extra not in incomplete:
        incomplete.append(extra)
    state["mechanics"]["incomplete"] = incomplete
    state["objective_progress"] = objective_progress(state)
    state["score"] = score_state(state)
    return state


def long_term_objectives(state: dict) -> list[dict]:
    """Progress for each requested long-term campaign area."""
    owned = _owned(state)
    relations = (state.get("diplomacy") or {}).get("relations") or {}
    agreements = (state.get("diplomacy") or {}).get("agreements") or []
    peace = sum(1 for value in relations.values() if value in ("peace", "ally"))
    forts = sum(int(p.get("forts") or 0) for p in owned)
    readiness = float(state.get("readiness") or 0)
    economy = economy_strength(state)
    strength = military_strength(state)
    research = sum((state.get("research") or {}).values())
    territory = len(owned)
    victory = victory_points(state)
    diplomacy_value = peace + len(agreements)

    def pct(value, target):
        return round(max(0.0, min(100.0, (float(value) / float(target)) * 100.0)), 1)

    defense_value = forts * 15.0 + readiness * 0.5 + territory * 5.0
    return [
        {"key": "economic_development", "label": "Economic development", "current": economy,
         "target": 55.0, "unit": "strength", "progress": pct(economy, 55.0)},
        {"key": "military_production", "label": "Military production", "current": strength,
         "target": 90.0, "unit": "strength", "progress": pct(strength, 90.0)},
        {"key": "research_priorities", "label": "Research priorities", "current": research,
         "target": 5.0, "unit": "levels", "progress": pct(research, 5.0)},
        {"key": "territorial_control", "label": "Territorial control", "current": territory,
         "target": 4.0, "unit": "provinces", "progress": pct(territory, 4.0)},
        {"key": "diplomacy", "label": "Diplomacy and agreements", "current": diplomacy_value,
         "target": 2.0, "unit": "peace/agreements", "progress": pct(diplomacy_value, 2.0)},
        {"key": "defensive_planning", "label": "Defensive planning",
         "current": round(defense_value, 1), "target": 100.0, "unit": "defence score",
         "progress": pct(defense_value, 100.0)},
        {"key": "victory_objectives", "label": "Victory objectives", "current": victory,
         "target": 12.0, "unit": "victory points", "progress": pct(victory, 12.0)},
    ]


def long_term_summary(state: dict) -> dict:
    items = long_term_objectives(state)
    overall = round(sum(item["progress"] for item in items) / max(1, len(items)), 1)
    scenario = scenario_info(LONG_TERM_SCENARIO)
    resources = state.get("resources") or {}
    return {
        "scenario": LONG_TERM_SCENARIO, "title": scenario.get("title"),
        "turn": int(state.get("turn", 0)),
        "max_turns": int(state.get("max_turns", LONG_TERM_TURNS)),
        "score": float(state.get("score") or 0.0),
        "objective_progress": float(objective_progress(state)),
        "overall_progress": overall, "objectives": items,
        "resources": {key: resources.get(key) for key in
                      ("food", "goods", "metal", "oil", "rare", "money")},
        "incomplete_mechanics": list((state.get("mechanics") or {}).get("incomplete") or []),
        "ruleset_id": state.get("ruleset_id", RULESET_ID),
        "simulation_version": SIM_VERSION,
        "status": ("completed" if int(state.get("turn", 0)) >= int(state.get("max_turns", LONG_TERM_TURNS))
                   else "in_progress"),
    }
