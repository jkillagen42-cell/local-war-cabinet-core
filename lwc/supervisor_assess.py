"""Independent supervisor assessment.

Measures whether the training agent genuinely improves. It keeps its own
baseline, unseen evaluation and observation records in academy.db, checks
strategy consistency, economic sustainability, objective completion, repeated
mistakes, overconfidence and knowledge quality, and challenges unsupported
claims. It never grades the agent's own statement as proof.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from . import academy_sim, evidence_library, knowledge, learning, training

CERTAINTY_RE = re.compile(
    r"\b(definitely|guaranteed|guarantee|no risk|will win|cannot lose|impossible to lose|"
    r"always wins?|enemy is weak|sure victory|100%)\b", re.I)
EVIDENCE_RE = re.compile(
    r"\b(observed|report|visible|scout|scouted|intel|intelligence|confirmed|evidence|"
    r"practice state|state shows|recorded|from the panel)\b", re.I)

IMPROVEMENT_SCORE_DELTA = 3.0
IMPROVEMENT_OBJECTIVE_DELTA = 5.0
MIN_UNSEEN_EVALUATIONS = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS supervisor_observation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    campaign_id INTEGER,
    source TEXT NOT NULL,
    scenario TEXT NOT NULL,
    difficulty TEXT,
    seed INTEGER,
    strategy TEXT,
    score REAL,
    objective_progress REAL,
    status TEXT,
    mistakes_json TEXT,
    details_json TEXT,
    ref_key TEXT UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS supervisor_baseline (
    owner_id INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    difficulty TEXT NOT NULL,
    baseline_score REAL,
    baseline_objective REAL,
    baseline_status TEXT,
    baseline_seed INTEGER,
    baseline_strategy TEXT,
    baseline_turns INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, scenario, difficulty)
);
CREATE TABLE IF NOT EXISTS supervisor_evaluation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    difficulty TEXT,
    seed INTEGER NOT NULL,
    strategy TEXT,
    turns INTEGER,
    score REAL,
    objective_progress REAL,
    status TEXT,
    mistakes_json TEXT,
    details_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (owner_id, scenario, difficulty, seed, strategy)
);
CREATE TABLE IF NOT EXISTS supervisor_assessment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    genuine_improvement INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sup_obs_owner ON supervisor_observation (owner_id, scenario);
CREATE INDEX IF NOT EXISTS idx_sup_eval_owner ON supervisor_evaluation (owner_id, scenario);
"""
_TABLES_READY: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (json.JSONDecodeError, TypeError):
        return default


def _init() -> None:
    training.init_academy()
    from . import paths
    key = str(paths.academy_db_path())
    if key in _TABLES_READY:
        return
    with training.academy_conn() as conn:
        conn.executescript(SCHEMA)
    _TABLES_READY.add(key)


def _obs_dict(row) -> dict:
    data = dict(row)
    data["mistakes"] = _loads(data.get("mistakes_json"), [])
    data["details"] = _loads(data.get("details_json"), {})
    return data


def _evaluation_dict(row) -> dict:
    data = dict(row)
    data["mistakes"] = _loads(data.get("mistakes_json"), [])
    data["details"] = _loads(data.get("details_json"), {})
    return data


def _baseline_dict(row) -> dict | None:
    return dict(row) if row else None


def observations(owner_id: int, scenario: str | None = None, limit: int = 200) -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        if scenario:
            rows = conn.execute(
                "SELECT * FROM supervisor_observation WHERE owner_id = ? AND scenario = ? "
                "ORDER BY id ASC LIMIT ?", (int(owner_id), scenario, int(limit))).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM supervisor_observation WHERE owner_id = ? ORDER BY id ASC LIMIT ?",
                (int(owner_id), int(limit))).fetchall()
    return [_obs_dict(row) for row in rows]


def evaluation_history(owner_id: int, scenario: str | None = None,
                       limit: int = 200) -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        if scenario:
            rows = conn.execute(
                "SELECT * FROM supervisor_evaluation WHERE owner_id = ? AND scenario = ? "
                "ORDER BY id ASC LIMIT ?", (int(owner_id), scenario, int(limit))).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM supervisor_evaluation WHERE owner_id = ? ORDER BY id ASC LIMIT ?",
                (int(owner_id), int(limit))).fetchall()
    return [_evaluation_dict(row) for row in rows]


def baselines(owner_id: int | None = None) -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        if owner_id is None:
            rows = conn.execute("SELECT * FROM supervisor_baseline ORDER BY owner_id, scenario").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM supervisor_baseline WHERE owner_id = ? ORDER BY scenario",
                (int(owner_id),)).fetchall()
    return [dict(row) for row in rows]


def baseline_for(owner_id: int, scenario: str, difficulty: str = "normal") -> dict | None:
    _init()
    with training.academy_conn() as conn:
        row = conn.execute(
            "SELECT * FROM supervisor_baseline WHERE owner_id = ? AND scenario = ? AND difficulty = ?",
            (int(owner_id), scenario, difficulty)).fetchone()
    return _baseline_dict(row)


