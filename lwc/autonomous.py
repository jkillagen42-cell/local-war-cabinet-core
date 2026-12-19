"""Continuous independent learning cycle for the Training Academy.

Runs a persistent offline cycle: evaluate knowledge, find weaknesses, choose an
exercise with an adaptive curriculum, compare strategies, execute in the offline
simulator, run independent unseen evaluations, ask the supervisor, record
lessons, checkpoint and repeat. It supports pause/resume/stop, idle-only work,
CPU/RAM/daily limits, checkpoints and recovery after an unexpected shutdown.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

from . import (academy_sim, evidence_library, learning, paths, policy, reliability, supervisor,
               training)

CYCLE_THREAD_NAME = "lwc-academy-cycle"
DIFFICULTY_ORDER = ["easy", "normal", "hard"]
DEFAULT_CONFIG = {
    "goal": "continuous_independent_learning",
    "speed": "accelerated",
    "max_cpu_percent": 25.0,
    "cpu_limit_basis": "total_system",
    "max_ram_mb": 300.0,
    "max_daily_minutes": 60.0,
    "train_only_when_idle": True,
    "idle_seconds": 60.0,
    "max_iterations_per_run": 0,
    "iteration_sleep_s": 2.0,
    "base_delay_s": 0.0,
    "exercise_turns": 12,
    "long_term_turns": 4,
    "eval_turns": 12,
    "strategy_compare_turns": 12,
    "unseen_evaluations": 2,
    "checkpoint_every": 1,
    "lesson_min_evidence": 1,
    "promote_ready": True,
    "train_policy": True,
    "policy_generations": 4,
    "policy_episodes": 4,
    "policy_replay_updates": 80,
    "policy_validation_episodes": 3,
    "policy_turns": 12,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS learning_cycle (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'stopped',
    goal TEXT,
    iterations INTEGER NOT NULL DEFAULT 0,
    config_json TEXT,
    started_at TEXT,
    updated_at TEXT,
    stopped_at TEXT,
    last_iteration_at TEXT,
    last_note TEXT,
    last_error TEXT,
    checkpoints INTEGER NOT NULL DEFAULT 0,
    cpu_seconds REAL NOT NULL DEFAULT 0,
    peak_ram_mb REAL NOT NULL DEFAULT 0,
    db_start_bytes INTEGER,
    wait_reason TEXT,
    thread_name TEXT
);
CREATE TABLE IF NOT EXISTS cycle_iteration (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id INTEGER NOT NULL DEFAULT 0,
    owner_id INTEGER NOT NULL,
    iteration INTEGER NOT NULL,
    scenario TEXT,
    difficulty TEXT,
    strategy TEXT,
    exercise_key TEXT,
    baseline_score REAL,
    current_score REAL,
    unseen_seed_1 INTEGER,
    unseen_seed_2 INTEGER,
    exercise_campaign_id INTEGER,
    score_delta REAL,
    objective_delta REAL,
    verdict TEXT,
    genuine_improvement INTEGER NOT NULL DEFAULT 0,
    genuine_before TEXT,
    difficulty_changed INTEGER NOT NULL DEFAULT 0,
    new_difficulty TEXT,
    supervisor_assessment_id INTEGER,
    mistakes_json TEXT,
    weaknesses_json TEXT,
    alternatives_json TEXT,
    long_term_campaign_id INTEGER,
    checkpoint TEXT,
    duration_s REAL,
    cpu_seconds REAL,
    ram_mb REAL,
    peak_ram_mb REAL,
    energy_label TEXT,
    metrics_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS curriculum (
    owner_id INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    difficulty TEXT NOT NULL DEFAULT 'easy',
    attempts INTEGER NOT NULL DEFAULT 0,
    repetitions INTEGER NOT NULL DEFAULT 0,
    best_score REAL,
    best_objective REAL,
    last_score REAL,
    last_objective REAL,
    last_verdict TEXT,
    last_strategy TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    priority REAL NOT NULL DEFAULT 0,
    last_trained_at TEXT,
    updated_at TEXT,
    meta_json TEXT,
    PRIMARY KEY (owner_id, scenario)
);
CREATE TABLE IF NOT EXISTS long_term_campaign (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    cycle_id INTEGER,
    title TEXT,
    scenario TEXT NOT NULL,
    difficulty TEXT NOT NULL DEFAULT 'normal',
    seed INTEGER,
    speed TEXT NOT NULL DEFAULT 'accelerated',
    status TEXT NOT NULL DEFAULT 'active',
    strategy TEXT DEFAULT 'balanced',
    state_json TEXT NOT NULL,
    turns_run INTEGER NOT NULL DEFAULT 0,
    score REAL,
    objective_progress REAL,
    overall_progress REAL,
    training_campaign_id INTEGER,
    generation INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_checkpoint_at TEXT
);
CREATE TABLE IF NOT EXISTS learner_meta (
    owner_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT,
    updated_at TEXT,
    PRIMARY KEY (owner_id, key)
);
CREATE INDEX IF NOT EXISTS idx_cycle_iter_owner ON cycle_iteration (owner_id, iteration);
CREATE INDEX IF NOT EXISTS idx_cycle_iter_cycle ON cycle_iteration (cycle_id, iteration);
"""
_TABLES_READY: set[str] = set()
_LOCK = threading.RLock()
_ACTIVE: dict = {"thread": None, "cycle_id": None, "owner_id": None,
                 "pause_event": None, "stop_event": None}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (json.JSONDecodeError, TypeError):
        return default


def init() -> None:
    training.init_academy()
    key = str(paths.academy_db_path())
    if key in _TABLES_READY:
        return
    with training.academy_conn() as conn:
        conn.executescript(SCHEMA)
    _TABLES_READY.add(key)


def normalize_config(config: dict | None = None) -> dict:
    """Validate continuous-learning controls and clamp unsafe values."""
    data = dict(DEFAULT_CONFIG)
    for key, value in (config or {}).items():
        if key not in DEFAULT_CONFIG:
            continue
        try:
            if isinstance(DEFAULT_CONFIG[key], bool):
                if isinstance(value, str):
                    data[key] = value.strip().lower() in ("1", "true", "yes", "on")
                else:
                    data[key] = bool(value)
            elif isinstance(DEFAULT_CONFIG[key], int):
                data[key] = int(float(value))
            elif isinstance(DEFAULT_CONFIG[key], float):
                data[key] = float(value)
            else:
                data[key] = str(value)
        except (TypeError, ValueError):
            continue
    data["speed"] = data["speed"] if data["speed"] in academy_sim.SPEEDS else "accelerated"
    data["goal"] = str(data["goal"] or DEFAULT_CONFIG["goal"])[:120]
    data["max_cpu_percent"] = round(max(1.0, min(95.0, float(data["max_cpu_percent"]))), 1)
    if data.get("cpu_limit_basis") not in ("total_system", "single_core"):
        data["cpu_limit_basis"] = "total_system"
    data["max_ram_mb"] = round(max(32.0, min(8192.0, float(data["max_ram_mb"]))), 1)
    data["max_daily_minutes"] = round(max(0.01, min(1440.0, float(data["max_daily_minutes"]))), 3)
    data["idle_seconds"] = round(max(0.0, min(86400.0, float(data["idle_seconds"]))), 1)
    data["max_iterations_per_run"] = max(0, int(data["max_iterations_per_run"]))
    data["iteration_sleep_s"] = round(max(0.0, min(3600.0, float(data["iteration_sleep_s"]))), 3)
    data["base_delay_s"] = round(max(0.0, min(3600.0, float(data["base_delay_s"]))), 3)
    data["exercise_turns"] = max(1, min(48, int(data["exercise_turns"])))
    data["long_term_turns"] = max(1, min(48, int(data["long_term_turns"])))
    data["eval_turns"] = max(1, min(48, int(data["eval_turns"])))
    data["strategy_compare_turns"] = max(1, min(24, int(data["strategy_compare_turns"])))
    data["unseen_evaluations"] = max(1, min(10, int(data["unseen_evaluations"])))
    data["checkpoint_every"] = max(1, min(100, int(data["checkpoint_every"])))
    data["lesson_min_evidence"] = max(1, min(20, int(data["lesson_min_evidence"])))
    data["train_policy"] = bool(data.get("train_policy", True))
    data["policy_generations"] = max(1, min(30, int(data["policy_generations"])))
    data["policy_episodes"] = max(1, min(12, int(data["policy_episodes"])))
    data["policy_replay_updates"] = max(0, min(500, int(data["policy_replay_updates"])))
    data["policy_validation_episodes"] = max(1, min(10, int(data["policy_validation_episodes"])))
    data["policy_turns"] = max(1, min(48, int(data["policy_turns"])))
    return data


def database_metrics() -> dict:
    """File sizes for the main cabinet, academy DBs and training campaign DBs."""
    user = paths.user_dir()
    files = {
        "cabinet_db": user / "cabinet.db",
        "academy_db": paths.academy_db_path(),
        "evidence_db": paths.evidence_db_path(),
    }
    sizes = {}
    for key, path in files.items():
        try:
            sizes[key] = int(path.stat().st_size)
        except OSError:
            sizes[key] = 0
    campaigns_bytes = 0
    campaign_files = 0
    try:
        for entry in paths.training_campaigns_dir().glob("*.db"):
            campaign_files += 1
            try:
                campaigns_bytes += int(entry.stat().st_size)
            except OSError:
                pass
    except OSError:
        pass
    sizes["training_campaigns"] = campaigns_bytes
    sizes["campaign_files"] = campaign_files
    sizes["total_bytes"] = sum(sizes[key] for key in files) + campaigns_bytes
    sizes["total_mb"] = round(sizes["total_bytes"] / (1024 * 1024), 3)
    return sizes


def _idle_seconds_windows():
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        now = ctypes.windll.kernel32.GetTickCount()
        return max(0.0, (int(now) - int(info.dwTime)) / 1000.0)
    except Exception:                         # noqa: BLE001 - non-Windows or no desktop
        return None


def idle_seconds() -> float | None:
    """Seconds since the last keyboard or mouse input. None if not measurable."""
    if os.name == "nt":
        return _idle_seconds_windows()
    try:
        from . import resource_monitor
        value, _source = resource_monitor.platform_idle_seconds()
        return value
    except Exception:                         # noqa: BLE001 - keep the cycle safe
        return None


