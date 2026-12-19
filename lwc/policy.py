"""Learned decision policy for the Training Academy.

The policy is a linear action-value model trained from simulator experience:
epsilon-greedy self-play episodes on isolated training seeds, Q-learning updates
with an experience replay buffer stored in `academy.db`, and a held-out
validation gate before a new version becomes active.

Training seeds (500000+), validation seeds (600000+) and independent supervisor
evaluation seeds are disjoint. The supervisor baseline stays the fixed balanced
policy. No network, no model download and no game input are used.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timezone

from . import academy_sim, training

POLICY_VERSION = "academy-policy-1.0"
MAX_REPLAY_ROWS = 600
ALPHA = 0.12
GAMMA = 0.92
MIN_VALIDATION_GAIN = 0.05

SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_model (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    version INTEGER NOT NULL,
    strategy TEXT NOT NULL DEFAULT 'learned',
    weights_json TEXT NOT NULL,
    validation_score REAL NOT NULL,
    validation_objective REAL NOT NULL,
    training_seeds_json TEXT,
    experience_count INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 0,
    algorithm TEXT NOT NULL DEFAULT 'linear_q_learning_replay',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_experience (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    seed INTEGER,
    turn INTEGER,
    features_json TEXT NOT NULL,
    reward REAL NOT NULL,
    next_features_json TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_training_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    difficulty TEXT,
    generations INTEGER,
    episodes INTEGER,
    steps INTEGER,
    replay_updates INTEGER,
    seeds_json TEXT,
    validation_seeds_json TEXT,
    validation_before REAL,
    validation_after REAL,
    active_version INTEGER,
    promoted INTEGER NOT NULL DEFAULT 0,
    duration_s REAL,
    meta_json TEXT,
    created_at TEXT NOT NULL
);
"""

_READY: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def init() -> None:
    training.init_academy()
    key = str(training.paths.academy_db_path())
    if key in _READY:
        return
    with training.academy_conn() as conn:
        conn.executescript(SCHEMA)
    _READY.add(key)


def _meta_get(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (json.JSONDecodeError, TypeError):
        return row["value"]


def _meta_set(conn, key: str, value) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, default=str)))


def _scenario_index(scenario: str) -> int:
    keys = [key for key, _label in academy_sim.SCENARIO_CATEGORIES]
    return keys.index(scenario) if scenario in keys else len(keys)


def training_seed_base(scenario: str) -> int:
    """Seed range for training experience; disjoint from baseline and eval seeds."""
    return 500000 + _scenario_index(scenario) * 1000


def validation_seeds(scenario: str, count: int = 5) -> list[int]:
    base = 600000 + _scenario_index(scenario) * 1000
    return [base + index * 7 for index in range(max(1, int(count)))]


def _next_training_seed(owner_id: int, scenario: str, offset: int) -> int:
    init()
    with training.academy_conn() as conn:
        counter = int(_meta_get(conn, f"policy_seed:{owner_id}:{scenario}", 0) or 0) + 1
        _meta_set(conn, f"policy_seed:{owner_id}:{scenario}", counter)
    return training_seed_base(scenario) + (counter * 13 + offset) % 900


def active_model(owner_id: int, scenario: str) -> dict | None:
    init()
    with training.academy_conn() as conn:
        row = conn.execute(
            "SELECT * FROM policy_model WHERE owner_id = ? AND scenario = ? AND active = 1 "
            "ORDER BY version DESC LIMIT 1", (int(owner_id), scenario)).fetchone()
    return _model_dict(row) if row else None


def active_weights(owner_id: int, scenario: str) -> list[float] | None:
    model = active_model(owner_id, scenario)
    if not model:
        return None
    weights = model.get("weights") or []
    return [float(value) for value in weights] if weights else None


def _model_dict(row) -> dict:
    data = dict(row)
    data["weights"] = json.loads(data.pop("weights_json") or "[]")
    data["training_seeds"] = json.loads(data.pop("training_seeds_json") or "[]")
    return data


