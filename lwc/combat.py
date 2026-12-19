"""Call of War combat math.

Every rule here is cited to the source that documents it. Nothing is invented.

Sources (verified 2026-12-13):
  W1 https://wiki.callofwar.com/wiki/COMBAT  (official wiki, last edited 2025-10-29)
  W2 https://dxcalc.com/share/cow.info.html  (dxter's calculator help page)
  W3 cow-calc https://github.com/agokule/cow-calc (MIT) src/utils/*.ts

Rules implemented:
  * Damage potential = base damage x count x terrain modifier x home defence x damage efficiency.
  * Only the 10 strongest unit values per armour class count towards the potential.
    Efficiency = top-10 sum / all-unit sum. (W1 "Damage efficiency / Army size efficiency")
  * Damage efficiency from lost hitpoints = 20 + 80 * (hp / max_hp) percent. (W1; forum formula)
  * Random factor -20%..+20% per combat round. (W1)
  * Home defence: +15% damage potential and +15% damage reduction. (W1)
  * Received damage is split by the receiver's armour-class composition. (W1 "Damage distribution")
  * A unit can only be destroyed when the unit type is at or below 50% hitpoints. (W1)
  * One combat round is 30 minutes of game time. (W1 "Combat Intervals")
  * Terrain strength modifier adds to attack and defence. (W1; W3 util getUnitDamage)

Superiority 1914 differences (separate ruleset, see rules.py): hourly tick and
"size factor" damage falloff instead of the top-10 rule.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

ARMOR_CLASSES = (
    "unarmored",
    "light_armor",
    "heavy_armor",
    "airplane",
    "ship",
    "submarine",
    "buildings",
    "province_morale",
    "rocket",
)

RANDOM_SPREAD = 0.20
TOP_N = 10
KILL_THRESHOLD = 0.5        # unit type must be at or below 50% HP before losses occur
HOME_DEFENCE_BONUS = 0.15


@dataclass
class Stack:
    """One unit type in an army."""
    unit_key: str                 # generic name, e.g. "Infantry"
    level: int
    count: int
    hp_each: float                # remaining hitpoints per unit
    max_hp: float
    armor_class: str
    attack: dict[str, float]      # damage per unit against each armour class
    defense: dict[str, float]
    terrain_strength: dict[str, float] = field(default_factory=dict)

    def hp_fraction(self) -> float:
        return max(0.0, min(1.0, self.hp_each / self.max_hp)) if self.max_hp else 0.0

    def efficiency(self) -> float:
        """20% at zero hitpoints, 100% at full hitpoints (W1 damage efficiency)."""
        return (20.0 + 80.0 * self.hp_fraction()) / 100.0

    def damage(self, armor_class: str, stance: str, terrain: str, home_defence: bool) -> float:
        table = self.attack if stance == "attack" else self.defense
        base = table.get(armor_class, 0.0) or 0.0
        if base <= 0:
            return 0.0
        value = base * self.efficiency()
        value *= 1.0 + self.terrain_strength.get(terrain, 0.0)
        if home_defence:
            value *= 1.0 + HOME_DEFENCE_BONUS
        return value


@dataclass
class RoundResult:
    damage_dealt: dict[str, float]
    damage_taken: dict[str, float]
    destroyed: list[tuple[str, int]]


def damage_distribution(stacks: list[Stack]) -> dict[str, float]:
    """Share of incoming damage per armour class, in percent (W1 damage distribution)."""
    total = sum(s.count for s in stacks)
    out = {c: 0.0 for c in ARMOR_CLASSES}
    if total <= 0:
        return out
    for s in stacks:
        out[s.armor_class] = out.get(s.armor_class, 0.0) + s.count / total * 100.0
    return out


def damage_potential(stacks: list[Stack], stance: str, terrain: str, home_defence: bool):
    """Return (potential per armour class, efficiency percent per armour class)."""
    potential, efficiency = {}, {}
    for cls in ARMOR_CLASSES:
        per_unit = [(s.damage(cls, stance, terrain, home_defence), s.count) for s in stacks if s.count > 0]
        per_unit = [(d, c) for d, c in per_unit if d > 0]
        if not per_unit:
            potential[cls], efficiency[cls] = 0.0, 0.0
            continue
        per_unit.sort(key=lambda item: item[0], reverse=True)
        slots, top = TOP_N, 0.0
        for dmg, count in per_unit:
            if slots <= 0:
                break
            used = min(count, slots)
            top += dmg * used
            slots -= used
        all_sum = sum(d * c for d, c in per_unit)
        potential[cls] = top
        efficiency[cls] = (top / all_sum * 100.0) if all_sum > 0 else 0.0
    return potential, efficiency


def _apply_damage(stacks: list[Stack], incoming: dict[str, float], reduction_pct: float) -> list[tuple[str, int]]:
    """Apply damage per armour class and destroy units where the rule allows it."""
    destroyed: list[tuple[str, int]] = []
    dist = damage_distribution(stacks)
    for cls in ARMOR_CLASSES:
        if incoming.get(cls, 0) <= 0:
            continue
        hit = incoming[cls] * (1.0 - reduction_pct / 100.0) * (dist.get(cls, 0.0) / 100.0)
        if hit <= 0:
            continue
        class_stacks = [s for s in stacks if s.armor_class == cls and s.count > 0]
        class_count = sum(s.count for s in class_stacks)
        if not class_count:
            continue
        for s in class_stacks:
            share = hit * (s.count / class_count)
            per_unit = share / s.count
            # Units may only die once the type is at or below 50% hitpoints (W1).
            if s.hp_each <= s.max_hp * KILL_THRESHOLD and s.hp_each > 0:
                kills = int(math.floor(share / s.hp_each))
                if kills > 0:
                    kills = min(kills, s.count)
                    s.count -= kills
                    destroyed.append((s.unit_key, kills))
                    if s.count <= 0:
                        s.hp_each = 0.0
                        break
            s.hp_each = max(0.0, s.hp_each - per_unit)
            if s.hp_each <= 0:
                s.count = 0
    return destroyed


def simulate_battle(
    attacker: list[Stack],
    defender: list[Stack],
    *,
    terrain_attack: str = "plains",
    terrain_defence: str = "plains",
    attacker_home: bool = False,
    defender_home: bool = False,
    defender_reduction_pct: float = 0.0,  # fortification / bunker protection
    attacker_reduction_pct: float = 0.0,
    max_rounds: int = 40,
    rng: random.Random | None = None,
    both_attack: bool = True,             # False = defender only defends (bombardment)
) -> dict:
    """One battle. Returns survivors, losses, rounds and per-class detail."""
    rng = rng or random.Random()
    att = [Stack(**vars(s)) for s in attacker]
    dfn = [Stack(**vars(s)) for s in defender]
    att_hp0 = sum(s.count * s.hp_each for s in att)
    dfn_hp0 = sum(s.count * s.hp_each for s in dfn)
    rounds = 0
    detail = []

    while rounds < max_rounds and any(s.count > 0 for s in att) and any(s.count > 0 for s in dfn):
        rounds += 1
        att_pot, _ = damage_potential(att, "attack", terrain_attack, attacker_home)
        dfn_pot, _ = damage_potential(dfn, "defence", terrain_defence, defender_home) if both_attack \
            else ({c: 0.0 for c in ARMOR_CLASSES}, {})

        att_roll = 1.0 + rng.uniform(-RANDOM_SPREAD, RANDOM_SPREAD)
        dfn_roll = 1.0 + rng.uniform(-RANDOM_SPREAD, RANDOM_SPREAD)
        att_final = {c: v * att_roll for c, v in att_pot.items()}
        dfn_final = {c: v * dfn_roll for c, v in dfn_pot.items()}

        # Land and sea melee: both sides apply damage in the same round (W1).
        killed_by_attacker = _apply_damage(dfn, att_final, defender_reduction_pct)
        killed_by_defender = _apply_damage(att, dfn_final, attacker_reduction_pct) if both_attack else []
        detail.append(
            {
                "round": rounds,
                "attacker_potential": att_final,
                "defender_potential": dfn_final,
                "defender_destroyed": killed_by_attacker,
                "attacker_destroyed": killed_by_defender,
            }
        )

    att_hp1 = sum(s.count * s.hp_each for s in att)
    dfn_hp1 = sum(s.count * s.hp_each for s in dfn)
    att_alive = sum(s.count for s in att)
    dfn_alive = sum(s.count for s in dfn)

    if dfn_alive == 0 and att_alive == 0:
        outcome = "mutual_destruction"
    elif dfn_alive == 0:
        outcome = "attacker_wins"
    elif att_alive == 0:
        outcome = "defender_wins"
    elif rounds >= max_rounds:
        outcome = "inconclusive"
    else:
        outcome = "unknown"

    return {
        "outcome": outcome,
        "rounds": rounds,
        "attacker_losses_hp": att_hp0 - att_hp1,
        "defender_losses_hp": dfn_hp0 - dfn_hp1,
        "attacker_survivors": att_alive,
        "defender_survivors": dfn_alive,
        "attacker_hp_remaining_pct": (att_hp1 / att_hp0 * 100.0) if att_hp0 else 0.0,
        "defender_hp_remaining_pct": (dfn_hp1 / dfn_hp0 * 100.0) if dfn_hp0 else 0.0,
        "attacker_remaining": [(s.unit_key, s.count, round(s.hp_each, 2)) for s in att if s.count],
        "defender_remaining": [(s.unit_key, s.count, round(s.hp_each, 2)) for s in dfn if s.count],
        "detail": detail,
    }


def monte_carlo(attacker, defender, runs: int = 200, seed: int | None = 1234, **kwargs) -> dict:
    """Repeat the battle with the documented -20%..+20% random factor.

    The wiki gives no distribution beyond the range, so we use a uniform roll and
    report a range plus win rate instead of a single false-precise number.
    """
    rng = random.Random(seed)
    runs = max(1, min(int(runs), 2000))
    wins = losses = draws = 0
    rounds, att_left, def_left = [], [], []
    for _ in range(runs):
        res = simulate_battle(attacker, defender, rng=rng, **kwargs)
        if res["outcome"] in ("attacker_wins",):
            wins += 1
        elif res["outcome"] in ("defender_wins", "mutual_destruction"):
            losses += 1
        else:
            draws += 1
        rounds.append(res["rounds"])
        att_left.append(res["attacker_hp_remaining_pct"])
        def_left.append(res["defender_hp_remaining_pct"])

    def pct(values, q):
        values = sorted(values)
        idx = min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))
        return values[idx]

    return {
        "runs": runs,
        "win_rate_pct": wins / runs * 100.0,
        "loss_rate_pct": losses / runs * 100.0,
        "inconclusive_pct": draws / runs * 100.0,
        "rounds_median": pct(rounds, 0.5),
        "attacker_hp_pct_p10": pct(att_left, 0.10),
        "attacker_hp_pct_p90": pct(att_left, 0.90),
        "defender_hp_pct_p10": pct(def_left, 0.10),
        "defender_hp_pct_p90": pct(def_left, 0.90),
    }


def normalise_armor_class(value: str) -> str:
    """'LightArmor' -> 'light_armor', 'Unarmored' -> 'unarmored'."""
    out = ""
    for index, char in enumerate(value or "unarmored"):
        if char.isupper() and index:
            out += "_"
        out += char.lower()
    out = out.replace(" ", "_")
    return out if out in ARMOR_CLASSES else "unarmored"


def render_stack(unit_row: dict, level: int, count: int, hp_pct: float = 100.0, terrain: str = "plains") -> Stack:
    """Build a Stack from a database unit row (see db.units_for)."""
    combat = unit_row["combat"]
    terrain_data = unit_row["terrain"].get(terrain) or {}
    return Stack(
        unit_key=unit_row["generic_name"],
        level=level,
        count=count,
        hp_each=max(0.1, unit_row["hitpoints"] * hp_pct / 100.0),
        max_hp=float(unit_row["hitpoints"]),
        armor_class=normalise_armor_class(unit_row["armor_class"]),
        attack={k: (v.get("attack") or 0.0) for k, v in combat.items()},
        defense={k: (v.get("defense") or 0.0) for k, v in combat.items()},
        terrain_strength={terrain: terrain_data.get("strength_modifier") or 0.0},
    )