def _meta_get(conn, owner_id: int, key: str, default=None):
    row = conn.execute("SELECT value FROM learner_meta WHERE owner_id = ? AND key = ?",
                       (int(owner_id), key)).fetchone()
    if row is None:
        return default
    return _loads(row["value"], row["value"])


def _meta_set(conn, owner_id: int, key: str, value) -> None:
    conn.execute(
        "INSERT INTO learner_meta (owner_id, key, value, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        (int(owner_id), key, json.dumps(value, default=str), _now()))


def get_config(owner_id: int) -> dict:
    init()
    with training.academy_conn() as conn:
        saved = _meta_get(conn, int(owner_id), "config", {})
    return normalize_config(saved if isinstance(saved, dict) else {})


def save_config(owner_id: int, updates: dict | None = None) -> dict:
    """Persist continuous controls for one owner/campaign."""
    init()
    merged = get_config(owner_id)
    merged.update(updates or {})
    config = normalize_config(merged)
    with training.academy_conn() as conn:
        _meta_set(conn, int(owner_id), "config", config)
    return config


# ------------------------------------------------------------ long-term campaign

def _campaign_dict(row, with_state: bool = True) -> dict:
    data = dict(row)
    state = _loads(data.get("state_json"), {})
    if with_state:
        data["state"] = state
        try:
            data["summary"] = academy_sim.long_term_summary(state)
        except Exception:                     # noqa: BLE001
            data["summary"] = {}
    else:
        data["state"] = None
        data["summary"] = {
            "turn": data.get("turns_run"), "max_turns": academy_sim.LONG_TERM_TURNS,
            "score": data.get("score"), "objective_progress": data.get("objective_progress"),
            "overall_progress": data.get("overall_progress"),
            "status": data.get("status"),
        }
    data.pop("state_json", None)
    data["label"] = f"{data.get('title') or 'Long-term campaign'} [{data.get('difficulty')}]"
    return data


def _next_seed(owner_id: int) -> int:
    with _LOCK:
        init()
        with training.academy_conn() as conn:
            counter = int(_meta_get(conn, int(owner_id), "seed_counter", 0) or 0) + 1
            _meta_set(conn, int(owner_id), "seed_counter", counter)
        return 1000000000 + int(owner_id) * 100000 + counter * 17


def create_long_term_campaign(title: str | None = None, difficulty: str = "normal",
                              seed: int | None = None, speed: str = "accelerated",
                              strategy: str = "balanced", owner_id: int | None = None) -> dict:
    """Create a persistent long-term offline campaign with all objective areas."""
    init()
    difficulty = difficulty if difficulty in academy_sim.DIFFICULTIES else "normal"
    speed = speed if speed in academy_sim.SPEEDS else "accelerated"
    strategy = strategy if strategy in academy_sim.STRATEGY_NAMES else "balanced"
    owner = int(owner_id) if owner_id is not None else None
    if owner is None:
        owner = int(_next_seed(1) % 1000000) + 1  # placeholder, replaced below
    # Use a clean, unique owner id from sqlite when none is supplied.
    with training.academy_conn() as conn:
        if owner_id is None:
            conn.execute("INSERT INTO long_term_campaign (owner_id, title, scenario, state_json, "
                         "created_at, updated_at) VALUES (0,'','',?,?,?)",
                         ("{}", _now(), _now()))
            owner = int(conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
            conn.execute("UPDATE long_term_campaign SET owner_id = ? WHERE id = ?", (owner, owner))
    seed_value = int(seed) if seed is not None else _next_seed(owner)
    state = academy_sim.long_term_state(seed_value, difficulty)
    stamp = _now()
    summary = academy_sim.long_term_summary(state)
    with training.academy_conn() as conn:
        if owner_id is not None and conn.execute(
                "SELECT 1 FROM long_term_campaign WHERE id = ?", (owner,)).fetchone() is not None:
            return _campaign_dict(conn.execute(
                "SELECT * FROM long_term_campaign WHERE id = ?", (owner,)).fetchone())
        if owner_id is not None:
            conn.execute(
                "INSERT INTO long_term_campaign (id, owner_id, title, scenario, difficulty, seed, "
                "speed, status, strategy, state_json, turns_run, score, objective_progress, "
                "overall_progress, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (owner, owner, title or f"Long-term Campaign #{owner}", academy_sim.LONG_TERM_SCENARIO,
                 difficulty, seed_value, speed, "active", strategy, json.dumps(state), 0,
                 summary["score"], summary["objective_progress"], summary["overall_progress"],
                 stamp, stamp))
        else:
            conn.execute(
                "UPDATE long_term_campaign SET title = ?, scenario = ?, difficulty = ?, seed = ?, "
                "speed = ?, status = ?, strategy = ?, state_json = ?, score = ?, "
                "objective_progress = ?, overall_progress = ?, created_at = ?, updated_at = ? "
                "WHERE id = ?",
                (title or f"Long-term Campaign #{owner}", academy_sim.LONG_TERM_SCENARIO, difficulty,
                 seed_value, speed, "active", strategy, json.dumps(state), summary["score"],
                 summary["objective_progress"], summary["overall_progress"], stamp, stamp, owner))
        row = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?", (owner,)).fetchone()
    return _campaign_dict(row)


def ensure_long_term_campaign(owner_id: int | None = None) -> dict:
    """Return an active campaign, or create a default one."""
    init()
    with training.academy_conn() as conn:
        if owner_id is not None:
            row = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?",
                               (int(owner_id),)).fetchone()
            if row is not None:
                return _campaign_dict(row)
        else:
            row = conn.execute(
                "SELECT * FROM long_term_campaign WHERE status = 'active' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                return _campaign_dict(row)
    if owner_id is not None:
        return create_long_term_campaign(owner_id=int(owner_id))
    return create_long_term_campaign()


def get_long_term_campaign(campaign_id: int) -> dict | None:
    init()
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?",
                           (int(campaign_id),)).fetchone()
    return _campaign_dict(row) if row else None


def list_long_term_campaigns(limit: int = 30) -> list[dict]:
    init()
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM long_term_campaign ORDER BY id DESC LIMIT ?",
                            (int(limit),)).fetchall()
    return [_campaign_dict(row, with_state=False) for row in rows]


def save_long_term_state(campaign_id: int, state: dict, status: str | None = None,
                         strategy: str | None = None, checkpoint: bool = False) -> dict:
    init()
    stamp = _now()
    summary = academy_sim.long_term_summary(state)
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?",
                           (int(campaign_id),)).fetchone()
        if row is None:
            raise ValueError(f"Unknown long-term campaign {campaign_id}")
        new_status = status or row["status"]
        conn.execute(
            "UPDATE long_term_campaign SET state_json = ?, turns_run = ?, score = ?, "
            "objective_progress = ?, overall_progress = ?, status = ?, strategy = ?, "
            "updated_at = ?, last_checkpoint_at = ? WHERE id = ?",
            (json.dumps(state), summary["turn"], summary["score"], summary["objective_progress"],
             summary["overall_progress"], new_status,
             strategy or row["strategy"], stamp, stamp if checkpoint else row["last_checkpoint_at"],
             int(campaign_id)))
        updated = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?",
                               (int(campaign_id),)).fetchone()
    return _campaign_dict(updated)


def long_term_summary(campaign_id: int) -> dict:
    campaign = get_long_term_campaign(campaign_id)
    if not campaign:
        raise ValueError(f"Unknown long-term campaign {campaign_id}")
    summary = dict(campaign.get("summary") or {})
    summary["campaign_id"] = campaign["id"]
    summary["title"] = campaign.get("title")
    summary["difficulty"] = campaign.get("difficulty")
    summary["speed"] = campaign.get("speed")
    summary["generation"] = campaign.get("generation")
    summary["strategy"] = campaign.get("strategy")
    summary["training_campaign_id"] = campaign.get("training_campaign_id")
    return summary


def long_term_text(campaign_id: int) -> str:
    summary = long_term_summary(campaign_id)
    lines = [
        f"LONG-TERM CAMPAIGN: {summary.get('title')} (owner {campaign_id})",
        f"Scenario: {summary.get('scenario')} | Difficulty: {summary.get('difficulty')} | "
        f"Speed: {summary.get('speed')} | Status: {summary.get('status')} "
        f"| Generation {summary.get('generation')}",
        f"Turn {summary.get('turn')}/{summary.get('max_turns')} | Score {summary.get('score')} | "
        f"Objective progress {summary.get('objective_progress')}% | Overall "
        f"{summary.get('overall_progress')}%",
        "",
        "OBJECTIVES",
    ]
    for item in summary.get("objectives") or []:
        lines.append(f"- {item['label']}: {item['current']} / {item['target']} {item['unit']} "
                     f"({item['progress']}%)")
    lines.append("")
    lines.append("Resources: " + ", ".join(
        f"{key}={value}" for key, value in (summary.get("resources") or {}).items()))
    lines.append("")
    lines.append("INCOMPLETE MECHANICS (explicitly labelled)")
    for item in summary.get("incomplete_mechanics") or []:
        lines.append(f"- {item}")
    return "\n".join(lines)


def _next_generation(campaign_id: int) -> dict:
    stamp = _now()
    seed = _next_seed(campaign_id)
    state = academy_sim.long_term_state(seed, None)
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?",
                           (int(campaign_id),)).fetchone()
        generation = int(row["generation"] or 1) + 1
        title = row["title"] or f"Long-term Campaign #{campaign_id}"
        base_title = title.split(" — generation")[0] if isinstance(title, str) else ""
        new_title = f"{base_title} — generation {generation}"
        summary = academy_sim.long_term_summary(state)
        conn.execute(
            "UPDATE long_term_campaign SET generation = ?, title = ?, seed = ?, state_json = ?, "
            "turns_run = 0, score = ?, objective_progress = ?, overall_progress = ?, "
            "status = 'active', training_campaign_id = NULL, updated_at = ? WHERE id = ?",
            (generation, new_title, seed, json.dumps(state), summary["score"],
             summary["objective_progress"], summary["overall_progress"], stamp, int(campaign_id)))
        updated = conn.execute("SELECT * FROM long_term_campaign WHERE id = ?",
                               (int(campaign_id),)).fetchone()
    return _campaign_dict(updated)