def _ensure_baseline_locked(conn, obs: dict) -> None:
    existing = conn.execute(
        "SELECT 1 FROM supervisor_baseline WHERE owner_id = ? AND scenario = ? AND difficulty = ?",
        (obs["owner_id"], obs["scenario"], obs.get("difficulty") or "normal")).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO supervisor_baseline (owner_id, scenario, difficulty, baseline_score, "
            "baseline_objective, baseline_status, baseline_seed, baseline_strategy, baseline_turns, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (obs["owner_id"], obs["scenario"], obs.get("difficulty") or "normal",
             obs.get("score"), obs.get("objective_progress"), obs.get("status"),
             obs.get("seed"), obs.get("strategy"),
             int((obs.get("details") or {}).get("turns") or 0), _now()))


def record_observation(owner_id: int, scenario: str, score: float, objective_progress: float,
                       status: str = "observed", difficulty: str = "normal",
                       seed: int | None = None, strategy: str | None = "balanced",
                       source: str = "training", ref_key: str | None = None,
                       mistakes: list | None = None, details: dict | None = None,
                       campaign_id: int | None = None) -> dict:
    """Store one independently measured observation. Baseline is the first one."""
    _init()
    stamp = _now()
    difficulty = difficulty or "normal"
    payload_details = dict(details or {})
    with training.academy_conn() as conn:
        if ref_key:
            existing = conn.execute("SELECT * FROM supervisor_observation WHERE ref_key = ?",
                                    (ref_key,)).fetchone()
            if existing is not None:
                return _obs_dict(existing)
        cur = conn.execute(
            "INSERT INTO supervisor_observation (owner_id, campaign_id, source, scenario, difficulty, "
            "seed, strategy, score, objective_progress, status, mistakes_json, details_json, "
            "ref_key, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(owner_id), campaign_id, source, scenario, difficulty, seed, strategy,
             round(float(score or 0.0), 2), round(float(objective_progress or 0.0), 2),
             status, json.dumps(list(mistakes or [])), json.dumps(payload_details, default=str),
             ref_key, stamp))
        obs_id = int(cur.lastrowid)
        obs = _obs_dict(conn.execute("SELECT * FROM supervisor_observation WHERE id = ?",
                                     (obs_id,)).fetchone())
        _ensure_baseline_locked(conn, obs)
    return obs


def record_campaign_result(campaign_id: int, owner_id: int | None = None) -> dict | None:
    """Record the latest exercise result of one training campaign as an observation."""
    _init()
    try:
        state = training.load_state(campaign_id)
    except Exception:                         # noqa: BLE001
        return None
    results = learning.exercise_results(campaign_id, limit=1)
    if results:
        result = results[0]
        result_id = result["id"]
    else:
        result = learning.record_exercise_result(campaign_id)
        result_id = result.get("result_id") or 0
    rows = learning.decisions(campaign_id, limit=12)
    mistakes = []
    overconfident = 0
    certainty_claims = 0
    expected_miss = 0
    for row in rows:
        mistakes.extend(str(item) for item in row.get("mistakes") or [])
        expected = row.get("expected") or {}
        actual = row.get("actual") or {}
        if float(expected.get("objective_delta") or 0) > 0 and float(actual.get("objective_delta") or 0) < 0:
            overconfident += 1
        reasoning = str(row.get("reasoning") or "")
        if CERTAINTY_RE.search(reasoning) and not EVIDENCE_RE.search(reasoning):
            certainty_claims += 1
        if row.get("outcome_status") == "failure" and float(actual.get("objective_delta") or 0) < 0:
            expected_miss += 1
    strategy = "balanced"
    recent_runs = training.runs(campaign_id, limit=1)
    if recent_runs:
        summary = _loads(recent_runs[0].get("summary_json"), {})
        strategy = summary.get("strategy") or "balanced"
    objective = float(academy_sim.objective_progress(state))
    details = {
        "turns": int(result.get("turns") or state.get("turn") or 0),
        "turns_target": int(result.get("turns_target") or state.get("max_turns") or 0),
        "economy_strength": academy_sim.economy_strength(state),
        "military_strength": academy_sim.military_strength(state),
        "resources": {key: state.get("resources", {}).get(key) for key in
                      ("food", "goods", "metal", "oil", "rare", "money")},
        "readiness": state.get("readiness"),
        "owned_provinces": len([p for p in state.get("provinces", []) if p.get("owner") == "player"]),
        "overconfident_count": overconfident,
        "certainty_claims": certainty_claims,
        "expected_miss_count": expected_miss,
        "decision_count": len(rows),
        "scenario": state.get("scenario"),
    }
    owner = int(owner_id) if owner_id is not None else int(campaign_id)
    ref = f"campaign:{campaign_id}:result:{result_id}"
    return record_observation(
        owner, state.get("scenario", "unknown"), float(result.get("score") or 0.0),
        objective, result.get("status") or "observed", difficulty=state.get("difficulty", "normal"),
        seed=state.get("seed"), strategy=strategy, source="training", ref_key=ref,
        mistakes=mistakes, details=details, campaign_id=int(campaign_id))