def model_history(owner_id: int, scenario: str | None = None) -> list[dict]:
    init()
    with training.academy_conn() as conn:
        if scenario:
            rows = conn.execute(
                "SELECT * FROM policy_model WHERE owner_id = ? AND scenario = ? "
                "ORDER BY id DESC", (int(owner_id), scenario)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM policy_model WHERE owner_id = ? ORDER BY id DESC",
                (int(owner_id),)).fetchall()
    return [_model_dict(row) for row in rows]


def _fresh_state(scenario: str, difficulty: str, seed: int) -> dict:
    if scenario == academy_sim.LONG_TERM_SCENARIO:
        return academy_sim.long_term_state(seed, difficulty)
    return academy_sim.new_state(scenario, difficulty, seed)


def _argmax(candidates: list[dict], state: dict, weights) -> tuple[dict, list[float]]:
    best_action = candidates[0]
    best_features = academy_sim.action_features(state, best_action)
    best_score = academy_sim._dot(weights, best_features)
    for action in candidates[1:]:
        features = academy_sim.action_features(state, action)
        score = academy_sim._dot(weights, features)
        if score > best_score + 1e-12:
            best_score = score
            best_action = action
            best_features = features
    return best_action, best_features


def _transition_reward(actual: dict, mistakes: list) -> float:
    return round(0.5 * float(actual.get("score_delta") or 0.0)
                 + 0.8 * float(actual.get("objective_delta") or 0.0)
                 - 2.0 * len(mistakes or []), 4)


def run_episode(scenario: str, difficulty: str, seed: int, weights,
                turns: int = 12, epsilon: float = 0.0, rng: random.Random | None = None,
                collect: bool = False) -> dict:
    """Run one deterministic practice episode with the learned policy."""
    state = _fresh_state(scenario, difficulty, int(seed))
    max_turns = int(state.get("max_turns", academy_sim.DEFAULT_TURNS))
    limit = max(1, min(int(turns or min(max_turns, 12)), max_turns))
    transitions: list[dict] = []
    mistakes: list[str] = []
    actions: list[dict] = []
    steps = 0
    while steps < limit and int(state.get("turn", 0)) < max_turns:
        candidates = academy_sim.candidate_actions(state)
        action, features = _argmax(candidates, state, weights)
        if epsilon > 0.0 and rng is not None and rng.random() < epsilon:
            picked = rng.choice(candidates)
            action = picked
            features = academy_sim.action_features(state, action)
        result = academy_sim.step(state, action, difficulty)
        previous_turn = int(state.get("turn", 0))
        state = result["state"]
        actual = result["actual"]
        step_mistakes = list(result.get("mistakes") or [])
        mistakes.extend(step_mistakes)
        reward = _transition_reward(actual, step_mistakes)
        steps += 1
        actions.append({"turn": previous_turn + 1, "action": action.get("kind"),
                        "target": action.get("target"), "reward": reward})
        if collect:
            done = (int(state.get("turn", 0)) >= max_turns) or (steps >= limit)
            next_candidates = [] if done else academy_sim.candidate_actions(state)
            next_features = [academy_sim.action_features(state, item)
                             for item in next_candidates] if not done else []
            transitions.append({
                "seed": int(seed), "turn": int(state.get("turn", 0)),
                "features": features, "reward": reward,
                "next_features": next_features, "done": bool(done),
            })
    evaluation = academy_sim.evaluate_exercise(state)
    return {
        "scenario": scenario, "difficulty": difficulty, "seed": int(seed),
        "turns": int(state.get("turn", 0)), "steps": steps,
        "score": float(evaluation.get("score") or 0.0),
        "objective_progress": float(evaluation.get("objective_progress") or 0.0),
        "status": evaluation.get("status"),
        "mistakes": mistakes, "actions": actions,
        "total_reward": round(sum(item["reward"] for item in actions), 4),
        "transitions": transitions,
    }