def _run_long_term_turns(owner_id: int, turns: int, strategy: str, speed: str,
                         pause_event=None, stop_event=None, weights=None) -> dict:
    campaign = ensure_long_term_campaign(owner_id)
    if campaign.get("status") == "completed" or \
            int((campaign.get("summary") or {}).get("turn") or 0) >= academy_sim.LONG_TERM_TURNS:
        campaign = _next_generation(int(campaign["id"]))
    state = campaign.get("state") or {}
    tcid = campaign.get("training_campaign_id")
    registry = training.get_training_campaign(int(tcid)) if tcid else None
    if registry is None or registry.get("scenario") != academy_sim.LONG_TERM_SCENARIO:
        registry = training.create_training_campaign(
            f"{campaign.get('title')} practice", academy_sim.LONG_TERM_SCENARIO,
            campaign.get("difficulty") or "normal", campaign.get("seed"))
        tcid = int(registry["id"])
        with training.academy_conn() as conn:
            conn.execute("UPDATE long_term_campaign SET training_campaign_id = ? WHERE id = ?",
                         (tcid, int(campaign["id"])))
    else:
        tcid = int(tcid)
    training.save_state(tcid, state, status="idle")
    remaining = max(1, int(academy_sim.LONG_TERM_TURNS) - int(state.get("turn", 0)))
    run = training.run_turns(
        tcid, turns=min(int(turns), remaining), speed=speed, strategy=strategy,
        pause_event=pause_event, stop_event=stop_event, mode="autonomous", weights=weights)
    new_state = training.load_state(tcid)
    summary = academy_sim.long_term_summary(new_state)
    status = "completed" if int(new_state.get("turn", 0)) >= academy_sim.LONG_TERM_TURNS else "active"
    save_long_term_state(int(campaign["id"]), new_state, status=status, strategy=strategy,
                         checkpoint=True)
    return {"training_campaign_id": tcid, "state": new_state, "run": run,
            "summary": summary, "long_term_campaign_id": int(campaign["id"])}


# ------------------------------------------------------------------ diagnostics

def ruleset_fingerprint() -> str:
    """Hash of verified ruleset ids and simulator version."""
    payload = {
        "ruleset_id": academy_sim.RULESET_ID, "simulation_version": academy_sim.SIM_VERSION,
        "scenarios": {key: {"ruleset_id": info.get("ruleset_id"), "key": key}
                      for key, info in sorted(academy_sim.SCENARIOS.items())},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def ensure_curriculum(owner_id: int) -> None:
    init()
    stamp = _now()
    scenarios = [key for key, _label in academy_sim.SCENARIO_CATEGORIES]
    if academy_sim.LONG_TERM_SCENARIO not in scenarios:
        scenarios.append(academy_sim.LONG_TERM_SCENARIO)
    with training.academy_conn() as conn:
        for scenario in scenarios:
            conn.execute(
                "INSERT OR IGNORE INTO curriculum (owner_id, scenario, difficulty, updated_at) "
                "VALUES (?,?,?,?)", (int(owner_id), scenario, "easy", stamp))


def curriculum_rows(owner_id: int) -> list[dict]:
    init()
    ensure_curriculum(owner_id)
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM curriculum WHERE owner_id = ? ORDER BY scenario",
                            (int(owner_id),)).fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data["meta"] = _loads(data.get("meta_json"), {})
        data["title"] = (academy_sim.scenario_info(data["scenario"]).get("title")
                         or data["scenario"])
        data["is_long_term"] = data["scenario"] == academy_sim.LONG_TERM_SCENARIO
        result.append(data)
    return result


def analyze_weaknesses(owner_id: int) -> dict:
    """Find training weaknesses from observations, lessons, evidence and ruleset changes."""
    init()
    owner_id = int(owner_id)
    ensure_curriculum(owner_id)
    obs = supervisor.observations(owner_id)
    lessons = learning.lessons()
    pending_knowledge = learning.knowledge_items(awaiting=True)
    evidence = evidence_library.recognition_review()
    weaknesses: list[dict] = []

    # Repeated mistakes and poor performance per scenario.
    by_scenario: dict[str, list[dict]] = {}
    for item in obs:
        if item.get("source") == "baseline":
            continue
        by_scenario.setdefault(item.get("scenario") or "economic_development", []).append(item)
    mistake_counts: dict[str, dict[str, int]] = {}
    for scenario, rows in by_scenario.items():
        counts: dict[str, int] = {}
        for row in rows[-8:]:
            for mistake in row.get("mistakes") or []:
                counts[str(mistake)] = counts.get(str(mistake), 0) + 1
        repeated = {key: value for key, value in counts.items() if value >= 2}
        if repeated:
            mistake_counts[scenario] = repeated
            weaknesses.append({
                "kind": "repeated_mistakes", "scenario": scenario, "priority": 30,
                "reason": "Repeated mistakes in recent practice: "
                          + ", ".join(f"{key} x{value}" for key, value in repeated.items()),
                "detail": repeated})
        recent = rows[-3:]
        avg_score = sum(float(row.get("score") or 0.0) for row in recent) / max(1, len(recent))
        avg_objective = sum(float(row.get("objective_progress") or 0.0)
                            for row in recent) / max(1, len(recent))
        if avg_score < 50.0 or avg_objective < 40.0:
            weaknesses.append({
                "kind": "poor_performance", "scenario": scenario, "priority": 25,
                "reason": f"Recent average score {avg_score:.1f} and objective "
                          f"{avg_objective:.1f}% are weak.",
                "detail": {"avg_score": round(avg_score, 1),
                           "avg_objective": round(avg_objective, 1)}})
        if avg_objective < 45.0:
            weaknesses.append({
                "kind": "unsuccessful_objective", "scenario": scenario, "priority": 22,
                "reason": f"Objectives are below 45% (average {avg_objective:.1f}%). "
                          "The objective has not succeeded yet.",
                "detail": {"avg_objective": round(avg_objective, 1)}})

    # Unverified assumptions from experimental or challenged lessons.
    for lesson in lessons:
        status = lesson.get("status")
        confidence = float(lesson.get("confidence") or 0.0)
        if status in ("experimental", "challenged") or confidence < 0.65:
            scenario = lesson.get("scenario") or "economic_development"
            if scenario in academy_sim.SCENARIOS:
                weaknesses.append({
                    "kind": "unverified_assumptions", "scenario": scenario, "priority": 18,
                    "reason": (f"Lesson #{lesson.get('id')} is {status or 'experimental'} with "
                               f"confidence {confidence:.2f}; it is not verified."),
                    "detail": {"lesson_id": lesson.get("id"), "status": status,
                               "confidence": confidence}})

    # Insufficient knowledge: scenarios never trained or awaiting validation.
    rows = curriculum_rows(owner_id)
    for row in rows:
        if int(row.get("attempts") or 0) == 0:
            weaknesses.append({
                "kind": "insufficient_knowledge", "scenario": row["scenario"], "priority": 15,
                "reason": f"No training evidence exists yet for {row['title']}.",
                "detail": {"attempts": 0}})
    if pending_knowledge:
        untrained = [row for row in rows if int(row.get("attempts") or 0) == 0]
        target = (untrained[0]["scenario"] if untrained else academy_sim.LONG_TERM_SCENARIO)
        weaknesses.append({
            "kind": "insufficient_knowledge", "scenario": target, "priority": 15,
            "reason": f"{len(pending_knowledge)} knowledge item(s) await validation; "
                      "more practical evidence is needed.",
            "detail": {"pending_knowledge": len(pending_knowledge)}})

    # Recent real gameplay evidence: recognition and simulation-assumption targets.
    if evidence.get("total"):
        targets = evidence.get("learning_targets") or []
        if targets:
            for target in targets[:24]:
                if target.get("scenario") in academy_sim.SCENARIOS:
                    weaknesses.append({
                        "kind": "recent_gameplay_evidence", "scenario": target["scenario"],
                        "priority": 12,
                        "reason": (f"Recent gameplay evidence category '{target['category']}' "
                                   f"({target['evidence_items']} item(s)) can test recognition "
                                   "and simulation assumptions."),
                        "detail": target})
        elif evidence.get("unverified_ocr"):
            weaknesses.append({
                "kind": "recent_gameplay_evidence", "scenario": academy_sim.LONG_TERM_SCENARIO,
                "priority": 12,
                "reason": f"{evidence['unverified_ocr']} recent OCR item(s) need review; "
                          "unverified OCR is not an established fact.",
                "detail": {"unverified_ocr": evidence["unverified_ocr"]}})
        for target_scenario in (evidence.get("simulator_gaps") or []):
            if target_scenario in academy_sim.SCENARIOS:
                weaknesses.append({
                    "kind": "unverified_assumptions", "scenario": target_scenario, "priority": 16,
                    "reason": f"No real gameplay evidence covers {target_scenario}; simulator "
                              "assumptions remain unverified.",
                    "detail": {"coverage_gap": target_scenario}})

    # Verified ruleset changes.
    fingerprint = ruleset_fingerprint()
    with training.academy_conn() as conn:
        previous = _meta_get(conn, owner_id, "ruleset_fingerprint")
        if previous is None:
            _meta_set(conn, owner_id, "ruleset_fingerprint", fingerprint)
            changed = False
        else:
            changed = str(previous) != fingerprint
            if changed:
                _meta_set(conn, owner_id, "ruleset_fingerprint", fingerprint)
    if changed:
        weaknesses.append({
            "kind": "ruleset_change", "scenario": academy_sim.LONG_TERM_SCENARIO, "priority": 35,
            "reason": "The verified ruleset fingerprint changed; revalidate strategies in the "
                      "long-term campaign and affected exercises.",
            "detail": {"previous": previous, "current": fingerprint}})

    weaknesses.sort(key=lambda item: (-float(item["priority"]), item["scenario"]))
    return {
        "owner_id": owner_id, "weaknesses": weaknesses,
        "kinds": sorted({item["kind"] for item in weaknesses}),
        "weakness_kinds": {kind: sum(1 for item in weaknesses if item["kind"] == kind)
                           for kind in sorted({item["kind"] for item in weaknesses})},
        "evidence_review": {key: evidence.get(key) for key in
                            ("total", "verified_ocr", "unverified_ocr", "unknown_confidence",
                             "by_category", "simulator_gaps", "weaknesses")},
        "ruleset_fingerprint": fingerprint, "ruleset_changed": changed,
        "pending_knowledge": len(pending_knowledge), "observations": len(obs),
        "ruleset_note": "Real gameplay evidence guides review targets; unverified OCR is not fact.",
    }