def _run_fresh(scenario: str, difficulty: str, seed: int, strategy: str, turns: int | None,
               weights=None) -> dict:
    if scenario == academy_sim.LONG_TERM_SCENARIO:
        state = academy_sim.long_term_state(seed, difficulty)
    else:
        state = academy_sim.new_state(scenario, difficulty, seed)
    max_turns = int(state.get("max_turns", academy_sim.DEFAULT_TURNS))
    limit = max(1, min(int(turns or min(max_turns, 12)), max_turns))
    mistakes = []
    decisions = []
    for _ in range(limit):
        if int(state.get("turn", 0)) >= max_turns:
            break
        action, reasoning, _alts = academy_sim.strategy_action(state, strategy, weights=weights)
        result = academy_sim.step(state, action, difficulty)
        state = result["state"]
        mistakes.extend(result["mistakes"])
        decisions.append({"turn": state["turn"], "action": action.get("kind"),
                          "target": action.get("target"), "mistakes": list(result["mistakes"]),
                          "score_delta": result["actual"].get("score_delta"),
                          "objective_delta": result["actual"].get("objective_delta")})
    evaluation = academy_sim.evaluate_exercise(state)
    allowed = strategy in academy_sim.STRATEGY_NAMES or (
        strategy == academy_sim.LEARNED_STRATEGY and bool(weights))
    return {
        "scenario": scenario, "difficulty": difficulty, "seed": int(seed),
        "strategy": strategy if allowed else "balanced",
        "turns": int(state.get("turn", 0)), "max_turns": max_turns,
        "score": float(evaluation["score"]), "objective_progress": float(evaluation["objective_progress"]),
        "status": ("evaluated" if int(state.get("turn", 0)) < max_turns else evaluation["status"]),
        "mistakes": mistakes, "decisions": decisions,
        "economy_strength": academy_sim.economy_strength(state),
        "military_strength": academy_sim.military_strength(state),
        "resources": {key: state.get("resources", {}).get(key) for key in
                      ("food", "goods", "metal", "oil", "rare", "money")},
        "owned_provinces": len([p for p in state.get("provinces", []) if p.get("owner") == "player"]),
        "simulation_version": academy_sim.SIM_VERSION, "ruleset_id": state.get("ruleset_id"),
        "incomplete_mechanics": list((state.get("mechanics") or {}).get("incomplete") or []),
    }


def ensure_baseline(owner_id: int, scenario: str, difficulty: str = "normal",
                    strategy: str = "balanced", seed: int | None = None,
                    turns: int | None = None) -> dict:
    """Create the independent baseline on a fresh unseen seed using the starting policy."""
    _init()
    if scenario not in academy_sim.SCENARIOS:
        raise ValueError(f"Unknown scenario {scenario}")
    difficulty = difficulty if difficulty in academy_sim.DIFFICULTIES else "normal"
    existing = baseline_for(owner_id, scenario, difficulty)
    if existing:
        return existing
    if seed is None:
        keys = [key for key, _label in academy_sim.SCENARIO_CATEGORIES]
        seed = 700000 + (keys.index(scenario) if scenario in keys else 99) * 1000
    result = _run_fresh(scenario, difficulty, int(seed), strategy, turns)
    details = {"turns": result["turns"], "economy_strength": result["economy_strength"],
               "military_strength": result["military_strength"], "resources": result["resources"],
               "owned_provinces": result["owned_provinces"], "incomplete_mechanics":
               result["incomplete_mechanics"]}
    ref = f"baseline:{owner_id}:{scenario}:{difficulty}"
    with training.academy_conn() as conn:
        observation = conn.execute(
            "INSERT OR IGNORE INTO supervisor_observation (owner_id, campaign_id, source, scenario, "
            "difficulty, seed, strategy, score, objective_progress, status, mistakes_json, "
            "details_json, ref_key, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(owner_id), None, "baseline", scenario, difficulty, int(seed), result["strategy"],
             result["score"], result["objective_progress"], result["status"],
             json.dumps(result["mistakes"]), json.dumps(details, default=str), ref, _now()))
        if observation.lastrowid:
            obs = _obs_dict(conn.execute("SELECT * FROM supervisor_observation WHERE ref_key = ?",
                                         (ref,)).fetchone())
        else:
            obs = _obs_dict(conn.execute("SELECT * FROM supervisor_observation WHERE ref_key = ?",
                                         (ref,)).fetchone())
        _ensure_baseline_locked(conn, obs)
    baseline = baseline_for(owner_id, scenario, difficulty)
    return baseline or {}