def evaluate_policy(weights, scenario: str, difficulty: str = "normal",
                    seeds: list[int] | None = None, turns: int = 12) -> dict:
    """Average held-out performance of a policy weight vector."""
    seeds = list(seeds or validation_seeds(scenario))
    rows = [run_episode(scenario, difficulty, seed, weights, turns=turns) for seed in seeds]
    count = max(1, len(rows))
    return {
        "scenario": scenario, "difficulty": difficulty, "seeds": seeds,
        "episodes": len(rows),
        "score": round(sum(row["score"] for row in rows) / count, 2),
        "objective_progress": round(sum(row["objective_progress"] for row in rows) / count, 2),
        "total_reward": round(sum(row["total_reward"] for row in rows) / count, 3),
        "mistake_count": sum(len(row["mistakes"]) for row in rows),
    }


def _q_update(weights: list[float], phi: list[float], reward: float,
              next_features: list[list[float]], done: bool) -> None:
    current = academy_sim._dot(weights, phi)
    if done or not next_features:
        target = reward
    else:
        future = max(academy_sim._dot(weights, features) for features in next_features)
        target = reward + GAMMA * future
    error = max(-10.0, min(10.0, target - current))
    step = ALPHA * error
    limit = min(len(weights), len(phi))
    for index in range(limit):
        value = phi[index]
        if value:
            weights[index] += step * value


def _store_replay(owner_id: int, scenario: str, transitions: list[dict]) -> None:
    if not transitions:
        return
    stamp = _now()
    with training.academy_conn() as conn:
        conn.executemany(
            "INSERT INTO policy_experience (owner_id, scenario, seed, turn, features_json, "
            "reward, next_features_json, done, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            [(int(owner_id), scenario, int(item["seed"]), int(item["turn"]),
              json.dumps([round(float(x), 5) for x in item["features"]]),
              round(float(item["reward"]), 4),
              json.dumps([[round(float(x), 5) for x in features]
                          for features in item["next_features"]]),
              1 if item["done"] else 0, stamp)
             for item in transitions])
        stale = conn.execute(
            "SELECT id FROM policy_experience WHERE owner_id = ? AND scenario = ? "
            "ORDER BY id DESC LIMIT -1 OFFSET ?",
            (int(owner_id), scenario, MAX_REPLAY_ROWS)).fetchall()
        if stale:
            conn.executemany("DELETE FROM policy_experience WHERE id = ?",
                             [(row["id"],) for row in stale])


def _load_replay(owner_id: int, scenario: str, limit: int = MAX_REPLAY_ROWS) -> list[dict]:
    init()
    with training.academy_conn() as conn:
        rows = conn.execute(
            "SELECT features_json, reward, next_features_json, done FROM policy_experience "
            "WHERE owner_id = ? AND scenario = ? ORDER BY id DESC LIMIT ?",
            (int(owner_id), scenario, int(limit))).fetchall()
    result = []
    for row in rows:
        result.append({
            "features": json.loads(row["features_json"]),
            "reward": float(row["reward"] or 0.0),
            "next_features": json.loads(row["next_features_json"] or "[]"),
            "done": bool(row["done"]),
        })
    return result