def select_exercise(owner_id: int, analysis: dict | None = None) -> dict:
    """Choose the next exercise from persistent adaptive curriculum priorities."""
    init()
    owner_id = int(owner_id)
    analysis = analysis or analyze_weaknesses(owner_id)
    ensure_curriculum(owner_id)
    rows = curriculum_rows(owner_id)
    with training.academy_conn() as conn:
        last_scenario = _meta_get(conn, owner_id, "last_scenario")
    weakness_by_scenario: dict[str, list[dict]] = {}
    for item in analysis.get("weaknesses") or []:
        weakness_by_scenario.setdefault(item["scenario"], []).append(item)
    scored = []
    for row in rows:
        scenario = row["scenario"]
        is_long = scenario == academy_sim.LONG_TERM_SCENARIO
        base = 20.0 if is_long else 5.0
        raw_items = weakness_by_scenario.get(scenario, [])
        # Count each weakness kind once per scenario, with its strongest entry.
        by_kind: dict[str, dict] = {}
        for item in raw_items:
            kind = item["kind"]
            if kind not in by_kind or float(item["priority"]) > float(by_kind[kind]["priority"]):
                by_kind[kind] = item
        weak_items = list(by_kind.values())
        weak_score = sum(float(item["priority"]) for item in weak_items)
        # Keep one high weakness from hiding every other weak area.
        weak_score = min(55.0, weak_score)
        attempts = int(row.get("attempts") or 0)
        failures = int(row.get("consecutive_failures") or 0)
        last_verdict = row.get("last_verdict")
        bonus = 0.0
        if attempts == 0:
            bonus += 25.0
        if last_verdict not in ("genuinely_improving", None):
            bonus += 10.0
        elif last_verdict == "genuinely_improving":
            bonus -= 10.0
        bonus += min(15.0, failures * 4.0)
        repetitions = int(row.get("repetitions") or 0)
        repetition_penalty = min(15.0, repetitions * 1.5)
        rotation = -12.0 if scenario == last_scenario else 0.0
        priority = round(base + weak_score + bonus + repetition_penalty + rotation, 2)
        priority = max(0.5, priority)
        scored.append({
            "scenario": scenario, "title": row["title"],
            "exercise_key": academy_sim.scenario_info(scenario).get("exercise_key")
            or academy_sim.scenario_info(scenario).get("key") or scenario,
            "objective": academy_sim.scenario_info(scenario).get("objective"),
            "category": academy_sim.scenario_info(scenario).get("category"),
            "is_long_term": is_long, "difficulty": row["difficulty"],
            "priority": priority, "attempts": attempts, "repetitions": repetitions,
            "consecutive_failures": failures, "last_verdict": last_verdict,
            "weaknesses": [{"kind": item["kind"], "reason": item["reason"]} for item in weak_items],
            "weakness_kinds": sorted({item["kind"] for item in weak_items}),
            "reason": ("priority from " + ", ".join(sorted({item["kind"] for item in weak_items}))
                       if weak_items else "lowest recent coverage and adaptive priority"),
        })
    scored.sort(key=lambda item: (-item["priority"],
                                  item["attempts"], item["scenario"]))
    chosen = scored[0]
    stamp = _now()
    with training.academy_conn() as conn:
        for item in scored:
            conn.execute("UPDATE curriculum SET priority = ?, updated_at = ? "
                         "WHERE owner_id = ? AND scenario = ?",
                         (item["priority"], stamp, owner_id, item["scenario"]))
    chosen["comparison"] = [{"scenario": item["scenario"], "priority": item["priority"],
                             "attempts": item["attempts"]} for item in scored[:5]]
    return chosen


# -------------------------------------------------------------------- strategies

def _choose_strategy(owner_id: int, scenario: str, state: dict, config: dict) -> dict:
    weights = policy.active_weights(int(owner_id), scenario)
    names = list(academy_sim.STRATEGY_NAMES)
    if weights:
        names.append(academy_sim.LEARNED_STRATEGY)
    comparison = academy_sim.compare_strategies(
        state, names, turns=int(config.get("strategy_compare_turns") or 4), weights=weights)
    best = comparison.get("chosen")
    selected = best["strategy"] if best else "balanced"
    with training.academy_conn() as conn:
        previous = _meta_get(conn, int(owner_id), f"strategy:{scenario}")
    if previous and previous != selected and best:
        for alt in comparison.get("alternatives") or []:
            if alt["strategy"] == previous and \
                    float(alt["combined_score"]) >= float(best["combined_score"]) - 2.0:
                selected = previous
                break
    comparison["selected"] = selected
    comparison["selected_label"] = academy_sim.STRATEGY_LABELS.get(selected, selected)
    with training.academy_conn() as conn:
        _meta_set(conn, int(owner_id), f"strategy:{scenario}", selected)
    return comparison


# -------------------------------------------------------------------- curriculum

def update_curriculum(owner_id: int, scenario: str, difficulty: str, assessment: dict,
                      score: float | None, objective: float | None,
                      iteration: int | None = None) -> dict:
    """Update adaptive curriculum. Difficulty grows only after genuine improvement."""
    init()
    owner_id = int(owner_id)
    ensure_curriculum(owner_id)
    stamp = _now()
    genuine = bool(assessment.get("genuine_improvement"))
    can_advance = bool(assessment.get("can_increase_difficulty"))
    verdict = assessment.get("verdict") or "unknown"
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM curriculum WHERE owner_id = ? AND scenario = ?",
                           (owner_id, scenario)).fetchone()
        old_difficulty = row["difficulty"] if row else difficulty
        attempts = int(row["attempts"] or 0) if row else 0
        repetitions = int(row["repetitions"] or 0) if row else 0
        new_difficulty = old_difficulty
        changed = False
        if genuine and can_advance and old_difficulty in DIFFICULTY_ORDER:
            index = DIFFICULTY_ORDER.index(old_difficulty)
            if index < len(DIFFICULTY_ORDER) - 1:
                new_difficulty = DIFFICULTY_ORDER[index + 1]
                changed = True
        failures = 0 if genuine else (int(row["consecutive_failures"] or 0) + 1 if row else 1)
        meta = _loads(row["meta_json"], {}) if row else {}
        meta["last_assessment_id"] = assessment.get("assessment_id")
        meta["iteration"] = iteration
        meta["advance_reason"] = (
            "Difficulty increased after independent supervisor genuine-improvement verdict."
            if changed else
            "Difficulty unchanged: repetition alone is not evidence of improvement."
            if not genuine else
            "Genuine improvement, but competence checks do not yet allow more complexity.")
        conn.execute(
            "UPDATE curriculum SET difficulty = ?, attempts = ?, repetitions = ?, "
            "best_score = ?, best_objective = ?, last_score = ?, last_objective = ?, "
            "last_verdict = ?, consecutive_failures = ?, updated_at = ?, meta_json = ? "
            "WHERE owner_id = ? AND scenario = ?",
            (new_difficulty, attempts + 1, repetitions + (1 if attempts > 0 else 0),
             max(float(score or 0.0), float(row["best_score"] or 0.0)) if row else float(score or 0.0),
             max(float(objective or 0.0), float(row["best_objective"] or 0.0)) if row else
             float(objective or 0.0), float(score or 0.0), float(objective or 0.0), verdict,
             failures, stamp, json.dumps(meta, default=str), owner_id, scenario))
        conn.execute("UPDATE curriculum SET last_trained_at = ? WHERE owner_id = ? AND scenario = ?",
                     (stamp, owner_id, scenario))
        _meta_set(conn, owner_id, "last_scenario", scenario)
        updated = conn.execute("SELECT * FROM curriculum WHERE owner_id = ? AND scenario = ?",
                               (owner_id, scenario)).fetchone()
    result = dict(updated)
    result["difficulty_changed"] = changed
    result["old_difficulty"] = old_difficulty
    result["new_difficulty"] = new_difficulty
    result["advance_reason"] = meta["advance_reason"]
    return result


def curriculum_text(owner_id: int) -> str:
    rows = curriculum_rows(owner_id)
    lines = ["ADAPTIVE CURRICULUM",
             "Priority uses mistakes, knowledge gaps, performance, assumptions, evidence, "
             "ruleset changes and failed objectives. Repetition alone does not raise difficulty.", ""]
    for row in sorted(rows, key=lambda item: (-float(item.get("priority") or 0), item["scenario"])):
        lines.append(
            f"- {row['title']} [{row['scenario']}] difficulty={row['difficulty']} "
            f"priority={row.get('priority')} attempts={row.get('attempts')} "
            f"repetitions={row.get('repetitions')} best={row.get('best_score')} "
            f"verdict={row.get('last_verdict') or 'none'} "
            f"failures={row.get('consecutive_failures')}")
    return "\n".join(lines)


# ---------------------------------------------------------------- one iteration

def _next_iteration_number(owner_id: int, cycle_id: int | None = None) -> int:
    with training.academy_conn() as conn:
        if cycle_id:
            row = conn.execute("SELECT COALESCE(MAX(iteration), 0) AS m FROM cycle_iteration "
                               "WHERE cycle_id = ?", (int(cycle_id),)).fetchone()
        else:
            row = conn.execute("SELECT COALESCE(MAX(iteration), 0) AS m FROM cycle_iteration "
                               "WHERE owner_id = ?", (int(owner_id),)).fetchone()
    return int(row["m"] or 0) + 1


def _iteration_dict(row) -> dict:
    data = dict(row)
    data["mistakes"] = _loads(data.get("mistakes_json"), {})
    data["weaknesses"] = _loads(data.get("weaknesses_json"), [])
    data["alternatives"] = _loads(data.get("alternatives_json"), [])
    data["metrics"] = _loads(data.get("metrics_json"), {})
    data["genuine_improvement"] = bool(data.get("genuine_improvement"))
    data["difficulty_changed"] = bool(data.get("difficulty_changed"))
    return data