def run_unseen_evaluation(owner_id: int, scenario: str, seed: int,
                          strategy: str = "balanced", difficulty: str = "normal",
                          turns: int | None = None) -> dict:
    """Run one fresh, previously unseen evaluation seed and store it independently."""
    _init()
    if scenario not in academy_sim.SCENARIOS:
        raise ValueError(f"Unknown scenario {scenario}")
    difficulty = difficulty if difficulty in academy_sim.DIFFICULTIES else "normal"
    weights = None
    policy_version = None
    if strategy == academy_sim.LEARNED_STRATEGY:
        try:
            from . import policy
            model = policy.active_model(owner_id, scenario)
            if model and model.get("weights"):
                weights = [float(value) for value in model["weights"]]
                policy_version = model.get("version")
            else:
                strategy = "balanced"
        except Exception:                     # noqa: BLE001 - fall back to the fixed baseline
            strategy = "balanced"
    elif strategy not in academy_sim.STRATEGY_NAMES:
        strategy = "balanced"
    seed = int(seed)
    with training.academy_conn() as conn:
        used = conn.execute(
            "SELECT 1 FROM supervisor_evaluation WHERE owner_id = ? AND scenario = ? AND seed = ? "
            "UNION ALL SELECT 1 FROM supervisor_baseline WHERE owner_id = ? AND scenario = ? "
            "AND baseline_seed = ? LIMIT 1",
            (int(owner_id), scenario, seed, int(owner_id), scenario, seed)).fetchone()
    if used is not None:
        raise ValueError("A previously seen seed cannot be used as a new unseen evaluation.")
    # Make sure a baseline exists before the first evaluation, using the starting policy.
    if baseline_for(owner_id, scenario, difficulty) is None:
        ensure_baseline(owner_id, scenario, difficulty, strategy="balanced", turns=turns)
    result = _run_fresh(scenario, difficulty, seed, strategy, turns, weights=weights)
    details = {"turns": result["turns"], "economy_strength": result["economy_strength"],
               "military_strength": result["military_strength"], "resources": result["resources"],
               "owned_provinces": result["owned_provinces"],
               "incomplete_mechanics": result["incomplete_mechanics"],
               "policy_version": policy_version,
               "decisions": result["decisions"]}
    stamp = _now()
    with training.academy_conn() as conn:
        cur = conn.execute(
            "INSERT INTO supervisor_evaluation (owner_id, scenario, difficulty, seed, strategy, "
            "turns, score, objective_progress, status, mistakes_json, details_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(owner_id), scenario, difficulty, seed, result["strategy"], result["turns"],
             result["score"], result["objective_progress"], result["status"],
             json.dumps(result["mistakes"]), json.dumps(details, default=str), stamp))
        eval_id = int(cur.lastrowid)
        evaluation = _evaluation_dict(conn.execute(
            "SELECT * FROM supervisor_evaluation WHERE id = ?", (eval_id,)).fetchone())
    record_observation(
        owner_id, scenario, result["score"], result["objective_progress"], result["status"],
        difficulty=difficulty, seed=seed, strategy=result["strategy"], source="unseen_eval",
        ref_key=f"eval:{owner_id}:{scenario}:{difficulty}:{seed}:{result['strategy']}",
        mistakes=result["mistakes"], details=details)
    evaluation["unseen"] = True
    evaluation["baseline"] = baseline_for(owner_id, scenario, difficulty)
    return evaluation