def train_scenario(owner_id: int, scenario: str, difficulty: str = "normal",
                   generations: int = 6, episodes: int = 4, replay_updates: int = 120,
                   validation_episodes: int = 5, turns: int = 12,
                   seed: int | None = None, promote: bool = True) -> dict:
    """Train or refine the policy for one scenario from experience.

    Uses fresh training seeds, experience replay from `policy_experience` and a
    fixed held-out validation seed set. A new model version becomes active only
    when its validation score beats the current active model.
    """
    init()
    import time
    started = time.perf_counter()
    owner_id = int(owner_id)
    if scenario not in academy_sim.SCENARIOS:
        raise ValueError(f"Unknown scenario {scenario}")
    difficulty = difficulty if difficulty in academy_sim.DIFFICULTIES else "normal"
    generations = max(1, min(60, int(generations)))
    episodes = max(1, min(20, int(episodes)))
    replay_updates = max(0, min(2000, int(replay_updates)))
    validation_episodes = max(1, min(20, int(validation_episodes)))
    turns = max(1, min(academy_sim.LONG_TERM_TURNS, int(turns or 12)))
    rng = random.Random(f"{owner_id}:{scenario}:{difficulty}:{seed}:{POLICY_VERSION}")

    existing = active_model(owner_id, scenario)
    if existing and existing.get("weights"):
        weights = [float(value) for value in existing["weights"]]
        version = int(existing["version"])
    else:
        weights = [0.0] * academy_sim.feature_count()
        version = 0
    while len(weights) < academy_sim.feature_count():
        weights.append(0.0)
    weights = weights[:academy_sim.feature_count()]
    validation = validation_seeds(scenario, validation_episodes)
    before = evaluate_policy(weights, scenario, difficulty, validation, turns)
    best_weights = list(weights)
    best_validation = before
    training_seeds: list[int] = []
    total_steps = 0
    total_replay = 0

    for generation in range(generations):
        epsilon = max(0.06, 0.45 * (1.0 - generation / max(1, generations)))
        new_transitions: list[dict] = []
        for episode_index in range(episodes):
            episode_seed = _next_training_seed(owner_id, scenario,
                                               generation * 100 + episode_index)
            training_seeds.append(episode_seed)
            result = run_episode(scenario, difficulty, episode_seed, weights,
                                 turns=turns, epsilon=epsilon, rng=rng, collect=True)
            for transition in result["transitions"]:
                _q_update(weights, transition["features"], transition["reward"],
                          transition["next_features"], transition["done"])
            new_transitions.extend(result["transitions"])
            total_steps += result["steps"]
        _store_replay(owner_id, scenario, new_transitions)
        # Experience replay: revisit stored transitions from earlier and current episodes.
        replay_rows = _load_replay(owner_id, scenario)
        if replay_rows and replay_updates:
            for _ in range(replay_updates):
                item = replay_rows[rng.randrange(len(replay_rows))]
                _q_update(weights, item["features"], item["reward"],
                          item["next_features"], item["done"])
                total_replay += 1
        evaluation = evaluate_policy(weights, scenario, difficulty, validation, turns)
        if evaluation["score"] > best_validation["score"] + 1e-6:
            best_validation = evaluation
            best_weights = list(weights)

    improved = best_validation["score"] > before["score"] + MIN_VALIDATION_GAIN
    promoted = False
    active_version = version
    if promote and (improved or existing is None):
        new_version = version + 1
        with training.academy_conn() as conn:
            conn.execute("UPDATE policy_model SET active = 0 WHERE owner_id = ? AND scenario = ?",
                         (owner_id, scenario))
            conn.execute(
                "INSERT INTO policy_model (owner_id, scenario, version, strategy, weights_json, "
                "validation_score, validation_objective, training_seeds_json, experience_count, "
                "active, algorithm, created_at) VALUES (?,?,?,?,?,?,?,?,?,1,?,?)",
                (owner_id, scenario, new_version, academy_sim.LEARNED_STRATEGY,
                 json.dumps([round(float(value), 6) for value in best_weights]),
                 round(best_validation["score"], 2),
                 round(best_validation["objective_progress"], 2),
                 json.dumps(training_seeds[-60:]), len(training_seeds),
                 "linear_q_learning_replay", _now()))
        active_version = new_version
        promoted = True
    duration = round(max(0.0001, time.perf_counter() - started), 4)
    summary = {
        "owner_id": owner_id, "scenario": scenario, "difficulty": difficulty,
        "generations": generations, "episodes": episodes, "steps": total_steps,
        "replay_updates": total_replay, "training_seeds": training_seeds,
        "validation_seeds": validation,
        "validation_before": before, "validation_after": best_validation,
        "improved": bool(improved), "promoted": promoted,
        "active_version": active_version, "duration_s": duration,
        "algorithm": "linear_q_learning_replay", "policy_version": POLICY_VERSION,
    }
    with training.academy_conn() as conn:
        conn.execute(
            "INSERT INTO policy_training_run (owner_id, scenario, difficulty, generations, "
            "episodes, steps, replay_updates, seeds_json, validation_seeds_json, "
            "validation_before, validation_after, active_version, promoted, duration_s, "
            "meta_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (owner_id, scenario, difficulty, generations, episodes, total_steps, total_replay,
             json.dumps(training_seeds[-60:]), json.dumps(validation),
             round(before["score"], 2), round(best_validation["score"], 2), active_version,
             1 if promoted else 0, duration, json.dumps(summary, default=str), _now()))
    return summary