def cycle_iterations(cycle_id: int | None = None, owner_id: int | None = None,
                     limit: int = 50) -> list[dict]:
    init()
    with training.academy_conn() as conn:
        if cycle_id is not None:
            rows = conn.execute("SELECT * FROM cycle_iteration WHERE cycle_id = ? "
                                "ORDER BY id DESC LIMIT ?", (int(cycle_id), int(limit))).fetchall()
        elif owner_id is not None:
            rows = conn.execute("SELECT * FROM cycle_iteration WHERE owner_id = ? "
                                "ORDER BY id DESC LIMIT ?", (int(owner_id), int(limit))).fetchall()
        else:
            rows = conn.execute("SELECT * FROM cycle_iteration ORDER BY id DESC LIMIT ?",
                                (int(limit),)).fetchall()
    return [_iteration_dict(row) for row in rows]


def run_iteration(owner_id: int, cycle_id: int | None = None, config: dict | None = None,
                  iteration: int | None = None, pause_event=None, stop_event=None) -> dict:
    """Run one complete autonomous cycle iteration and record all its evidence."""
    init()
    owner_id = int(owner_id)
    config = normalize_config(config or load_config_for(owner_id))
    campaign = ensure_long_term_campaign(owner_id)
    owner_id = int(campaign["id"])
    iteration = int(iteration) if iteration is not None else _next_iteration_number(owner_id, cycle_id)
    started = time.perf_counter()
    cpu_before = float((reliability.process_stats() or {}).get("cpu_seconds") or 0.0)
    analysis = analyze_weaknesses(owner_id)
    selection = select_exercise(owner_id, analysis)
    scenario = selection["scenario"]
    difficulty = selection["difficulty"]
    exercise_key = selection["exercise_key"]
    is_long = scenario == academy_sim.LONG_TERM_SCENARIO
    # State used to compare alternative strategies.
    if is_long:
        current_campaign = ensure_long_term_campaign(owner_id)
        if current_campaign.get("status") == "completed" or \
                int((current_campaign.get("summary") or {}).get("turn") or 0) >= academy_sim.LONG_TERM_TURNS:
            current_campaign = _next_generation(owner_id)
        plan_state = current_campaign.get("state") or academy_sim.long_term_state()
    else:
        plan_state = academy_sim.new_state(scenario, difficulty, _next_seed(owner_id))
    comparison = _choose_strategy(owner_id, scenario, plan_state, config)
    strategy = comparison.get("selected") or "balanced"
    policy_weights = (policy.active_weights(owner_id, scenario)
                      if strategy == academy_sim.LEARNED_STRATEGY else None)
    speed = config["speed"]
    if is_long:
        run_info = _run_long_term_turns(
            owner_id, int(config["long_term_turns"]), strategy, speed,
            pause_event=pause_event, stop_event=stop_event, weights=policy_weights)
        tcid = int(run_info["training_campaign_id"])
        state = run_info["state"]
        lt_id = int(run_info["long_term_campaign_id"])
    else:
        seed = _next_seed(owner_id)
        registry = training.create_training_campaign(
            f"Cycle {iteration}: {selection['title']}", scenario, difficulty, seed)
        tcid = int(registry["id"])
        training.run_turns(
            tcid, turns=min(int(config["exercise_turns"]),
                            int(academy_sim.scenario_info(scenario).get("override", {}).get(
                                "max_turns", academy_sim.DEFAULT_TURNS))),
            speed=speed, strategy=strategy, pause_event=pause_event, stop_event=stop_event,
            mode="autonomous", weights=policy_weights)
        state = training.load_state(tcid)
        lt_id = None
    if stop_event is not None and stop_event.is_set():
        checkpoint = training.save_checkpoint(tcid, name=f"cycle-{cycle_id or 0}-interrupted-{iteration}")
        if is_long:
            save_long_term_state(lt_id, state, checkpoint=True)
        return {"interrupted": True, "iteration": iteration, "scenario": scenario,
                "difficulty": difficulty, "strategy": strategy, "training_campaign_id": tcid,
                "long_term_campaign_id": lt_id, "checkpoint": checkpoint,
                "note": "Stopped during execution; state and checkpoint are saved for resume."}

    # Independent baseline and two fresh unseen evaluation seeds.
    baseline = supervisor.ensure_baseline(owner_id, scenario, difficulty,
                                          turns=int(config["eval_turns"]))
    eval_rows = []
    for index in range(int(config["unseen_evaluations"])):
        eval_seed = _next_seed(owner_id)
        eval_rows.append(supervisor.run_unseen_evaluation(
            owner_id, scenario, eval_seed, strategy=strategy, difficulty=difficulty,
            turns=int(config["eval_turns"])))
    seeds = [int(row.get("seed")) for row in eval_rows if row.get("seed") is not None]
    # Record lessons, submit findings to the independent supervisor and promote
    # only validated strategic lessons.
    lessons_before = len(learning.lessons(tcid))
    try:
        learning.extract_lessons(tcid, min_evidence=int(config["lesson_min_evidence"]))
    except Exception:                         # noqa: BLE001 - lesson recording must not stop cycle
        pass
    lessons_after = len(learning.lessons(tcid))
    promote = bool(config.get("promote_ready"))
    try:
        supervisor_report = supervisor.supervise(tcid, promote_ready=promote, owner_id=owner_id)
    except Exception as exc:                  # noqa: BLE001
        supervisor_report = {"error": str(exc)}
    assessment = supervisor.assess_agent(
        owner_id, exercise_campaign_id=tcid, scenario=scenario, state=state,
        strategy=strategy, difficulty=difficulty)
    previous_verdict = None
    with training.academy_conn() as conn:
        previous_verdict = _meta_get(conn, owner_id, "last_verdict")
    current_score = assessment.get("history", {}).get("current_score")
    current_objective = assessment.get("history", {}).get("current_objective")
    curriculum = update_curriculum(owner_id, scenario, difficulty, assessment,
                                   current_score, current_objective, iteration)
    with training.academy_conn() as conn:
        _meta_set(conn, owner_id, "last_verdict", assessment.get("verdict"))
    # Learn from experience: refine the linear action-value policy for this scenario.
    policy_update = None
    if config.get("train_policy", True):
        try:
            policy_update = policy.train_scenario(
                owner_id, scenario, difficulty,
                generations=int(config.get("policy_generations") or 4),
                episodes=int(config.get("policy_episodes") or 4),
                replay_updates=int(config.get("policy_replay_updates") or 80),
                validation_episodes=int(config.get("policy_validation_episodes") or 3),
                turns=int(config.get("policy_turns") or 12))
        except Exception as exc:              # noqa: BLE001 - learning must not stop the cycle
            policy_update = {"error": f"{type(exc).__name__}: {exc}"}
    # Automatic checkpoint after the iteration.
    checkpoint_name = None
    checkpoint = None
    if iteration % int(config["checkpoint_every"]) == 0:
        try:
            checkpoint = training.save_checkpoint(
                tcid, name=f"auto-cycle-{cycle_id or 0}-iter-{iteration}")
            checkpoint_name = f"auto-cycle-{cycle_id or 0}-iter-{iteration}"
            if is_long:
                save_long_term_state(lt_id, state, checkpoint=True)
        except Exception as exc:              # noqa: BLE001
            checkpoint = {"error": str(exc)}
    duration = round(max(0.0001, time.perf_counter() - started), 4)
    cpu_after = float((reliability.process_stats() or {}).get("cpu_seconds") or 0.0)
    cpu_used = round(max(0.0, cpu_after - cpu_before), 4)
    stats = reliability.process_stats() or {}
    ram_mb = round(float(stats.get("working_set_mb") or 0.0), 2)
    peak_ram = round(float(stats.get("peak_working_set_mb") or ram_mb), 2)
    db = database_metrics()
    energy_label = f"{'accelerated' if speed == 'accelerated' else 'normal'} simulation"
    before_verdict = previous_verdict
    metrics = {
        "duration_s": duration, "cpu_seconds": cpu_used, "ram_mb": ram_mb,
        "peak_ram_mb": peak_ram, "database_mb": db["total_mb"],
        "database_bytes": db["total_bytes"], "campaign_files": db["campaign_files"],
        "speed": speed, "energy_label": energy_label,
        "lessons_before": lessons_before, "lessons_after": lessons_after,
        "lessons_recorded": max(0, lessons_after - lessons_before),
        "evidence_review": analysis.get("evidence_review"),
        "ruleset_changed": analysis.get("ruleset_changed"),
        "supervisor_verdict": assessment.get("verdict"),
        "supervisor_blockers": assessment.get("blockers") or [],
        "promoted_count": len((supervisor_report or {}).get("promoted") or []),
        "strategy_comparison": comparison.get("alternatives"),
        "curriculum_priority": selection.get("priority"),
        "weaknesses_count": len(analysis.get("weaknesses") or []),
        "iterations_since_start": iteration,
        "policy_update": ({key: policy_update.get(key) for key in
                           ("improved", "promoted", "active_version", "duration_s",
                            "validation_before", "validation_after")}
                          if isinstance(policy_update, dict) and "error" not in policy_update
                          else policy_update),
    }
    with training.academy_conn() as conn:
        cur = conn.execute(
            "INSERT INTO cycle_iteration (cycle_id, owner_id, iteration, scenario, difficulty, "
            "strategy, exercise_key, baseline_score, current_score, unseen_seed_1, unseen_seed_2, "
            "exercise_campaign_id, score_delta, objective_delta, verdict, genuine_improvement, "
            "genuine_before, difficulty_changed, new_difficulty, supervisor_assessment_id, "
            "mistakes_json, weaknesses_json, alternatives_json, long_term_campaign_id, checkpoint, "
            "duration_s, cpu_seconds, ram_mb, peak_ram_mb, energy_label, metrics_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(cycle_id) if cycle_id else 0, owner_id, iteration, scenario, difficulty, strategy,
             exercise_key, baseline.get("baseline_score") if baseline else None, current_score,
             seeds[0] if len(seeds) > 0 else None, seeds[1] if len(seeds) > 1 else None, tcid,
             assessment.get("score_delta"), assessment.get("objective_delta"),
             assessment.get("verdict"), 1 if assessment.get("genuine_improvement") else 0,
             before_verdict, 1 if curriculum.get("difficulty_changed") else 0,
             curriculum.get("new_difficulty"), assessment.get("assessment_id"),
             json.dumps(assessment.get("repeated_mistakes") or {}),
             json.dumps([{"kind": item["kind"], "scenario": item.get("scenario"),
                          "reason": item.get("reason")}
                         for item in analysis.get("weaknesses") or []], default=str),
             json.dumps([{"strategy": alt["strategy"], "combined_score": alt.get("combined_score"),
                          "score": alt.get("score"), "objective": alt.get("objective_progress"),
                          "mistakes": alt.get("mistake_count"), "chosen": alt.get("chosen")}
                         for alt in comparison.get("alternatives") or []], default=str),
             lt_id, checkpoint_name, duration, cpu_used, ram_mb, peak_ram, energy_label,
             json.dumps(metrics, default=str), _now()))
        iter_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM cycle_iteration WHERE id = ?", (iter_id,)).fetchone()
    result = _iteration_dict(row)
    result.update({
        "iteration_id": iter_id, "selection": selection, "comparison": comparison,
        "assessment": assessment, "curriculum": curriculum,
        "supervisor": {"verdict": assessment.get("verdict"),
                       "promoted": len((supervisor_report or {}).get("promoted") or []),
                       "run_id": (supervisor_report or {}).get("run_id"),
                       "text": (supervisor_report or {}).get("text", "")[:4000]},
        "long_term": long_term_summary(lt_id) if lt_id else None,
    })
    return result


