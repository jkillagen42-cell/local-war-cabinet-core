"""Build the two versioned rulesets consumed by the application.

Inputs : lwc/data/cow_units.json (extracted from cow-calc, MIT)
         doctrine modifiers published by the Call of War wiki (values as read by
         cow-calc's synthesiser; marked "estimated" because the wiki publishes
         them as images, not text)
Outputs: lwc/data/cow_rules.json, lwc/data/s1914_rules.json

Usage: python scripts/build_rulesets.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "lwc" / "data"
VERIFIED = "2026-12-13"
COW_VERIFIED = "2026-12-17"

W_COMBAT = "https://wiki.callofwar.com/wiki/COMBAT (official wiki, edited 2025-10-29)"
W_DOCTRINE = "https://wiki.callofwar.com/wiki/DOCTRINES (official wiki, edited 2024-03-06)"
W_MORALE = "https://wiki.callofwar.com/wiki/MORALE_%26_UPRISINGS (official wiki, edited 2024-03-07)"
W_BUILD = "https://wiki.callofwar.com/wiki/BUILDINGS (official wiki, edited 2021-06-16)"
W_RESEARCH = "https://wiki.callofwar.com/wiki/RESEARCH (official wiki, edited 2022-01-04)"
W_TERRAIN = "https://wiki.callofwar.com/wiki/TERRAIN (official wiki, edited 2020-12-17)"
W_CONSTRUCT = ("https://wiki.callofwar.com/wiki/CONSTRUCTION_%26_PRODUCTION "
               "(official wiki, edited 2023-04-13)")
W_RESOURCES = ("https://wiki.callofwar.com/wiki/RESOURCES_%26_MARKET "
               "(official wiki, edited 2020-12-17)")
W_VICTORY = "https://wiki.callofwar.com/wiki/VICTORY_CONDITIONS (official wiki, edited 2020-12-18)"
W_FAQ = "https://wiki.callofwar.com/wiki/FREQUENTLY_ASKED_QUESTIONS_(FAQ) (official wiki)"

UNKNOWN_BUILDING_COSTS = (
    "Exact build costs and construction times are shown in the in-game build menu; "
    "the official wiki does not publish numeric values. Observe them in game before planning.")
UNKNOWN_RESEARCH_VALUES = (
    "Exact research resource costs and durations are shown in the in-game research details "
    "panel; the official wiki does not publish numeric values.")
COWCALC = "https://github.com/agokule/cow-calc (MIT), data mirrors the in-game unit panels"
DXCALC = "https://dxcalc.com/share/cow.info.html (dxter's calculator help page)"

# Doctrine bonuses. Percent changes, additive before they are applied.
# The official wiki publishes these as images; these numbers are cow-calc's
# reading of them, therefore confidence = "estimated".
DOCTRINE_MODIFIERS = {
    "Allies": {
        "overall": {"time": -30},
        "units": {
            "Mechanized Infantry": {"cost": -10, "hp": 10},
            "Commandos": {"dmg": {"unarmored": 15}},
            "Paratroopers": {"cost": -15, "hp": 10},
            "SP Artillery": {"dmg": {"heavy_armor": 15}, "hp": 10},
            "Tank Destroyer": {"cost": -15},
            "Tactical Bomber": {"dmg": {"light_armor": 15}},
            "Strategic Bomber": {"hp": 15},
            "Destroyer": {"dmg": {"submarine": 15}},
            "Nuclear Bomber": {"hp": 15},
        },
    },
    "Axis": {
        "overall": {"dmg": {"all": 15}, "hp": 15, "cost": 10},
        "units": {
            "Motorized Infantry": {"dmg": {"unarmored": 15}},
            "Anti Air": {"dmg": {"heavy_armor": 15, "airplane": 15}},
            "Medium Tank": {"hp": 10},
            "Heavy Tank": {"dmg": {"all": 10}},
            "Attack Bomber": {"dmg": {"unarmored": 15, "heavy_armor": 15}},
            "Submarine": {"dmg": {"ship": 15}},
            "Rocket": {"dmg": {"all": 15}},
            "Rocket Fighter": {"dmg": {"airplane": 15}},
        },
    },
    "Comintern": {
        "overall": {"cost": -15, "dmg": {"all": -10}},
        "units": {
            "Militia": {"terrain": {"mountains": 50, "urban": 25}},
            "Infantry": {"time": -30},
            "Artillery": {"cost": -10, "time": -20},
            "Anti Tank": {"dmg": {"light_armor": 15, "heavy_armor": 15}},
            "Medium Tank": {"dmg": {"all": 10}, "time": -20},
            "Heavy Tank": {"dmg": {"heavy_armor": 15}, "hp": 10},
            "Attack Bomber": {"hp": 15, "time": -15},
            "Cruiser": {"hp": 15},
            "Rocket Artillery": {"time": -20},
            "SP Rocket Artillery": {"dmg": {"all": 10}},
        },
    },
    "Pan-Asian": {
        "overall": {"hp": -10, "terrain": {"all": 20}},
        "units": {
            "Infantry": {"hp": 10, "terrain": {"forest": 30}},
            "Artillery": {"dmg": {"unarmored": 15}, "cost": -10},
            "Armored Car": {"dmg": {"unarmored": 20}},
            "Light Tank": {"dmg": {"unarmored": 15, "light_armor": 15}},
            "Interceptor": {"dmg": {"airplane": 15}},
            "Naval Bomber": {"dmg": {"ship": 15, "submarine": 15}},
            "Battleship": {"dmg": {"all": 10}, "hp": 10},
            "Aircraft Carrier": {"time": -20},
            "Flying Bomb": {"dmg": {"all": 20}, "time": -30},
        },
    },
}

# name, province type, resources, prerequisite, effect (official wiki BUILDINGS)
BUILDINGS = [
    ("Barracks", "Urban", "Food, Goods, Metal", "Recruit Infantry",
     "Required to recruit Infantry units. Each building level halves unit production time until the unit minimum is reached."),
    ("Ordnance Foundry", "Urban", "Food, Goods, Metal", "Produce support units",
     "Required to produce support units that usually feature larger gun calibers. Each level halves production time to the unit minimum."),
    ("Tank Plant", "Urban", "Metal, Oil, Rare Materials", "Produce tank units",
     "Required to produce tank units. Each level halves production time to the unit minimum."),
    ("Aircraft Factory", "Urban", "Goods, Metal, Rare Materials", "Produce air units",
     "Required to produce air units and allows aircraft to take off or land. Each level halves production time to the unit minimum and reduces refuel time."),
    ("Naval Base", "Urban shoreline", "Goods, Metal, Oil", "Produce naval units",
     "Shoreline only. Required to produce naval units. Each level halves production time to the unit minimum and reduces embark delay."),
    ("Secret Lab", "Urban", "Food, Oil, Rare Materials", "Produce secret weapons",
     "Required to produce secret weapons. Each level halves production time to the unit minimum. Current level is hidden from other players."),
    ("Industry", "Urban", "Metal, Oil, Rare Materials", "",
     "Increases resource and money production in the province. Higher levels increase production further."),
    ("Bunkers", "Urban", "Food, Goods, Metal", "",
     "Reduces damage taken by units in the province centre. Level 3 or higher hides army composition; scouts can reveal it."),
    ("Capitol", "Urban", "Food, Goods, Metal", "",
     "Keeps up morale in the country. Farther provinces get a larger morale penalty. Only one per country; can be moved. Losing it lowers owner morale, raises conqueror morale and lets the conqueror steal part of the owner's money."),
    ("Local Industry", "Rural", "Metal, Oil, Rare Materials", "",
     "Increases resource and money production in the province. Higher levels increase production further."),
    ("Airstrip", "Rural", "Goods, Metal, Rare Materials", "",
     "Allows aircraft to take off or land. Level reduces refuel time."),
    ("Fortifications", "Rural", "Food, Goods, Metal", "",
     "Reduces damage taken by units in the province centre. Level 3 hides army composition; scouts can reveal it."),
    ("Local Port", "Rural shoreline", "Goods, Metal, Oil", "",
     "Shoreline only. Reduces delay for units embarking or disembarking on this shoreline. Each level reduces the delay further."),
    ("Infrastructure", "Any", "Food, Goods, Oil", "",
     "Increases unit movement speed anywhere within the province. Higher levels increase the speed bonus."),
    ("Propaganda Office", "Any", "Food, Goods, Rare Materials", "",
     "Adds a positive province morale modifier. Higher levels increase the effect."),
    ("Recruiting Station", "Any", "Food, Goods, Metal", "",
     "Increases manpower production rate in the province. Higher levels increase the rate."),
]


def build_cow() -> dict:
    units = json.loads((DATA / "cow_units.json").read_text(encoding="utf-8"))
    flat = []
    for unit_type in units["unit_types"]:
        for variant in unit_type["variants"]:
            if variant["doctrine"] != "Allies":
                continue          # other doctrines are derived from these baselines
            flat.append({**variant, "category": unit_type["category"], "source": COWCALC})

    rules = {
        "combat": {
            "top_n_units_per_armour_class": {"value": 10, "source": W_COMBAT,
                "comment": "Only the 10 strongest values per armour class contribute."},
            "damage_efficiency_from_hitpoints": {"value": {"at_zero_hp_percent": 20, "at_full_hp_percent": 100},
                "source": W_COMBAT, "comment": "Linear between the two end points."},
            "random_factor": {"value": {"min": -0.20, "max": 0.20, "rerolled_each_round": True}, "source": W_COMBAT},
            "home_defence": {"value": {"damage_bonus_percent": 15, "damage_reduction_percent": 15}, "source": W_COMBAT},
            "kill_threshold": {"value": {"unit_type_hp_fraction": 0.5}, "source": W_COMBAT},
            "combat_round_minutes": {"value": 30, "source": W_COMBAT},
            "melee_range_km": {"value": 5, "source": W_COMBAT},
            "splash_radius_km": {"value": 5, "source": W_COMBAT},
            "patrol": {"value": {"interval_minutes": 15, "damage_multiplier": 0.5}, "source": W_COMBAT},
            "conquered_province_morale": {"value": 25, "source": W_COMBAT},
        },
        "ranges_km": {
            "Artillery": {"value": 50, "source": DXCALC},
            "SP Artillery": {"value": 50, "source": DXCALC},
            "Rocket Artillery": {"value": 50, "source": DXCALC},
            "SP Rocket Artillery": {"value": 50, "source": DXCALC},
            "Cruiser": {"value": 50, "source": DXCALC},
            "Battleship": {"value": 75, "source": DXCALC},
            "Railroad Gun": {"value": 100, "source": DXCALC},
            "Aircraft Carrier": {"value": 50, "source": DXCALC},
        },
        "morale": {
            "target_morale_base": {"value": 102, "source": W_MORALE},
            "daychange_shift_fraction": {"value": 0.15, "source": W_MORALE},
            "uprising_threshold_percent": {"value": 30, "source": W_MORALE},
            "uprising_chance_at_25_percent": {"value": 14, "source": W_MORALE},
            "garrison_strength_for_zero_chance": {"value": 10, "source": W_MORALE},
            "neighbour_morale_neutral_point": {"value": 80, "source": W_MORALE},
            "capital_lost_penalty": {"value": 20, "source": W_MORALE},
            "capital_captured_bonus": {"value": 10, "source": W_MORALE},
        },
        "doctrine_modifiers": {
            d: {"value": mods, "source": W_DOCTRINE, "confidence": "estimated"}
            for d, mods in DOCTRINE_MODIFIERS.items()
        },
        "research": {
            "concurrent_projects": {"value": 2, "source": W_RESEARCH,
                "comment": "Two research projects can run at the same time."},
            "previous_level_required": {"value": "usually", "source": W_RESEARCH,
                "comment": "Some projects require other research first; usually the previous level."},
            "day_of_game_availability": {"value": True, "source": W_RESEARCH,
                "comment": "Projects can be blocked by day of game; doctrine affects availability."},
            "categories_match_production_buildings": {"value": True, "source": W_RESEARCH,
                "comment": "Unit research categories match build-menu categories and production buildings."},
            "elite_level_requires_blueprints": {"value": True, "source": W_RESEARCH},
            "numeric_cost_status": {"value": "not published in official wiki text", "source": W_RESEARCH,
                "confidence": "unknown", "comment": UNKNOWN_RESEARCH_VALUES},
            "numeric_duration_status": {"value": "not published in official wiki text", "source": W_RESEARCH,
                "confidence": "unknown", "comment": UNKNOWN_RESEARCH_VALUES},
            "upgrade_cost_fraction_of_target_production": {"value": 0.5, "source": W_RESEARCH,
                "comment": "Upgrading costs 50% of production cost of the target level."},
            "upgrade_time_fraction_of_target_production": {"value": 0.5, "source": W_RESEARCH,
                "comment": "Upgrading takes 50% of production time of the target level."},
            "parallel_upgrade_time": {"value": "longest_upgrade_time", "source": W_RESEARCH,
                "comment": "Upgrade costs are summed; all upgraded units share the longest upgrade time."},
            "upgrade_restrictions": {"value": {
                "land_units_at_sea": False, "aircraft_in_air": False,
                "while_performing_action": False, "can_cancel": False},
                "source": W_RESEARCH},
            "supply_drop_interval_days": {"value": [2, 3], "source": W_RESEARCH},
            "supply_drop_capture_hours": {"value": 36, "source": W_RESEARCH},
            "supply_drop_rewards": {"value": {
                "resources_chance_percent": 40, "blueprint_chance_percent": 60},
                "source": W_RESEARCH},
            "blueprints_persist": {"value": True, "source": W_RESEARCH,
                "comment": "Earned or purchased blueprints remain permanently."},
        },
        "production_prerequisites": {
            "production_buildings": {"value": {
                "Infantry": "Barracks", "Support": "Ordnance Foundry",
                "Tank": "Tank Plant", "Aircraft": "Aircraft Factory",
                "Naval": "Naval Base", "Secret": "Secret Lab"},
                "source": f"{W_CONSTRUCT}; {W_BUILD}",
                "comment": "Research categories match production building categories."},
            "costs_paid_upfront": {"value": True, "source": W_CONSTRUCT},
            "morale_penalty_threshold_percent": {"value": 80, "source": W_CONSTRUCT,
                "comment": "Unit production and construction times increase below 80% morale."},
            "building_level_halves_time": {"value": True, "source": W_CONSTRUCT},
            "minimum_time_at_building_level": {"value": "usually equal to unit level",
                "source": W_CONSTRUCT, "confidence": "estimated",
                "comment": "In most cases; some units unlocked later differ. Higher building levels usually have no effect."},
            "next_unit_level_doubles_time": {"value": "in most cases", "source": W_CONSTRUCT,
                "confidence": "estimated"},
            "speed_up_skip_hours": {"value": 12, "source": W_CONSTRUCT,
                "comment": "Gold speed-up skips 12 hours; gold price is shown in game."},
            "build_queue": {"value": "premium account feature", "source": W_CONSTRUCT},
            "cancellable": {"value": True, "source": W_CONSTRUCT,
                "comment": "Construction or production in progress can be cancelled in the build menu."},
            "numeric_cost_status": {"value": "not published in official wiki text", "source": W_BUILD,
                "confidence": "unknown", "comment": UNKNOWN_BUILDING_COSTS},
            "numeric_time_status": {"value": "not published in official wiki text", "source": W_BUILD,
                "confidence": "unknown", "comment": UNKNOWN_BUILDING_COSTS},
        },
        "terrain": {
            "types": {"value": ["plains", "forest", "hills", "mountains", "sea"],
                "source": W_TERRAIN,
                "comment": "Forest and hills share one UI class. Urban is a province type."},
            "plains": {"value": {"motorized_and_tanks": "faster and more damage"},
                "source": W_TERRAIN, "confidence": "qualitative"},
            "forest_hills": {"value": {"ordnance_and_ambush": "more damage",
                "motorized_and_tanks": "slower"},
                "source": W_TERRAIN, "confidence": "qualitative"},
            "mountains": {"value": {"all_units": "slower",
                "certain_ordnance_and_infantry": "more damage"},
                "source": W_TERRAIN, "confidence": "qualitative"},
            "sea": {"value": {"ships_only": True,
                "land_units": "become transports"},
                "source": W_TERRAIN, "confidence": "qualitative"},
            "numeric_modifier_status": {"value": "per-unit values are in the unit details panel, not wiki text",
                "source": W_TERRAIN, "confidence": "unknown",
                "comment": "Unit rows carry strength_modifier where cow-calc has it; attack/speed modifiers may be null."},
        },
        "fortifications": {
            "bunkers_province_type": {"value": "urban", "source": W_BUILD},
            "fortifications_province_type": {"value": "rural", "source": W_BUILD},
            "damage_reduction": {"value": "units in province centre; increases with level",
                "source": W_BUILD, "confidence": "qualitative"},
            "composition_hidden_from_level": {"value": 3, "source": W_BUILD,
                "comment": "Bunkers level 3+ and Fortifications level 3 hide composition."},
            "revealed_by": {"value": "certain scout units", "source": W_BUILD},
            "numeric_reduction_status": {"value": "not published in official wiki text",
                "source": W_BUILD, "confidence": "unknown"},
        },
        "resource_production": {
            "all_provinces_produce_manpower_money": {"value": True, "source": W_RESOURCES},
            "production_influences": {"value": ["province morale", "Industry or Local Industry level",
                "troop upkeep", "Recruiting Station for manpower"],
                "source": f"{W_RESOURCES}; {W_BUILD}", "confidence": "qualitative"},
            "building_resources": {"value": {
                "Barracks": ["food", "goods", "metal"],
                "Ordnance Foundry": ["food", "goods", "metal"],
                "Tank Plant": ["metal", "oil", "rare"],
                "Aircraft Factory": ["goods", "metal", "rare"],
                "Naval Base": ["goods", "metal", "oil"],
                "Secret Lab": ["food", "oil", "rare"],
                "Industry": ["metal", "oil", "rare"],
                "Bunkers": ["food", "goods", "metal"],
                "Capitol": ["food", "goods", "metal"],
                "Local Industry": ["metal", "oil", "rare"],
                "Airstrip": ["goods", "metal", "rare"],
                "Fortifications": ["food", "goods", "metal"],
                "Local Port": ["goods", "metal", "oil"],
                "Infrastructure": ["food", "goods", "oil"],
                "Propaganda Office": ["food", "goods", "rare"],
                "Recruiting Station": ["food", "goods", "metal"]},
                "source": W_BUILD},
            "market": {"value": {"manual_offers": True, "small_fee": True,
                "gold_ratio_fixed": True}, "source": W_RESOURCES, "confidence": "qualitative"},
        },
        "victory_conditions": {
            "victory_point_goal": {"value": "conquer provinces for victory points; highest VP wins when threshold is exceeded",
                "source": W_VICTORY},
            "end_timing": {"value": "next day change after threshold is exceeded", "source": W_VICTORY},
            "threshold_location": {"value": "Newspaper ranking and Game Info; varies by scenario and solo or coalition",
                "source": W_VICTORY},
            "solo_typical_percent": {"value": 45, "source": W_FAQ, "confidence": "estimated",
                "comment": "FAQ states typically 45% of all victory points for solo; always check the Newspaper."},
            "coalition_typical_percent": {"value": 65, "source": W_FAQ, "confidence": "estimated",
                "comment": "FAQ states typically 65% for a coalition; always check the Newspaper."},
            "timeout_days": {"value": {"small": 35, "medium": 49, "big": 70},
                "source": W_VICTORY},
            "timeout_warning_days": {"value": 7, "source": W_VICTORY},
            "retirement_victory": {"value": {"active_players": 3, "all_must_agree": True},
                "source": W_VICTORY},
            "dominion": {"value": {"control_points": "usually slightly more than half",
                "hold_ingame_days": 3, "varies_by_map": True, "coalitions_allowed": False},
                "source": W_VICTORY}, 
            "rewards": {"value": "gold by final placing; active players may receive gold",
                "source": W_VICTORY, "confidence": "qualitative"},
        },
    }
    # Morale mechanics confirmed from the official wiki; keep numeric rules above.
    rules["morale"].update({
        "range_min": {"value": 0, "source": W_MORALE},
        "range_max": {"value": 100, "source": W_MORALE},
        "affects_production": {"value": True, "source": W_MORALE},
        "affects_build_times": {"value": True, "source": W_MORALE},
        "affects_uprising_chance": {"value": True, "source": W_MORALE},
        "affects_neighbours": {"value": True, "source": W_MORALE},
        "below_30_can_revolt": {"value": True, "source": W_MORALE},
        "revolt_threshold_faq_percent": {"value": 31, "source": W_FAQ,
            "comment": "FAQ says provinces at 31% or less may revolt; wiki page says below 30. Keep both sources."},
        "capital_captured_bonus_percent": {"value": 10, "source": W_MORALE},
        "gold_propaganda_bonus_percent": {"value": 10, "source": W_MORALE},
        "unit_attack_causes_morale_damage": {"value": True, "source": W_MORALE},
    })

    building_details = {name: (category, resources, prerequisite, effect)
                        for name, category, resources, prerequisite, effect in BUILDINGS}
    buildings = []
    for name, (category, resources, prerequisite, effect) in building_details.items():
        buildings.append({
            "name": name, "level": None, "costs": {}, "effect": effect,
            "province_type": category.lower(),
            "resource_types": [item.strip().lower().replace("rare materials", "rare")
                               for item in resources.split(",")],
            "prerequisite": prerequisite or None,
            "construction_time_s": None,
            "cost_status": "unknown: not published in official wiki text; observe in game",
            "source": f"{W_BUILD} ({category} province)",
            "verified_on": COW_VERIFIED,
        })

    sources = [
        {"url": "https://wiki.callofwar.com/wiki/COMBAT", "title": "COMBAT",
         "edited": "2025-10-29", "verified_on": COW_VERIFIED, "used_for": "combat mechanics"},
        {"url": "https://wiki.callofwar.com/wiki/DOCTRINES", "title": "DOCTRINES",
         "edited": "2024-03-06", "verified_on": COW_VERIFIED,
         "used_for": "doctrine modifiers (estimated from images)", "confidence": "estimated"},
        {"url": "https://wiki.callofwar.com/wiki/MORALE_%26_UPRISINGS", "title": "MORALE & UPRISINGS",
         "edited": "2024-03-07", "verified_on": COW_VERIFIED, "used_for": "morale and uprisings"},
        {"url": "https://wiki.callofwar.com/wiki/BUILDINGS", "title": "BUILDINGS",
         "edited": "2021-06-16", "verified_on": COW_VERIFIED,
         "used_for": "building resources, effects and fortifications"},
        {"url": "https://wiki.callofwar.com/wiki/RESEARCH", "title": "RESEARCH",
         "edited": "2022-01-04", "verified_on": COW_VERIFIED,
         "used_for": "research mechanics and upgrades"},
        {"url": "https://wiki.callofwar.com/wiki/TERRAIN", "title": "TERRAIN",
         "edited": "2020-12-17", "verified_on": COW_VERIFIED,
         "used_for": "terrain effects (qualitative)"},
        {"url": "https://wiki.callofwar.com/wiki/CONSTRUCTION_%26_PRODUCTION",
         "title": "CONSTRUCTION & PRODUCTION", "edited": "2023-04-13", "verified_on": COW_VERIFIED,
         "used_for": "production prerequisites and build rules"},
        {"url": "https://wiki.callofwar.com/wiki/RESOURCES_%26_MARKET", "title": "RESOURCES & MARKET",
         "edited": "2020-12-17", "verified_on": COW_VERIFIED, "used_for": "resource production and market"},
        {"url": "https://wiki.callofwar.com/wiki/VICTORY_CONDITIONS", "title": "VICTORY CONDITIONS",
         "edited": "2020-12-18", "verified_on": COW_VERIFIED, "used_for": "victory conditions"},
        {"url": "https://wiki.callofwar.com/wiki/FREQUENTLY_ASKED_QUESTIONS_(FAQ)",
         "title": "FREQUENTLY ASKED QUESTIONS (FAQ)", "edited": "", "verified_on": COW_VERIFIED,
         "used_for": "typical victory thresholds and revolt threshold"},
        {"url": "https://github.com/agokule/cow-calc", "title": "cow-calc (MIT)",
         "edited": "", "verified_on": "2026-12-13", "used_for": "unit statistics and levels"},
        {"url": "https://dxcalc.com/share/cow.info.html", "title": "dxter calculator help page",
         "edited": "", "verified_on": "2026-12-13", "used_for": "unit ranges"},
    ]

    return {
        "ruleset": {
            "id": "cow-2.0-2026.12",
            "game": "call_of_war",
            "name": "Call of War 2.0",
            "game_version": ("Call of War 2.0 (unit values as published by cow-calc, extracted "
                             "2026-12-13; official wiki mechanics checked 2026-12-17)"),
            "source": (f"{W_COMBAT}; {COWCALC}; {DXCALC}; {W_RESEARCH}; {W_TERRAIN}; "
                       f"{W_CONSTRUCT}; {W_RESOURCES}; {W_VICTORY}; {W_FAQ}"),
            "verified_on": COW_VERIFIED,
            "notes": ("Unit statistics are the Allies baseline and match the in-game unit panel. "
                      "Doctrine bonuses are marked estimated: the wiki publishes them as images. "
                      "Building and research numeric costs/times are not published in wiki text, "
                      "so they are stored as unknown and must be observed in game. "
                      "Terrain effects are qualitative where exact per-unit numbers are not published."),
        },
        "sources": sources,
        "rules": rules,
        "units": flat,
        "buildings": buildings,
    }


def build_s1914() -> dict:
    """Supremacy 1914 uses a different damage falloff (size factors) and hourly ticks.

    No machine-readable unit damage table exists that we could verify, so unit
    values are intentionally absent. The calculator falls back to manual entry
    and says so in the UI instead of inventing numbers.
    """
    return {
        "ruleset": {
            "id": "s1914-2026.12",
            "game": "supremacy_1914",
            "name": "Supremacy 1914",
            "game_version": "Supremacy 1914 (rules verified 2026-12-13)",
            "source": ("https://forum.supremacy1914.com/index.php?article%2F17-size-factors%2F; "
                       "https://steamcommunity.com/sharedfiles/filedetails?id=1749425523 "
                       "(official game manual mirror); https://forum.supremacy1914.com/index.php?5-units-en%2F"),
            "verified_on": VERIFIED,
            "notes": ("Partial ruleset. Combat timing, size factors, morale effect and terrain "
                      "penalties are verified. Per-unit damage and hitpoint values are not published "
                      "in machine-readable form, so they must be entered from the in-game unit panel."),
        },
        "rules": {
            "combat": {
                "tick_minutes": {"value": 60, "source": "Official game manual: one attack action per hour."},
                "size_factors": {
                    "value": {
                        "Infantry": [{"distance": 0, "factor": 1.0}, {"distance": 5, "factor": 0.3},
                                     {"distance": 15, "factor": 0.1}, {"distance": 40, "factor": 0.0}],
                        "Artillery": [{"distance": 0, "factor": 1.0}, {"distance": 50, "factor": 0.0}],
                        "Tank": [{"distance": 0, "factor": 1.0}, {"distance": 5, "factor": 0.6},
                                 {"distance": 10, "factor": 0.3}, {"distance": 25, "factor": 0.0}],
                        "Railgun": [{"distance": 0, "factor": 1.0}, {"distance": 50, "factor": 0.0}],
                        "Battleship": [{"distance": 0, "factor": 1.0}, {"distance": 50, "factor": 0.0}],
                        "Submarine": [{"distance": 0, "factor": 1.0}, {"distance": 50, "factor": 0.0}],
                        "Balloon": [{"distance": 0, "factor": 1.0}, {"distance": 50, "factor": 0.0}],
                    },
                    "source": "https://forum.supremacy1914.com/index.php?article%2F17-size-factors%2F",
                },
                "morale": {"value": {"damage_scales_linearly": True, "floor_percent": 55},
                           "source": "Official game manual (combat resolution section)."},
                "terrain_strength": {"value": {"air_on_land_percent": 10, "infantry_on_sea_percent": 17},
                                     "source": "Official game manual (combat resolution section)."},
                "simultaneous_attack": {"value": True,
                                        "source": "Official game manual: both armies attack at the same time."},
            },
            "size_factors_note": {
                "units": {"value": "additional units in a stack contribute less damage at each distance band",
                          "source": "Official game manual / forum article"},
            },
        },
        "units": [],
        "buildings": [],
    }


def main() -> None:
    (DATA / "cow_rules.json").write_text(json.dumps(build_cow(), indent=1), encoding="utf-8")
    (DATA / "s1914_rules.json").write_text(json.dumps(build_s1914(), indent=1), encoding="utf-8")
    cow = json.loads((DATA / "cow_rules.json").read_text(encoding="utf-8"))
    print(f"cow_rules.json: {len(cow['units'])} unit rows, {len(cow['buildings'])} buildings")
    print("s1914_rules.json written (partial ruleset, no unit values)")


if __name__ == "__main__":
    main()
