"""Matched held-out benchmark: learned policy vs fixed policies.

Trains the linear action-value policy (`lwc/policy.py`) from simulator
experience in isolated temporary data, in several experience rounds, and
measures each scenario on held-out test seeds that are never used for training,
validation or the independent supervisor baseline/evaluation.

Seed ranges are disjoint:
  training   500000 + scenario*1000 + ...
  validation 600000 + scenario*1000 + ...
  baseline   700000 + scenario*1000
  test       800000 + scenario*1000 + ...
  supervisor unseen eval 1000000000 + ...

Usage:
    python scripts/learning_benchmark.py --output docs/learning_benchmark.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _episode_eval(scenario: str, difficulty: str, seed: int, strategy: str,
                  turns: int = 12) -> dict:
    from lwc import academy_sim
    if scenario == academy_sim.LONG_TERM_SCENARIO:
        state = academy_sim.long_term_state(seed, difficulty)
    else:
        state = academy_sim.new_state(scenario, difficulty, seed)
    max_turns = int(state.get("max_turns", academy_sim.DEFAULT_TURNS))
    limit = max(1, min(int(turns), max_turns))
    for _ in range(limit):
        if int(state.get("turn", 0)) >= max_turns:
            break
        action, _reasoning, _alts = academy_sim.strategy_action(state, strategy)
        state = academy_sim.step(state, action, difficulty)["state"]
    evaluation = academy_sim.evaluate_exercise(state)
    return {"score": float(evaluation["score"]),
            "objective_progress": float(evaluation["objective_progress"])}


def _average_fixed(scenario: str, difficulty: str, strategy: str,
                   seeds: list[int], turns: int) -> dict:
    rows = [_episode_eval(scenario, difficulty, seed, strategy, turns) for seed in seeds]
    count = max(1, len(rows))
    return {"score": round(sum(row["score"] for row in rows) / count, 2),
            "objective_progress": round(sum(row["objective_progress"] for row in rows) / count, 2)}


def run_benchmark(rounds: int = 4, generations_per_round: int = 3,
                  episodes_per_round: int = 4, replay_updates: int = 80,
                  validation_episodes: int = 3, turns: int = 12,
                  difficulty: str = "normal") -> dict:
    folder = Path(tempfile.mkdtemp(prefix="lwc_learning_benchmark_"))
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    from lwc import academy_sim, autonomous, policy, supervisor, training

    training.init_academy()
    campaign = autonomous.ensure_long_term_campaign()
    owner = int(campaign["id"])
    scenarios = [key for key, _label in academy_sim.SCENARIO_CATEGORIES]
    started = time.perf_counter()
    scenario_rows = []
    verdicts: dict[str, int] = {}
    total_improved = 0
    total_beats_best_fixed = 0
    for index, scenario in enumerate(scenarios):
        test_seeds = [800000 + index * 1000 + 1 + step * 11 for step in range(5)]
        zero = policy.evaluate_policy([0.0] * academy_sim.feature_count(), scenario,
                                      difficulty, test_seeds, turns)
        fixed = {name: _average_fixed(scenario, difficulty, name, test_seeds, turns)
                 for name in academy_sim.STRATEGY_NAMES}
        rounds_out = []
        for round_index in range(int(rounds)):
            train = policy.train_scenario(
                owner, scenario, difficulty,
                generations=int(generations_per_round),
                episodes=int(episodes_per_round),
                replay_updates=int(replay_updates),
                validation_episodes=int(validation_episodes),
                turns=turns)
            weights = policy.active_weights(owner, scenario)
            held_out = policy.evaluate_policy(weights, scenario, difficulty,
                                              test_seeds, turns)
            rounds_out.append({
                "round": round_index + 1,
                "validation_before": train["validation_before"]["score"],
                "validation_after": train["validation_after"]["score"],
                "train_score": round(train["validation_after"]["score"], 2),
                "held_out_score": held_out["score"],
                "held_out_objective": held_out["objective_progress"],
                "promoted": train["promoted"],
                "active_version": train["active_version"],
                "steps": train["steps"],
                "replay_updates": train["replay_updates"],
                "duration_s": train["duration_s"],
            })
        final = rounds_out[-1]["held_out_score"]
        best_fixed_name = max(fixed, key=lambda name: fixed[name]["score"])
        best_fixed_score = fixed[best_fixed_name]["score"]
        beats_best_fixed = final >= best_fixed_score
        improved = rounds_out[-1]["held_out_score"] > rounds_out[0]["held_out_score"]
        total_improved += 1 if improved else 0
        total_beats_best_fixed += 1 if beats_best_fixed else 0
        # Independent supervisor check: balanced baseline + two unseen seeds.
        supervisor.ensure_baseline(owner, scenario, difficulty, turns=turns)
        for _ in range(2):
            eval_seed = autonomous._next_seed(owner)
            supervisor.run_unseen_evaluation(owner, scenario, eval_seed,
                                             strategy=academy_sim.LEARNED_STRATEGY,
                                             difficulty=difficulty, turns=turns)
        assessment = supervisor.assess_agent(owner, scenario=scenario,
                                             strategy=academy_sim.LEARNED_STRATEGY,
                                             difficulty=difficulty)
        verdicts[assessment["verdict"]] = verdicts.get(assessment["verdict"], 0) + 1
        scenario_rows.append({
            "scenario": scenario,
            "title": academy_sim.SCENARIOS[scenario]["title"],
            "test_seeds": test_seeds,
            "untrained_score": zero["score"],
            "untrained_objective": zero["objective_progress"],
            "balanced_baseline_score": fixed["balanced"]["score"],
            "fixed_policies": fixed,
            "best_fixed_policy": best_fixed_name,
            "best_fixed_score": best_fixed_score,
            "learned_final_score": final,
            "learned_final_objective": rounds_out[-1]["held_out_objective"],
            "learned_beats_balanced": final > fixed["balanced"]["score"],
            "learned_beats_or_matches_best_fixed": beats_best_fixed,
            "improved_between_rounds": improved,
            "experience_rounds": rounds_out,
            "supervisor_verdict": assessment["verdict"],
            "supervisor_score_delta": assessment.get("score_delta"),
            "supervisor_objective_delta": assessment.get("objective_delta"),
            "supervisor_blockers": assessment.get("blockers"),
            "model_version": (policy.active_model(owner, scenario) or {}).get("version"),
        })
    elapsed = round(time.perf_counter() - started, 2)
    db_size_bytes = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    replay_rows = 0
    with training.academy_conn() as conn:
        replay_rows = int(conn.execute(
            "SELECT COUNT(*) AS c FROM policy_experience").fetchone()["c"])
        model_rows = int(conn.execute(
            "SELECT COUNT(*) AS c FROM policy_model").fetchone()["c"])
    learned_avg = round(sum(row["learned_final_score"] for row in scenario_rows)
                        / max(1, len(scenario_rows)), 2)
    balanced_avg = round(sum(row["balanced_baseline_score"] for row in scenario_rows)
                         / max(1, len(scenario_rows)), 2)
    best_fixed_avg = round(sum(row["best_fixed_score"] for row in scenario_rows)
                           / max(1, len(scenario_rows)), 2)
    report = {
        "benchmark": "learned_policy_matched_held_out",
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "local_only": True,
        "network_used": False,
        "temporary_data_used": True,
        "algorithm": {
            "name": "linear_q_learning_with_experience_replay",
            "policy_file": "lwc/policy.py",
            "feature_count": academy_sim.feature_count(),
            "alpha": policy.ALPHA,
            "gamma": policy.GAMMA,
            "training_seed_range": "500000-599999 (isolated)",
            "validation_seed_range": "600000-699999 (isolated)",
            "test_seed_range": "800000-899999 (held out, never trained or selected on)",
            "supervisor_baseline_range": "700000+ (fixed balanced policy)",
        },
        "config": {"rounds": rounds, "generations_per_round": generations_per_round,
                   "episodes_per_round": episodes_per_round,
                   "replay_updates": replay_updates,
                   "validation_episodes": validation_episodes,
                   "turns": turns, "difficulty": difficulty},
        "summary": {
            "scenarios": len(scenario_rows),
            "learned_average_score": learned_avg,
            "balanced_baseline_average_score": balanced_avg,
            "best_fixed_oracle_average_score": best_fixed_avg,
            "learned_beats_balanced_count": sum(1 for row in scenario_rows
                                                if row["learned_beats_balanced"]),
            "learned_beats_best_fixed_count": total_beats_best_fixed,
            "improved_between_rounds_count": total_improved,
            "supervisor_verdicts": verdicts,
            "genuine_improving_count": verdicts.get("genuinely_improving", 0),
            "model_versions_created": model_rows,
            "replay_rows_retained": replay_rows,
            "elapsed_seconds": elapsed,
            "data_bytes": db_size_bytes,
        },
        "scenarios": scenario_rows,
    }
    return report



def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--generations", type=int, default=3)
    parser.add_argument("--episodes", type=int, default=4)
    parser.add_argument("--replay-updates", type=int, default=80)
    parser.add_argument("--validation-episodes", type=int, default=3)
    parser.add_argument("--turns", type=int, default=12)
    parser.add_argument("--output", default="docs/learning_benchmark.json")
    args = parser.parse_args()
    report = run_benchmark(rounds=args.rounds, generations_per_round=args.generations,
                           episodes_per_round=args.episodes,
                           replay_updates=args.replay_updates,
                           validation_episodes=args.validation_episodes,
                           turns=args.turns)
    target = Path(args.output)
    if not target.is_absolute():
        target = ROOT / target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    summary = report["summary"]
    print(json.dumps(summary, indent=2))
    for row in report["scenarios"]:
        curve = " -> ".join(str(item["held_out_score"]) for item in row["experience_rounds"])
        print(f"{row['scenario']:<32} learned={row['learned_final_score']:<6} "
              f"balanced={row['balanced_baseline_score']:<6} "
              f"best_fixed={row['best_fixed_score']:<6} ({row['best_fixed_policy']}) "
              f"curve=[{curve}] supervisor={row['supervisor_verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