def load_config_for(owner_id: int) -> dict:
    return get_config(owner_id)


def run_one_iteration(owner_id: int | None = None, config: dict | None = None) -> dict:
    """Run one cycle iteration synchronously (UI button and tests)."""
    init()
    if _thread_alive():
        return {"refused": True, "reason": "A continuous learning worker is already active."}
    campaign = ensure_long_term_campaign(owner_id)
    owner_id = int(campaign["id"])
    merged = get_config(owner_id)
    merged.update(config or {})
    return run_iteration(owner_id, cycle_id=None, config=merged)


# -------------------------------------------------------------- cycle records

def _cycle_dict(row) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    data["config"] = normalize_config(_loads(data.get("config_json"), {}))
    return data


def get_cycle(cycle_id: int) -> dict | None:
    init()
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM learning_cycle WHERE id = ?", (int(cycle_id),)).fetchone()
    return _cycle_dict(row)


def latest_cycle(owner_id: int | None = None) -> dict | None:
    init()
    with training.academy_conn() as conn:
        if owner_id is None:
            row = conn.execute("SELECT * FROM learning_cycle ORDER BY id DESC LIMIT 1").fetchone()
        else:
            row = conn.execute("SELECT * FROM learning_cycle WHERE owner_id = ? "
                               "ORDER BY id DESC LIMIT 1", (int(owner_id),)).fetchone()
    return _cycle_dict(row)


def threads_named(name: str = CYCLE_THREAD_NAME) -> list:
    return [t for t in threading.enumerate() if t.name == name and t.is_alive()]


def _thread_alive() -> bool:
    with _LOCK:
        thread = _ACTIVE.get("thread")
        if thread is not None and thread.is_alive():
            return True
    return any(t.is_alive() for t in threads_named())


def _update_cycle(cycle_id: int, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    keys = ", ".join(f"{key} = ?" for key in fields)
    values = list(fields.values()) + [int(cycle_id)]
    with training.academy_conn() as conn:
        conn.execute(f"UPDATE learning_cycle SET {keys} WHERE id = ?", values)


def daily_work_seconds() -> float:
    init()
    today = datetime.now(timezone.utc).date().isoformat()
    with training.academy_conn() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(duration_s), 0) AS total FROM cycle_iteration WHERE created_at LIKE ?",
            (today + "%",)).fetchone()
    return float(row["total"] or 0.0)


def cycle_metrics(cycle_id: int | None = None, owner_id: int | None = None) -> dict:
    """Measured workload, improvement and database growth for a cycle or owner."""
    init()
    rows = cycle_iterations(cycle_id=cycle_id, owner_id=owner_id, limit=2000)
    rows = list(reversed(rows))
    cycle = get_cycle(cycle_id) if cycle_id else None
    total_duration = round(sum(float(r.get("duration_s") or 0.0) for r in rows), 3)
    total_cpu = round(sum(float(r.get("cpu_seconds") or 0.0) for r in rows), 3)
    peak_ram = max([float(r.get("peak_ram_mb") or 0.0) for r in rows] + [0.0])
    genuine = sum(1 for r in rows if r.get("genuine_improvement"))
    changed = sum(1 for r in rows if r.get("difficulty_changed"))
    verdicts: dict[str, int] = {}
    for row in rows:
        verdict = row.get("verdict") or "unknown"
        verdicts[verdict] = verdicts.get(verdict, 0) + 1
    db = database_metrics()
    db_start = (cycle or {}).get("db_start_bytes")
    deltas = [float(r.get("score_delta") or 0.0) for r in rows
              if r.get("score_delta") is not None]
    obj_deltas = [float(r.get("objective_delta") or 0.0) for r in rows
                  if r.get("objective_delta") is not None]
    return {
        "cycle_id": cycle_id, "owner_id": owner_id, "iterations": len(rows),
        "total_duration_s": total_duration, "total_cpu_seconds": total_cpu,
        "avg_iteration_s": round(total_duration / len(rows), 3) if rows else 0.0,
        "avg_cpu_percent_of_wall": round(total_cpu / total_duration * 100.0, 1)
        if total_duration > 0 else 0.0,
        "avg_cpu_percent_of_total": round(total_cpu / total_duration * 100.0
                                          / float(os.cpu_count() or 1), 2)
        if total_duration > 0 else 0.0,
        "peak_ram_mb": round(peak_ram, 2),
        "checkpoints": sum(1 for r in rows if r.get("checkpoint")),
        "genuine_improvements": genuine, "difficulty_changes": changed,
        "verdicts": verdicts, "avg_score_delta": round(sum(deltas) / len(deltas), 2)
        if deltas else 0.0,
        "avg_objective_delta": round(sum(obj_deltas) / len(obj_deltas), 2) if obj_deltas else 0.0,
        "lessons_recorded": sum(int((r.get("metrics") or {}).get("lessons_recorded") or 0)
                                for r in rows),
        "database": db, "db_growth_bytes": (db["total_bytes"] - int(db_start))
        if db_start is not None else None,
        "db_growth_mb": round((db["total_bytes"] - int(db_start)) / (1024 * 1024), 3)
        if db_start is not None else None,
        "cycle_status": (cycle or {}).get("status"),
        "threads_named_cycle": len(threads_named()),
    }


def cycle_status(cycle_id: int | None = None, owner_id: int | None = None) -> dict:
    """Current continuous-learning status and duplicate-worker protection state."""
    init()
    if cycle_id is not None:
        cycle = get_cycle(cycle_id)
    else:
        cycle = latest_cycle(owner_id)
    alive = _thread_alive()
    if cycle is None:
        manual = cycle_iterations(owner_id=owner_id, limit=5) if owner_id is not None \
            else cycle_iterations(limit=5)
        note = "No continuous learning cycle exists yet."
        if manual:
            note += (f" {len(manual)} manual iteration(s) are recorded; use Start continuous "
                     "training for the persistent cycle.")
        return {"cycle": None, "active": False, "thread_alive": alive,
                "thread_name": CYCLE_THREAD_NAME, "worker_count": len(threads_named()),
                "setting_active": bool(training.get_setting("autonomous_cycle_active", False)),
                "manual_iterations": len(manual),
                "note": note}
    running_alive = bool(alive and _ACTIVE.get("cycle_id") == cycle["id"])
    note = {
        "running": "Continuous training is running." if running_alive
        else "Cycle is marked running but no live worker owns it; recover it.",
        "paused": "Continuous training is paused." + ("" if running_alive else
                                                      " Worker is not live; use Resume to start it."),
        "stopping": "Continuous training is stopping.",
        "stopped": "Continuous training is stopped.",
        "completed": "Continuous training reached its run limit.",
        "daily_limit": "Daily training workload limit reached; training waits until tomorrow.",
        "interrupted": "Continuous training was interrupted; checkpoint state is available for recovery.",
        "recovering": "Continuous training recovery is in progress.",
    }.get(cycle["status"], cycle["status"])
    return {
        "cycle": cycle, "active": running_alive, "thread_alive": alive,
        "thread_name": CYCLE_THREAD_NAME, "worker_count": len(threads_named()),
        "setting_active": bool(training.get_setting("autonomous_cycle_active", False)),
        "live_cycle_id": _ACTIVE.get("cycle_id"),
        "daily_work_seconds": round(daily_work_seconds(), 2),
        "idle_seconds": idle_seconds(), "note": note,
        "duplicate_worker_prevented": True,
        "database": database_metrics(),
    }


# ----------------------------------------------------------- continuous runner

def _set_active(cycle_id, owner_id, thread, pause_event, stop_event) -> None:
    with _LOCK:
        _ACTIVE.update({"thread": thread, "cycle_id": cycle_id, "owner_id": owner_id,
                        "pause_event": pause_event, "stop_event": stop_event})


def _clear_active(thread=None) -> None:
    with _LOCK:
        if thread is None or _ACTIVE.get("thread") is thread:
            _ACTIVE.update({"thread": None, "cycle_id": None, "owner_id": None,
                            "pause_event": None, "stop_event": None})


def recover_stale_cycles(owner_id: int | None = None) -> list[dict]:
    """Mark abandoned active cycles as interrupted. Does not start a worker."""
    init()
    live_id = _ACTIVE.get("cycle_id") if _thread_alive() else None
    with training.academy_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM learning_cycle WHERE status IN ('running','paused','stopping') "
            "ORDER BY id").fetchall()
    recovered = []
    for row in rows:
        if live_id is not None and int(row["id"]) == int(live_id):
            continue
        if owner_id is not None and int(row["owner_id"]) != int(owner_id):
            continue
        checkpoint = cycle_iterations(cycle_id=int(row["id"]), limit=1)
        cp_name = checkpoint[0]["checkpoint"] if checkpoint else None
        note = ("Recovered after unexpected shutdown. State, curriculum and last checkpoint are "
                "preserved; use Resume to continue.")
        with training.academy_conn() as conn:
            conn.execute("UPDATE learning_cycle SET status = 'interrupted', updated_at = ?, "
                         "last_note = ?, wait_reason = ? WHERE id = ?",
                         (_now(), note, "interrupted_recovered", int(row["id"])))
        item = get_cycle(int(row["id"])) or {}
        item["checkpoint"] = cp_name
        item["recovered"] = True
        recovered.append(item)
    if recovered:
        training.set_setting("autonomous_cycle_active", False)
    return recovered


