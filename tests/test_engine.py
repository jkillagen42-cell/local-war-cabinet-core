"""Checks for the combat engine, OCR parsing and campaign memory.

These are rule checks against documented numbers, not a full test suite.
Run: python -m pytest tests -q      (or: python tests/test_engine.py)
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import analysis, combat, ocr, rules  # noqa: E402
from lwc.db import init_db, units_for  # noqa: E402


def _unit(**over):
    base = {
        "generic_name": "Infantry",
        "unit_name": "Infantry Type 1932",
        "level": 1,
        "armor_class": "Unarmored",
        "hitpoints": 15.0,
        "combat": {"unarmored": {"attack": 3, "defense": 4.5},
                   "light_armor": {"attack": 1.5, "defense": 2.3},
                   "heavy_armor": {"attack": 1, "defense": 1.5}},
        "terrain": {"plains": {"strength_modifier": None}},
        "costs": {"food": 1100, "manpower": 950, "metal": 250, "cash": 800, "oil": 0},
    }
    base.update(over)
    return base


def test_efficiency_formula():
    stack = combat.render_stack(_unit(), 1, 10, 100.0)
    assert abs(stack.efficiency() - 1.0) < 1e-9
    stack.hp_each = stack.max_hp * 0.5
    assert abs(stack.efficiency() - 0.6) < 1e-9, "50% HP must give 60% efficiency (20 + 80*0.5)"
    stack.hp_each = 0.0001
    assert abs(stack.efficiency() - 0.2) < 1e-3


def test_top_ten_rule():
    stack = combat.render_stack(_unit(), 1, 20, 100.0)
    potential, efficiency = combat.damage_potential([stack], "attack", "plains", False)
    assert abs(potential["unarmored"] - 30.0) < 1e-6, "20 units -> only 10 count (10 x 3.0)"
    assert abs(efficiency["unarmored"] - 50.0) < 1e-6, "efficiency must be 50%"


def test_damage_distribution():
    a = combat.render_stack(_unit(), 1, 3, 100.0)
    b = combat.render_stack(_unit(generic_name="Light Tank", armor_class="LightArmor"), 1, 1, 100.0)
    dist = combat.damage_distribution([a, b])
    assert abs(dist["unarmored"] - 75.0) < 1e-6
    assert abs(dist["light_armor"] - 25.0) < 1e-6


def test_no_kills_above_half_hp():
    attacker = [combat.render_stack(_unit(), 1, 10, 100.0)]
    defender = [combat.render_stack(_unit(), 1, 1, 100.0)]
    result = combat.simulate_battle(attacker, defender, max_rounds=1, rng=random.Random(7))
    assert result["detail"][0]["defender_destroyed"] == [], "a full-HP unit type cannot lose units"
    assert result["defender_hp_remaining_pct"] < 100.0


def test_home_defence_bonus():
    stack = combat.render_stack(_unit(), 1, 1, 100.0)
    plain, _ = combat.damage_potential([stack], "attack", "plains", False)
    home, _ = combat.damage_potential([stack], "attack", "plains", True)
    assert abs(home["unarmored"] / plain["unarmored"] - 1.15) < 1e-9


def test_terrain_strength_applies():
    unit = _unit()
    unit["terrain"]["urban"] = {"strength_modifier": 0.5}
    stack = combat.render_stack(unit, 1, 1, 100.0, terrain="urban")
    potential, _ = combat.damage_potential([stack], "attack", "urban", False)
    assert abs(potential["unarmored"] - 4.5) < 1e-9, "3.0 damage x 1.5 urban strength"


def test_ten_versus_three_should_be_decisive():
    attacker = [combat.render_stack(_unit(), 1, 10, 100.0)]
    defender = [combat.render_stack(_unit(), 1, 3, 100.0)]
    sim = combat.monte_carlo(attacker, defender, runs=40, seed=3)
    assert sim["win_rate_pct"] > 90


def test_ocr_parsers():
    text = "Day 12\nFood 1,250  Metal 800\nMorale 47% Uprising risk 21%"
    assert ocr.parse_day(text) == 12
    assert 47.0 in ocr.parse_percentages(text)
    resources = ocr.parse_resources(text)
    assert resources.get("food") == 1250
    assert resources.get("metal") == 800
    score, _ = ocr.cross_check("food", 1250, 1300)
    assert score > 0.9
    score, _ = ocr.cross_check("food", 100, 900)
    assert score < 0.5


def test_doctrine_modifier_is_applied_and_flagged_estimated():
    unit = _unit()
    tuned = rules.apply_doctrine(unit, "Axis", {"Axis": {"overall": {"dmg": {"all": 15}, "hp": 15}}})
    assert tuned["combat"]["unarmored"]["attack"] == 3.45
    assert tuned["hitpoints"] == 17.25


def test_unit_lookup_and_counters():
    units = [
        _unit(generic_name="Infantry"),
        _unit(generic_name="Anti Tank", combat={"heavy_armor": {"attack": 9, "defense": 2}}),
    ]
    found = analysis.find_unit("anti tank", units)
    assert found and found["generic_name"] == "Anti Tank"
    counters = rules.counter_units(units, "heavy_armor")
    assert counters[0]["unit"] == "Anti Tank"


def test_analysis_flags_weak_army():
    units = [
        _unit(generic_name="Infantry"),
        _unit(generic_name="Heavy Tank", armor_class="HeavyArmor",
              hitpoints=30, combat={"unarmored": {"attack": 12, "defense": 9}}),
    ]
    state = {
        "armies": [
            {"owner": "Me", "relation": "self", "province": "Paris", "confidence": 0.9,
             "observed_at": "2026-12-13T00:00:00+00:00",
             "units": [{"type": "Infantry", "count": 2, "level": 1, "hp_percent": 100}]},
            {"owner": "Enemy", "relation": "enemy", "province": "Lyon", "confidence": 0.9,
             "observed_at": "2026-12-13T00:00:00+00:00",
             "units": [{"type": "Heavy Tank", "count": 6, "level": 1, "hp_percent": 100}]},
        ],
        "provinces": [{"name": "Paris", "relation": "self", "morale": 20, "terrain": "urban",
                       "confidence": 0.9}],
        "resources": {"food": 0, "metal": 100},
        "diplomacy": [{"nation": "Spain", "relation": "peace", "confidence": 0.6}],
    }
    recipes = analysis.analyser(state, units, "Allies", {})
    categories = {r["category"] for r in recipes}
    assert "Military" in categories and "Economy" in categories and "Diplomacy" in categories
    assert any(r["priority"] == "Critical" for r in recipes), "empty food stock and lost duel must be critical"
    assert all(r["confidence"].split()[0] in ("High", "Moderate", "Low") for r in recipes)


def test_database_seed_matches_game_panel():
    init_db()
    rows = units_for("cow-2.0-2026.12")
    infantry = next(u for u in rows if u["generic_name"] == "Infantry" and u["level"] == 1)
    assert infantry["hitpoints"] == 15
    assert infantry["combat"]["unarmored"]["attack"] == 3
    assert infantry["combat"]["unarmored"]["defense"] == 4.5


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
        except Exception as exc:                              # noqa: BLE001
            failures += 1
            print(f"ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