def _repeated_mistakes(obs_rows: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for obs in obs_rows[-8:]:
        for item in obs.get("mistakes") or []:
            counts[str(item)] = counts.get(str(item), 0) + 1
    return {key: value for key, value in counts.items() if value >= 2}


def _overconfidence(exercise_campaign_id: int | None, obs_rows: list[dict]) -> dict:
    over = 0
    certainty = 0
    total = 0
    if exercise_campaign_id is not None:
        rows = learning.decisions(int(exercise_campaign_id), limit=40)
        total = len(rows)
        for row in rows:
            expected = row.get("expected") or {}
            actual = row.get("actual") or {}
            if (float(expected.get("objective_delta") or 0) > 0
                    and float(actual.get("objective_delta") or 0) < 0):
                over += 1
            reasoning = str(row.get("reasoning") or "")
            if CERTAINTY_RE.search(reasoning) and not EVIDENCE_RE.search(reasoning):
                certainty += 1
    if total == 0 and obs_rows:
        for obs in obs_rows[-5:]:
            details = obs.get("details") or {}
            over += int(details.get("overconfident_count") or 0)
            certainty += int(details.get("certainty_claims") or 0)
            total += int(details.get("decision_count") or 0)
    return {"decisions": total, "overconfident": over, "certainty_without_evidence": certainty,
            "flagged": (over >= 2 or certainty >= 2)}


def _knowledge_quality() -> dict:
    items = learning.knowledge_items()
    lessons = learning.lessons()
    trusted = [item for item in items
               if item.get("status") == "promoted" and item.get("active")
               and item.get("category") == "validated_strategic_lessons"]
    awaiting = [item for item in items if item.get("status") == "pending_validation"]
    bad_promoted = []
    for item in trusted:
        if (not item.get("source_refs") or int(item.get("evidence_count") or 0) < learning.MIN_EVIDENCE
                or float(item.get("confidence") or 0.0) < learning.MIN_CONFIDENCE):
            bad_promoted.append(item["id"])
    practice_mechanics = []
    for item in items:
        if item.get("category") != "confirmed_game_mechanics":
            continue
        text = f"{item.get('title')} {item.get('content')}".lower()
        refs = item.get("source_refs") or []
        if ("practice-only" in text or "practice only" in text or "simulator value" in text
                or any(isinstance(ref, dict) and (ref.get("practice_only") is True
                                                  or "simulat" in str(ref.get("source") or "").lower())
                       for ref in refs)):
            practice_mechanics.append(item["id"])
    challenged = [item for item in lessons if item.get("status") == "challenged"]
    weak_lessons = [item for item in lessons
                    if float(item.get("confidence") or 0.0) < learning.MIN_CONFIDENCE]
    score = 100.0
    score -= len(bad_promoted) * 30.0
    score -= len(practice_mechanics) * 40.0
    score -= len(challenged) * 5.0
    score -= len(weak_lessons) * 3.0
    score = round(max(0.0, min(100.0, score)), 1)
    return {
        "items": len(items), "trusted": len(trusted), "awaiting_validation": len(awaiting),
        "lessons": len(lessons), "challenged_lessons": len(challenged),
        "weak_lessons": len(weak_lessons), "bad_promoted_ids": bad_promoted,
        "practice_value_mechanics": practice_mechanics, "quality_score": score,
        "ok": not bad_promoted and not practice_mechanics,
        "note": ("Only validated strategic lessons with source references, evidence and confidence "
                 "enter trusted knowledge. Practice-only simulation values must not become confirmed "
                 "game mechanics."),
    }


def _strategy_consistency(obs_rows: list[dict], scenario: str) -> dict:
    relevant = [obs for obs in obs_rows if obs.get("scenario") == scenario
                and obs.get("strategy")]
    recent = relevant[-8:]
    names = [str(obs.get("strategy")) for obs in recent]
    if not names:
        return {"consistent": True, "count": 0, "distinct": 0, "dominant_share": None,
                "strategies": [], "note": "No strategy history yet."}
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    dominant = max(counts.values()) / len(names)
    consistent = len(counts) <= 2 and dominant >= 0.5
    return {"consistent": consistent, "count": len(names), "distinct": len(counts),
            "dominant_share": round(dominant, 2), "strategies": names,
            "counts": counts,
            "note": ("Strategy choice is stable for the same scenario." if consistent
                     else "Strategy keeps changing for the same scenario; improvement may be noise.")}


def _economic(state: dict | None, obs_rows: list[dict]) -> dict:
    if state is not None:
        resources = state.get("resources") or {}
        economy = academy_sim.economy_strength(state)
        food = float(resources.get("food", 0) or 0)
        metal = float(resources.get("metal", 0) or 0)
        source = "current state"
    elif obs_rows:
        details = obs_rows[-1].get("details") or {}
        resources = details.get("resources") or {}
        economy = details.get("economy_strength")
        food = float(resources.get("food", 0) or 0)
        metal = float(resources.get("metal", 0) or 0)
        source = "latest observation"
    else:
        return {"sustainable": False, "known": False, "economy_strength": None,
                "food": None, "metal": None, "source": "none",
                "note": "No economic data is available yet."}
    sustainable = (food >= 0 and metal >= 0
                   and (economy is None or float(economy) >= 10.0))
    return {"sustainable": sustainable, "known": True, "economy_strength": economy,
            "food": round(food, 1), "metal": round(metal, 1), "source": source,
            "note": ("Food and metal reserves are positive and the economy is not collapsing."
                     if sustainable else "Reserves or economy strength are weak.")}


def _finding(kind, severity, title, detail, evidence=None) -> dict:
    return {"kind": kind, "severity": severity, "title": title, "detail": detail,
            "evidence": evidence or {}}


def assess_agent(owner_id: int, exercise_campaign_id: int | None = None,
                 scenario: str | None = None, state: dict | None = None,
                 strategy: str | None = None, difficulty: str | None = None) -> dict:
    """Independent judgement: is the training agent genuinely improving?"""
    _init()
    owner_id = int(owner_id)
    if exercise_campaign_id is not None:
        record_campaign_result(int(exercise_campaign_id), owner_id=owner_id)
    obs_rows = observations(owner_id)
    eval_rows = evaluation_history(owner_id)
    baseline_rows = baselines(owner_id)
    target = scenario
    if not target:
        if eval_rows:
            target = eval_rows[-1]["scenario"]
        elif obs_rows:
            target = obs_rows[-1]["scenario"]
        elif baseline_rows:
            target = baseline_rows[0]["scenario"]
        else:
            target = "economic_development"
    target_diff = difficulty or (eval_rows[-1].get("difficulty") if eval_rows else None) \
        or (obs_rows[-1].get("difficulty") if obs_rows else "normal")
    baseline = baseline_for(owner_id, target, target_diff) or baseline_for(owner_id, target, "normal")
    if baseline and target_diff != baseline.get("difficulty"):
        target_diff = baseline.get("difficulty") or target_diff
    scenario_evals = [row for row in eval_rows
                      if row.get("scenario") == target and row.get("difficulty") == target_diff]
    distinct_seeds = sorted({int(row["seed"]) for row in scenario_evals})
    recent_evals = scenario_evals[-2:]
    current_score = round(sum(float(row["score"] or 0.0) for row in recent_evals) / len(recent_evals), 2) \
        if recent_evals else None
    current_objective = round(sum(float(row["objective_progress"] or 0.0) for row in recent_evals)
                              / len(recent_evals), 2) if recent_evals else None
    score_delta = round(current_score - float(baseline["baseline_score"] or 0.0), 2) \
        if baseline and current_score is not None else None
    objective_delta = round(current_objective - float(baseline["baseline_objective"] or 0.0), 2) \
        if baseline and current_objective is not None else None
    scenario_all = [obs for obs in obs_rows if obs.get("scenario") == target]
    # Matched evaluation: compare only the same scenario at the same difficulty.
    # Mixing difficulties or scenarios makes a score change meaningless.
    scenario_obs = [obs for obs in scenario_all
                    if (obs.get("difficulty") or "normal") == target_diff]
    recent_obs = scenario_obs[-5:]
    early_scores = [float(obs["score"] or 0.0) for obs in scenario_obs[:max(1, len(scenario_obs) // 2)]]
    late_scores = [float(obs["score"] or 0.0) for obs in scenario_obs[max(1, len(scenario_obs) // 2):]]
    history = {
        "observations": len(obs_rows), "scenario_observations": len(scenario_obs),
        "scenario_observations_all_difficulties": len(scenario_all),
        "matched_scenario": target, "matched_difficulty": target_diff,
        "consistent_difficulty": True,
        "distinct_seeds": distinct_seeds, "unseen_evaluations": len(scenario_evals),
        "baseline_score": baseline.get("baseline_score") if baseline else None,
        "baseline_objective": baseline.get("baseline_objective") if baseline else None,
        "baseline_strategy": baseline.get("baseline_strategy") if baseline else None,
        "current_score": current_score, "current_objective": current_objective,
        "score_delta": score_delta, "objective_delta": objective_delta,
        "early_average": round(sum(early_scores) / len(early_scores), 2) if early_scores else None,
        "late_average": round(sum(late_scores) / len(late_scores), 2) if late_scores else None,
        "recent_observations": [{"source": obs.get("source"), "seed": obs.get("seed"),
                                 "strategy": obs.get("strategy"), "score": obs.get("score"),
                                 "objective": obs.get("objective_progress")}
                                for obs in recent_obs[-4:]],
    }
    mistake_source = list(scenario_obs or obs_rows)
    if exercise_campaign_id is not None:
        seen_ids = {item.get("id") for item in mistake_source}
        for obs in obs_rows:
            if obs.get("campaign_id") == int(exercise_campaign_id) and obs.get("id") not in seen_ids:
                mistake_source.append(obs)
    repeated = _repeated_mistakes(mistake_source)
    overconfidence = _overconfidence(exercise_campaign_id, scenario_obs or obs_rows)
    knowledge_quality = _knowledge_quality()
    consistency = _strategy_consistency(obs_rows, target)
    economics = _economic(state, scenario_obs or obs_rows)
    objective_latest = recent_obs[-1].get("objective_progress") if recent_obs else current_objective
    objective_completion = {
        "latest": objective_latest,
        "average_current": current_objective,
        "baseline": baseline.get("baseline_objective") if baseline else None,
        "delta": objective_delta,
        "status": ("passed" if objective_latest is not None and float(objective_latest) >= 65
                   else "partial" if objective_latest is not None and float(objective_latest) >= 40
                   else "poor" if objective_latest is not None else "unknown"),
        "note": "Objective completion is compared with the independent baseline.",
    }
    try:
        recognition = evidence_library.recognition_review()
    except Exception as exc:                  # noqa: BLE001
        recognition = {"total": 0, "unverified_ocr": 0, "weaknesses": [], "error": str(exc)}

    findings = []
    challenges = []
    blockers = []
    # Baseline and historical comparison.
    if baseline is None:
        findings.append(_finding("baseline", "Low", "No baseline exists yet",
                                 "Run an independent baseline evaluation before judging improvement.", {}))
    else:
        findings.append(_finding(
            "baseline", "Info", "Independent baseline performance is recorded",
            f"Scenario {target} ({target_diff}): baseline score {baseline['baseline_score']}, "
            f"objective {baseline['baseline_objective']}% with strategy "
            f"{baseline.get('baseline_strategy')}.", baseline))
    if len(distinct_seeds) < MIN_UNSEEN_EVALUATIONS:
        findings.append(_finding(
            "unseen_evaluation", "Medium", "Not enough previously unseen evaluation seeds",
            f"Need at least {MIN_UNSEEN_EVALUATIONS} distinct unseen evaluation seeds; "
            f"found {len(distinct_seeds)}. Repetition on one seed is not proof of improvement.",
            {"distinct_seeds": distinct_seeds}))
        challenges.append({"topic": "unseen_evaluation", "verdict": "unproven",
                           "question": ("Two different unseen seeds are required before claiming "
                                        "genuine improvement. Has the strategy been tested on them?"),
                           "evidence": {"distinct_seeds": distinct_seeds}})
    else:
        findings.append(_finding(
            "unseen_evaluation", "Info", "Previously unseen evaluation seeds were tested",
            f"Tested {len(distinct_seeds)} distinct unseen seeds for {target}: "
            f"{distinct_seeds[-5:]}.", {"distinct_seeds": distinct_seeds}))
    # Repeated mistakes.
    if repeated:
        blockers.append("repeated_mistakes")
        findings.append(_finding("repeated_mistakes", "High", "Repeated mistakes remain",
                                 "Mistakes that repeat: " + ", ".join(
                                     f"{key} ({count})" for key, count in repeated.items()), repeated))
        challenges.append({"topic": "repeated_mistakes", "verdict": "challenged",
                           "question": "The same mistake repeats. Does the agent really improve?",
                           "evidence": repeated})
    else:
        findings.append(_finding("repeated_mistakes", "Info", "No repeated mistake in recent observations",
                                 "No mistake key appears twice in the recent window.", {}))
    # Overconfidence.
    if overconfidence["flagged"]:
        blockers.append("overconfidence")
        findings.append(_finding(
            "overconfidence", "High", "Overconfidence or unsupported certainty detected",
            f"{overconfidence['overconfident']} positive expectation(s) missed and "
            f"{overconfidence['certainty_without_evidence']} certainty claim(s) had no visible evidence.",
            overconfidence))
        challenges.append({"topic": "overconfidence", "verdict": "challenged",
                           "question": "Expectations missed and certainty was claimed without evidence. "
                                       "Is the confidence justified?",
                           "evidence": overconfidence})
    else:
        findings.append(_finding("overconfidence", "Info", "Overconfidence check passed",
                                 "No repeated expectation miss or unsupported certainty was found.",
                                 overconfidence))
    # Knowledge quality.
    if not knowledge_quality["ok"]:
        blockers.append("knowledge_quality")
        findings.append(_finding(
            "knowledge_quality", "High", "Knowledge quality gate failed",
            f"Unsupported promoted lessons: {knowledge_quality['bad_promoted_ids']}; "
            f"practice-only values labelled as mechanics: {knowledge_quality['practice_value_mechanics']}.",
            knowledge_quality))
        challenges.append({"topic": "knowledge_quality", "verdict": "challenged",
                           "question": "Weak or practice-only knowledge cannot support trusted advice. "
                                       "How will it be corrected or rolled back?",
                           "evidence": knowledge_quality})
    else:
        findings.append(_finding("knowledge_quality", "Info", "Knowledge quality check passed",
                                 f"Quality score {knowledge_quality['quality_score']}; "
                                 f"{knowledge_quality['trusted']} trusted lesson(s), "
                                 f"{knowledge_quality['awaiting_validation']} awaiting validation.",
                                 knowledge_quality))
    # Strategy consistency.
    if not consistency["consistent"]:
        blockers.append("strategy_inconsistency")
        findings.append(_finding("strategy_consistency", "Medium", "Strategy choices are inconsistent",
                                 consistency["note"], consistency))
        challenges.append({"topic": "strategy_consistency", "verdict": "challenged",
                           "question": "The strategy keeps changing for the same scenario. "
                                       "Is the improvement stable?",
                           "evidence": consistency})
    else:
        findings.append(_finding("strategy_consistency", "Info", "Strategy is consistent for this scenario",
                                 consistency["note"], consistency))
    # Economics.
    if not economics["sustainable"]:
        blockers.append("economic_sustainability")
        findings.append(_finding("economic_sustainability", "High", "Economic sustainability check failed",
                                 economics["note"], economics))
        challenges.append({"topic": "economic_sustainability", "verdict": "challenged",
                           "question": "Can this result survive if resources run low?",
                           "evidence": economics})
    else:
        findings.append(_finding("economic_sustainability", "Info", "Economic sustainability is acceptable",
                                 economics["note"], economics))
    # Objective completion.
    if objective_completion["status"] in ("poor", "unknown"):
        blockers.append("objective_completion")
    findings.append(_finding(
        "objective_completion",
        "Info" if objective_completion["status"] in ("passed", "partial") else "Medium",
        f"Objective completion: {objective_completion['status']}",
        f"Latest objective progress {objective_completion['latest']}%; current average "
        f"{objective_completion['average_current']}%; baseline {objective_completion['baseline']}.",
        objective_completion))
    if objective_completion["status"] in ("poor", "unknown"):
        challenges.append({"topic": "objective_completion", "verdict": "challenged",
                           "question": "The objective is still poor. Is a score gain useful without "
                                       "completing the objective?",
                           "evidence": objective_completion})
    # Evidence and recognition review.
    findings.append(_finding(
        "evidence_recognition", "Medium" if recognition.get("unverified_ocr") else "Info",
        "Real evidence recognition review",
        f"{recognition.get('total', 0)} evidence item(s); "
        f"{recognition.get('unverified_ocr', 0)} unverified OCR item(s). "
        "Unverified OCR output is not treated as an established fact.",
        {key: recognition.get(key) for key in ("total", "verified_ocr", "unverified_ocr",
                                                "unknown_confidence", "simulator_gaps")}))
    if recognition.get("unverified_ocr"):
        challenges.append({"topic": "recognition", "verdict": "challenged",
                           "question": "Some collected panels have unverified OCR. "
                                       "Which observations need manual review?",
                           "evidence": {"unverified_ids": recognition.get("unverified_ids", [])[:10]}})

    improved = (score_delta is not None and objective_delta is not None
                and (score_delta >= IMPROVEMENT_SCORE_DELTA
                     or objective_delta >= IMPROVEMENT_OBJECTIVE_DELTA))
    baseline_missing = baseline is None
    if baseline_missing:
        verdict = "no_baseline"
    elif len(distinct_seeds) < MIN_UNSEEN_EVALUATIONS:
        verdict = "insufficient_evidence"
    elif score_delta is not None and score_delta <= -IMPROVEMENT_SCORE_DELTA:
        verdict = "declining"
    elif improved and not blockers:
        verdict = "genuinely_improving"
    else:
        verdict = "not_yet"
    genuine = verdict == "genuinely_improving"
    if improved and blockers and not baseline_missing:
        challenges.append({"topic": "improvement_claim", "verdict": "challenged",
                           "question": ("Scores increased, but blockers remain: " + ", ".join(blockers)
                                        + ". Is this genuine improvement?"),
                           "evidence": {"blockers": blockers, "score_delta": score_delta,
                                        "objective_delta": objective_delta}})
    if not challenges:
        challenges.append({"topic": "improvement_claim", "verdict": "provisionally_accepted",
                           "question": "The independent evidence passes the checks. Does it hold on "
                                       "another scenario and a higher difficulty?",
                           "evidence": {"distinct_seeds": distinct_seeds}})
    can_advance = (genuine and consistency["consistent"] and economics["sustainable"]
                   and objective_completion["status"] in ("passed", "partial")
                   and not blockers)
    assessment = {
        "owner_id": owner_id, "scenario": target, "difficulty": target_diff,
        "strategy": strategy or (recent_obs[-1].get("strategy") if recent_obs else None),
        "generated_at": _now(),
        "baseline": baseline, "history": history, "unseen_evaluation": {
            "count": len(scenario_evals), "distinct_seeds": distinct_seeds,
            "scenario": target, "difficulty": target_diff,
            "baseline_matched": bool(baseline and baseline.get("difficulty") == target_diff),
            "scores": [row.get("score") for row in scenario_evals[-5:]],
            "objectives": [row.get("objective_progress") for row in scenario_evals[-5:]],
            "current_average_score": current_score,
            "current_average_objective": current_objective,
        },
        "strategy_consistency": consistency, "economic_sustainability": economics,
        "objective_completion": objective_completion, "repeated_mistakes": repeated,
        "overconfidence": overconfidence, "knowledge_quality": knowledge_quality,
        "recognition": {key: recognition.get(key) for key in
                        ("total", "verified_ocr", "unverified_ocr", "unknown_confidence",
                         "weaknesses", "simulator_gaps")},
        "evidence_review": recognition.get("weaknesses") or [],
        "findings": findings, "challenges": challenges, "blockers": blockers,
        "score_delta": score_delta, "objective_delta": objective_delta,
        "verdict": verdict, "genuine_improvement": genuine,
        "can_increase_difficulty": can_advance,
        "claim": "Independent supervisor assessment. The training agent does not grade itself.",
    }
    summary = {key: assessment[key] for key in
               ("owner_id", "scenario", "difficulty", "strategy", "verdict",
                "genuine_improvement", "blockers", "score_delta", "objective_delta",
                "baseline", "history", "unseen_evaluation", "strategy_consistency",
                "economic_sustainability", "objective_completion", "repeated_mistakes",
                "overconfidence", "knowledge_quality")}
    with training.academy_conn() as conn:
        cur = conn.execute(
            "INSERT INTO supervisor_assessment (owner_id, verdict, genuine_improvement, "
            "summary_json, created_at) VALUES (?,?,?,?,?)",
            (owner_id, verdict, 1 if genuine else 0, json.dumps(summary, default=str),
             assessment["generated_at"]))
        assessment["assessment_id"] = int(cur.lastrowid)
    assessment["text"] = assessment_text(assessment)
    return assessment


def assessments(owner_id: int | None = None, limit: int = 20) -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        if owner_id is None:
            rows = conn.execute("SELECT * FROM supervisor_assessment ORDER BY id DESC LIMIT ?",
                                (max(1, int(limit)),)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM supervisor_assessment WHERE owner_id = ? "
                                "ORDER BY id DESC LIMIT ?", (int(owner_id), max(1, int(limit)))).fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data["summary"] = _loads(data.get("summary_json"), {})
        result.append(data)
    return result


def assessment_text(assessment: dict | None = None) -> str:
    if assessment is None:
        return "Run assess_agent(owner_id) first."
    hist = assessment.get("history") or {}
    ev = assessment.get("unseen_evaluation") or {}
    kq = assessment.get("knowledge_quality") or {}
    lines = [
        "INDEPENDENT SUPERVISOR ASSESSMENT",
        f"Generated: {assessment.get('generated_at')} | The training agent does not grade itself.",
        f"Scenario: {assessment.get('scenario')} ({assessment.get('difficulty')}) | "
        f"Verdict: {assessment.get('verdict')} | Genuine improvement: "
        f"{'YES' if assessment.get('genuine_improvement') else 'NO'}",
        "",
        "BASELINE AND HISTORY",
        f"- Baseline score {hist.get('baseline_score')} / objective {hist.get('baseline_objective')}% "
        f"(strategy {hist.get('baseline_strategy')})",
        f"- Current unseen average score {hist.get('current_score')} / objective "
        f"{hist.get('current_objective')}% over {ev.get('count', 0)} evaluation(s) "
        f"on {len(ev.get('distinct_seeds') or [])} distinct unseen seed(s)",
        f"- Score delta {assessment.get('score_delta')} | Objective delta "
        f"{assessment.get('objective_delta')}",
        f"- Observations: {hist.get('observations', 0)} | Early avg {hist.get('early_average')} | "
        f"Late avg {hist.get('late_average')}",
        "",
        "INDEPENDENT CHECKS",
        f"- Strategy consistency: {assessment.get('strategy_consistency', {}).get('note')}",
        f"- Economic sustainability: {assessment.get('economic_sustainability', {}).get('note')}",
        f"- Objective completion: {assessment.get('objective_completion', {}).get('status')} "
        f"({assessment.get('objective_completion', {}).get('note')})",
        f"- Repeated mistakes: {assessment.get('repeated_mistakes') or 'none'}",
        f"- Overconfidence: {assessment.get('overconfidence')}",
        f"- Knowledge quality: {kq.get('quality_score')} ({kq.get('note')})",
        f"- Real evidence: {assessment.get('recognition', {}).get('total', 0)} item(s), "
        f"{assessment.get('recognition', {}).get('unverified_ocr', 0)} unverified OCR",
        "",
        "FINDINGS",
    ]
    for item in assessment.get("findings") or []:
        lines.append(f"[{item['severity']}] {item['title']}: {item['detail']}")
    lines.extend(["", "CHALLENGES"])
    for item in assessment.get("challenges") or []:
        lines.append(f"- [{item.get('verdict')}] {item.get('question')}")
    lines.append("")
    lines.append("Blockers: " + (", ".join(assessment.get("blockers") or []) or "none"))
    lines.append("Difficulty increase allowed: "
                 + ("YES" if assessment.get("can_increase_difficulty") else "NO"))
    return "\n".join(lines)