def recover_cycles(owner_id: int | None = None, resume: bool = False) -> dict:
    """Recover interrupted cycles; optionally resume the latest one."""
    init()
    recovered = recover_stale_cycles(owner_id)
    result = {"recovered": recovered, "count": len(recovered), "resumed": False}
    if resume and recovered:
        latest = recovered[-1]
        resumed = resume_cycle(cycle_id=latest["id"])
        result["resume"] = resumed
        result["resumed"] = bool(resumed.get("resumed"))
    return result


def _cycle_loop(cycle_id: int, owner_id: int, config: dict, pause_event, stop_event) -> None:
    thread = threading.current_thread()
    training.set_setting("autonomous_cycle_active", True)
    try:
        try:
            training.set_low_priority()
        except Exception:                     # noqa: BLE001
            pass
        while True:
            row = get_cycle(cycle_id)
            if row is None:
                break
            if stop_event.is_set() or row["status"] in ("stopping", "stopped", "interrupted"):
                break
            if row["status"] == "paused":
                pause_event.wait(0.1)
                continue
            if row["status"] != "running":
                break
            # Max daily workload.
            used_seconds = daily_work_seconds()
            if used_seconds >= float(config["max_daily_minutes"]) * 60.0:
                _update_cycle(cycle_id, status="daily_limit", wait_reason="daily_limit",
                              last_note="Daily training workload limit reached; training stops "
                                        "until the next UTC day.", stopped_at=_now())
                break
            # Train only while idle.
            if config["train_only_when_idle"]:
                idle = idle_seconds()
                if idle is None:
                    _update_cycle(cycle_id, wait_reason="idle_not_measurable",
                                  last_note="Idle detection is not available on this platform; "
                                            "waiting. Turn off 'Train only while idle' to train.")
                    stop_event.wait(0.25)
                    continue
                if idle < float(config["idle_seconds"]):
                    _update_cycle(cycle_id, wait_reason="waiting_for_idle",
                                  last_note=f"Computer is busy (idle {idle:.0f}s < "
                                            f"{config['idle_seconds']:.0f}s); waiting.")
                    stop_event.wait(0.15)
                    continue
            # RAM guard.
            stats = reliability.process_stats() or {}
            ram_mb = float(stats.get("working_set_mb") or 0.0)
            if ram_mb > float(config["max_ram_mb"]):
                _update_cycle(cycle_id, wait_reason="ram_guard",
                              last_note=f"RAM use {ram_mb:.0f} MB is above the limit "
                                        f"{config['max_ram_mb']:.0f} MB; waiting before the next iteration.",
                              peak_ram_mb=max(float(row.get("peak_ram_mb") or 0.0), ram_mb))
                stop_event.wait(0.2)
                continue
            iterations = int(row.get("iterations") or 0)
            limit = int(config["max_iterations_per_run"])
            if limit and iterations >= limit:
                _update_cycle(cycle_id, status="completed", wait_reason="run_limit",
                              last_note=f"Run limit reached ({limit} iteration(s)).",
                              stopped_at=_now())
                break
            if config["base_delay_s"] > 0:
                stop_event.wait(float(config["base_delay_s"]))
            row = get_cycle(cycle_id)
            if row is None or row["status"] != "running" or stop_event.is_set():
                continue
            _update_cycle(cycle_id, wait_reason="", last_note="Running one learning iteration.")
            result = run_iteration(owner_id, cycle_id=cycle_id, config=config,
                                   iteration=iterations + 1, pause_event=pause_event,
                                   stop_event=stop_event)
            if result.get("interrupted"):
                _update_cycle(cycle_id, last_note=result.get("note"),
                              wait_reason="stopped_during_iteration")
                break
            metrics = result.get("metrics") or {}
            new_iterations = iterations + 1
            checkpoint_count = int(row.get("checkpoints") or 0) + (1 if result.get("checkpoint") else 0)
            peak = max(float(row.get("peak_ram_mb") or 0.0), float(metrics.get("peak_ram_mb") or 0.0))
            _update_cycle(
                cycle_id, iterations=new_iterations, last_iteration_at=_now(),
                last_note=(f"Iteration {new_iterations}: {result.get('scenario')} "
                           f"[{result.get('difficulty')}] strategy {result.get('strategy')} | "
                           f"supervisor verdict {result.get('verdict')}"),
                checkpoints=checkpoint_count,
                cpu_seconds=round(float(row.get("cpu_seconds") or 0.0)
                                  + float(metrics.get("cpu_seconds") or 0.0), 3),
                peak_ram_mb=peak, wait_reason="",
                last_error="")
            # CPU duty-cycle guard: keep average CPU use below the configured limit.
            duration = float(metrics.get("duration_s") or 0.0)
            cpu_used = float(metrics.get("cpu_seconds") or 0.0)
            if duration > 0 and cpu_used > 0:
                # max_cpu_percent is a share of total system CPU capacity by default.
                # One Python worker can use at most one core, so on a 16-thread machine
                # its single-core wall figure must be divided by the CPU count.
                cpus = float(os.cpu_count() or 1)
                basis = str(config.get("cpu_limit_basis") or "total_system")
                capacity = cpus if basis == "total_system" else 1.0
                cpu_percent = (cpu_used / duration * 100.0) / capacity
                if cpu_percent > float(config["max_cpu_percent"]):
                    target_wall = cpu_used / ((float(config["max_cpu_percent"]) / 100.0) * capacity)
                    pause_for = min(120.0, max(0.0, target_wall - duration))
                    _update_cycle(cycle_id, wait_reason="cpu_guard",
                                  last_note=f"CPU guard: iteration used {cpu_percent:.2f}% of "
                                            f"{basis.replace('_', ' ')} capacity; "
                                            f"waiting {pause_for:.1f}s to protect game performance.")
                    deadline = time.perf_counter() + pause_for
                    while time.perf_counter() < deadline and not stop_event.is_set():
                        if get_cycle(cycle_id)["status"] != "running":
                            break
                        stop_event.wait(min(0.1, max(0.0, deadline - time.perf_counter())))
            if float(config["iteration_sleep_s"]) > 0:
                deadline = time.perf_counter() + float(config["iteration_sleep_s"])
                while time.perf_counter() < deadline and not stop_event.is_set():
                    if get_cycle(cycle_id)["status"] != "running":
                        break
                    stop_event.wait(min(0.1, max(0.0, deadline - time.perf_counter())))
            # Apply retention periodically during long runs so databases stay bounded.
            if new_iterations % 25 == 0:
                try:
                    from . import maintenance
                    maintenance.run_retention()
                except Exception:             # noqa: BLE001 - retention must not stop training
                    pass
        # End of loop: set a clean terminal status if the loop ended by itself.
        row = get_cycle(cycle_id)
        if row and row["status"] in ("running", "stopping"):
            final = "stopped" if stop_event.is_set() or row["status"] == "stopping" else "stopped"
            _update_cycle(cycle_id, status=final, stopped_at=_now(), wait_reason="stopped",
                          last_note="Continuous training stopped cleanly.")
    except Exception as exc:                  # noqa: BLE001 - report, do not kill app
        _update_cycle(cycle_id, status="interrupted", last_error=str(exc),
                      wait_reason="worker_error",
                      last_note=f"Worker error: {exc}. Use Recover after fixing the cause.")
    finally:
        with training.academy_conn() as conn:
            row = conn.execute("SELECT status FROM learning_cycle WHERE id = ?",
                               (int(cycle_id),)).fetchone()
        if row and row["status"] in ("running", "stopping"):
            _update_cycle(cycle_id, status="stopped", stopped_at=_now())
        training.set_setting("autonomous_cycle_active", False)
        _clear_active(thread)


def start_cycle(owner_id: int | None = None, config: dict | None = None) -> dict:
    """Start continuous training in one background worker named lwc-academy-cycle."""
    init()
    with _LOCK:
        if _thread_alive():
            return {"started": False, "reason": "A continuous learning worker is already active; "
                                                "duplicate workers are prevented.",
                    "cycle_id": _ACTIVE.get("cycle_id")}
        campaign = ensure_long_term_campaign(owner_id)
        owner_id = int(campaign["id"])
        stale = recover_stale_cycles(owner_id)
        existing = latest_cycle(owner_id)
        if existing and existing["status"] in ("paused", "interrupted"):
            return {"started": False, "cycle_id": existing["id"],
                    "reason": f"Cycle {existing['id']} is {existing['status']}; use Resume to continue "
                              "from its checkpoint or Stop it first."}
        merged = get_config(owner_id)
        merged.update(config or {})
        normalized = normalize_config(merged)
        stamp = _now()
        db = database_metrics()
        with training.academy_conn() as conn:
            cur = conn.execute(
                "INSERT INTO learning_cycle (owner_id, status, goal, config_json, started_at, "
                "updated_at, last_note, db_start_bytes, thread_name) VALUES (?,?,?,?,?,?,?,?,?)",
                (owner_id, "running", normalized["goal"], json.dumps(normalized), stamp, stamp,
                 "Continuous learning cycle started.", db["total_bytes"], CYCLE_THREAD_NAME))
            cycle_id = int(cur.lastrowid)
        pause_event = threading.Event()
        stop_event = threading.Event()
        thread = threading.Thread(target=_cycle_loop, args=(cycle_id, owner_id, normalized,
                                                            pause_event, stop_event),
                                  name=CYCLE_THREAD_NAME, daemon=True)
        _set_active(cycle_id, owner_id, thread, pause_event, stop_event)
        training.set_setting("autonomous_cycle_active", True)
        try:
            thread.start()
        except Exception as exc:              # noqa: BLE001
            training.set_setting("autonomous_cycle_active", False)
            _clear_active(thread)
            _update_cycle(cycle_id, status="interrupted", last_error=str(exc), last_note=str(exc))
            return {"started": False, "cycle_id": cycle_id, "reason": str(exc)}
    return {"started": True, "cycle_id": cycle_id, "owner_id": owner_id, "config": normalized,
            "thread_name": CYCLE_THREAD_NAME, "recovered_stale": len(stale),
            "message": "Continuous training started in one low-priority background worker."}


def pause_cycle(cycle_id: int | None = None, owner_id: int | None = None) -> dict:
    """Pause the active cycle; it keeps state and resumes from the same point."""
    init()
    cycle = get_cycle(cycle_id) if cycle_id else latest_cycle(owner_id)
    if cycle is None:
        return {"paused": False, "reason": "No learning cycle exists."}
    with _LOCK:
        if int(_ACTIVE.get("cycle_id") or 0) == int(cycle["id"]) and _ACTIVE.get("pause_event"):
            _ACTIVE["pause_event"].set()
        _update_cycle(int(cycle["id"]), status="paused", wait_reason="paused",
                      last_note="Continuous training paused; state is preserved.")
    return {"paused": True, "cycle_id": cycle["id"], "status": "paused"}


def resume_cycle(cycle_id: int | None = None, owner_id: int | None = None,
                 config: dict | None = None) -> dict:
    """Resume a paused or interrupted cycle, or restart its worker from checkpoint state."""
    init()
    with _LOCK:
        cycle = get_cycle(cycle_id) if cycle_id else latest_cycle(owner_id)
        if cycle is None:
            return {"resumed": False, "reason": "No paused or interrupted cycle exists."}
        cid = int(cycle["id"])
        if _thread_alive():
            if int(_ACTIVE.get("cycle_id") or 0) == cid:
                if _ACTIVE.get("pause_event"):
                    _ACTIVE["pause_event"].clear()
                _update_cycle(cid, status="running", wait_reason="",
                              last_note="Continuous training resumed.")
                return {"resumed": True, "cycle_id": cid, "status": "running"}
            return {"resumed": False,
                    "reason": "Another continuous learning worker is active; duplicate prevented."}
        if cycle["status"] not in ("paused", "interrupted"):
            return {"resumed": False, "cycle_id": cid,
                    "reason": f"Cycle is {cycle['status']}; only paused or interrupted cycles resume."}
        saved = cycle.get("config") or DEFAULT_CONFIG
        saved.update(config or {})
        normalized = normalize_config(saved)
        pause_event = threading.Event()
        stop_event = threading.Event()
        thread = threading.Thread(target=_cycle_loop, args=(cid, int(cycle["owner_id"]),
                                                            normalized, pause_event, stop_event),
                                  name=CYCLE_THREAD_NAME, daemon=True)
        _set_active(cid, int(cycle["owner_id"]), thread, pause_event, stop_event)
        training.set_setting("autonomous_cycle_active", True)
        _update_cycle(cid, status="running", wait_reason="", last_error="",
                      last_note="Continuous training resumed from saved state/checkpoint.",
                      config_json=json.dumps(normalized))
        try:
            thread.start()
        except Exception as exc:              # noqa: BLE001
            training.set_setting("autonomous_cycle_active", False)
            _clear_active(thread)
            _update_cycle(cid, status="interrupted", last_error=str(exc))
            return {"resumed": False, "cycle_id": cid, "reason": str(exc)}
    return {"resumed": True, "cycle_id": cid, "status": "running",
            "thread_name": CYCLE_THREAD_NAME, "iterations": int(cycle.get("iterations") or 0)}


def stop_cycle(cycle_id: int | None = None, owner_id: int | None = None,
               timeout: float = 5.0) -> dict:
    """Stop continuous training and its single worker."""
    init()
    cycle = get_cycle(cycle_id) if cycle_id else latest_cycle(owner_id)
    if cycle is None:
        return {"stopped": True, "reason": "No learning cycle exists."}
    cid = int(cycle["id"])
    thread = _ACTIVE.get("thread") if int(_ACTIVE.get("cycle_id") or 0) == cid else None
    if thread is not None and thread.is_alive():
        with _LOCK:
            if _ACTIVE.get("stop_event"):
                _ACTIVE["stop_event"].set()
            if _ACTIVE.get("pause_event"):
                _ACTIVE["pause_event"].clear()
        _update_cycle(cid, status="stopping", wait_reason="stopping",
                      last_note="Continuous training is stopping.")
        thread.join(timeout=max(0.1, float(timeout)))
    alive = bool(thread is not None and thread.is_alive())
    if not alive:
        with training.academy_conn() as conn:
            row = conn.execute("SELECT status FROM learning_cycle WHERE id = ?", (cid,)).fetchone()
        if row and row["status"] in ("running", "paused", "stopping"):
            _update_cycle(cid, status="stopped", stopped_at=_now(), wait_reason="stopped",
                          last_note="Continuous training stopped.")
        training.set_setting("autonomous_cycle_active", False)
        if _ACTIVE.get("thread") is thread:
            _clear_active(thread)
    return {"stopped": not alive, "cycle_id": cid, "thread_alive": alive,
            "status": get_cycle(cid)["status"] if get_cycle(cid) else None}


def shutdown_cycles(timeout: float = 3.0) -> None:
    """Stop the cycle worker cleanly on application close."""
    cycle = get_cycle(_ACTIVE.get("cycle_id")) if _ACTIVE.get("cycle_id") else None
    if cycle is not None:
        stop_cycle(cycle_id=cycle["id"], timeout=timeout)
    else:
        thread = _ACTIVE.get("thread")
        if thread is not None and thread.is_alive():
            _ACTIVE.get("stop_event").set()
            thread.join(timeout=timeout)
        training.set_setting("autonomous_cycle_active", False)


def cycle_text(cycle_id: int | None = None, owner_id: int | None = None) -> str:
    status = cycle_status(cycle_id=cycle_id, owner_id=owner_id)
    cycle = status.get("cycle")
    metrics = cycle_metrics(cycle_id=cycle["id"]) if cycle else {}
    lines = ["CONTINUOUS INDEPENDENT LEARNING"]
    if not cycle:
        lines.append("No continuous cycle has run yet. Start continuous training or run one iteration.")
        rows = (cycle_iterations(owner_id=owner_id, limit=8) if owner_id is not None
                else cycle_iterations(limit=8))
        if rows:
            lines.append("")
            lines.append("RECORDED MANUAL ITERATIONS (no continuous cycle row yet)")
            for row in reversed(list(rows)):
                lines.append(
                    f"- #{row['iteration']} {row['scenario']} [{row['difficulty']}] "
                    f"strategy={row['strategy']} verdict={row['verdict']} "
                    f"genuine={'YES' if row['genuine_improvement'] else 'NO'} "
                    f"delta={row['score_delta']}/{row['objective_delta']} "
                    f"checkpoint={row['checkpoint'] or 'no'}")
            lines.append("")
            lines.append(f"Measured manual work: {metrics.get('iterations')} iteration(s), "
                         f"CPU {metrics.get('total_cpu_seconds')} s, peak RAM "
                         f"{metrics.get('peak_ram_mb')} MB, checkpoints {metrics.get('checkpoints')}")
        return "\n".join(lines)
    cfg = cycle.get("config") or {}
    lines.extend([
        f"Cycle #{cycle['id']} | Owner (long-term campaign) #{cycle['owner_id']} | "
        f"Status: {cycle['status']} | Worker live: {'YES' if status.get('active') else 'NO'}",
        f"{status.get('note')}",
        f"Thread: {cycle.get('thread_name')} | Active workers named {CYCLE_THREAD_NAME}: "
        f"{status.get('worker_count')} | Duplicate workers prevented: YES",
        f"Iterations: {cycle.get('iterations')} | Checkpoints: {cycle.get('checkpoints')} | "
        f"Last iteration: {cycle.get('last_iteration_at') or 'never'}",
        f"Goal: {cfg.get('goal')} | Speed: {cfg.get('speed')}",
        f"Limits: max CPU {cfg.get('max_cpu_percent')}% | max RAM {cfg.get('max_ram_mb')} MB | "
        f"max daily {cfg.get('max_daily_minutes')} min | idle-only: "
        f"{'YES' if cfg.get('train_only_when_idle') else 'NO'} "
        f"(idle now: {status.get('idle_seconds') if status.get('idle_seconds') is not None else 'not measurable'})",
        f"Daily workload used: {status.get('daily_work_seconds', 0):.2f}s | "
        f"wait reason: {cycle.get('wait_reason') or 'none'}",
        f"Last note: {cycle.get('last_note') or 'none'}",
        f"Last error: {cycle.get('last_error') or 'none'}",
        f"Measured: iterations {metrics.get('iterations')}, total CPU {metrics.get('total_cpu_seconds')}s, "
        f"peak RAM {metrics.get('peak_ram_mb')} MB, DB growth {metrics.get('db_growth_mb')} MB, "
        f"genuine improvements {metrics.get('genuine_improvements')}, "
        f"difficulty changes {metrics.get('difficulty_changes')}",
        "",
        "PIPELINE: evaluate knowledge -> identify weaknesses -> select exercise -> compare strategies "
        "-> execute offline -> evaluate outcomes -> identify mistakes -> independent supervisor -> "
        "record lessons -> checkpoint -> repeat",
        "SUPERVISOR: baseline, history, two unseen seeds, consistency, economy, objectives, repeated "
        "mistakes, overconfidence, knowledge quality. The training agent does not grade itself.",
    ])
    latest = cycle_iterations(cycle_id=cycle["id"], limit=8)
    if latest:
        lines.append("")
        lines.append("RECENT ITERATIONS")
        for row in latest:
            lines.append(
                f"- #{row['iteration']} {row['scenario']} [{row['difficulty']}] strategy={row['strategy']} "
                f"verdict={row['verdict']} genuine={'YES' if row['genuine_improvement'] else 'NO'} "
                f"delta={row['score_delta']}/{row['objective_delta']} "
                f"difficulty changed={'YES' if row['difficulty_changed'] else 'NO'} "
                f"checkpoint={row['checkpoint'] or 'no'}")
    return "\n".join(lines)


def system_stats() -> dict:
    stats = dict(reliability.process_stats() or {})
    stats["idle_seconds"] = idle_seconds()
    stats["database"] = database_metrics()
    stats["daily_work_seconds"] = round(daily_work_seconds(), 2)
    stats["cycle_active"] = _thread_alive()
    stats["worker_count"] = len(threads_named())
    stats["active_cycle_id"] = _ACTIVE.get("cycle_id")
    return stats
