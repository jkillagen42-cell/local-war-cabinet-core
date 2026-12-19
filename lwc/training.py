"""Training Academy storage, campaign controls, checkpoints and background runs.

Separate databases:
  <user_dir>/academy/academy.db                 registry, designations, lessons, knowledge
  <user_dir>/academy/campaigns/training_<id>.db one independent DB per training campaign
  <user_dir>/cabinet.db                         main Campaign Advisor data (never written here)

Training is offline, CPU-first and advisory. It never sends input to any game.
"""
from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import academy_sim, db, paths

DESIGNATIONS = ("main", "training", "observation_only")
DESIGNATION_LABELS = {"main": "Main campaign", "training": "Training campaign",
                      "observation_only": "Observation-only"}
STATUSES = ("idle", "running", "paused", "completed")
SPEEDS = academy_sim.SPEEDS
MIN_TURN_DELAY = 0.0
DEFAULT_NORMAL_DELAY = 0.4
EVIDENCE_READY = False  # no automated participation in this build

ACADEMY_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS training_campaign (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    scenario TEXT NOT NULL,
    difficulty TEXT NOT NULL DEFAULT 'normal',
    seed INTEGER,
    status TEXT NOT NULL DEFAULT 'idle',
    speed_mode TEXT NOT NULL DEFAULT 'normal',
    db_path TEXT NOT NULL,
    turn INTEGER NOT NULL DEFAULT 0,
    max_turns INTEGER NOT NULL DEFAULT 12,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_error TEXT,
    last_checkpoint_turn INTEGER,
    last_checkpoint_json TEXT
);
CREATE TABLE IF NOT EXISTS campaign_designation (
    campaign_id INTEGER PRIMARY KEY,
    designation TEXT NOT NULL DEFAULT 'main',
    authority TEXT NOT NULL DEFAULT 'advisory_only',
    note TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS academy_setting (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS lesson (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL,
    scenario TEXT,
    decision_kind TEXT,
    category TEXT,
    statement TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'experimental',
    confidence REAL NOT NULL DEFAULT 0.0,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    source_decisions TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    promoted_at TEXT,
    rolled_back_at TEXT,
    superseded_by INTEGER
);
CREATE TABLE IF NOT EXISTS lesson_revision (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    action TEXT NOT NULL,
    snapshot_json TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_validation',
    confidence REAL NOT NULL DEFAULT 0.0,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    source_refs TEXT,
    campaign_id INTEGER,
    lesson_id INTEGER,
    version INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    promoted_at TEXT,
    rolled_back_at TEXT
);
CREATE TABLE IF NOT EXISTS knowledge_revision (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    action TEXT NOT NULL,
    snapshot_json TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS supervisor_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    findings_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT
);
CREATE TABLE IF NOT EXISTS supervisor_finding (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL,
    run_id INTEGER,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'Medium',
    title TEXT NOT NULL,
    detail TEXT,
    evidence_json TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);
"""

CAMPAIGN_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    status TEXT NOT NULL DEFAULT 'idle',
    turn INTEGER NOT NULL DEFAULT 0,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turn INTEGER NOT NULL,
    kind TEXT NOT NULL,
    chosen_json TEXT,
    alternatives_json TEXT,
    reasoning TEXT,
    expected_json TEXT,
    actual_json TEXT,
    score REAL,
    outcome_status TEXT DEFAULT 'pending',
    mistakes_json TEXT,
    confidence REAL,
    lesson_id INTEGER,
    reassessment_json TEXT,
    reviewed_at TEXT,
    created_at TEXT NOT NULL,
    evaluated_at TEXT
);
CREATE TABLE IF NOT EXISTS event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turn INTEGER NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoint (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    turn INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    restored_at TEXT
);
CREATE TABLE IF NOT EXISTS exercise_result (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exercise_key TEXT NOT NULL,
    category TEXT,
    title TEXT,
    status TEXT,
    score REAL,
    turns INTEGER,
    turns_target INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT,
    speed TEXT,
    start_turn INTEGER,
    end_turn INTEGER,
    turns_run INTEGER,
    status TEXT,
    elapsed_seconds REAL,
    summary_json TEXT,
    started_at TEXT,
    ended_at TEXT
);
"""

DEFAULT_SETTINGS = {
    "cpu_first": "1",
    "low_priority_background": "1",
    "idle_gpu_only": "1",
    "gpu_inference_enabled": "0",
    "max_turns_per_run": "20",
    "max_background_workers": "1",
    "normal_turn_delay_s": str(DEFAULT_NORMAL_DELAY),
    "keep_checkpoints": "10",
}

_RUNNERS: dict[int, dict] = {}
_RUNNERS_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def academy_conn():
    conn = _connect(paths.academy_db_path())
    conn.executescript(ACADEMY_SCHEMA)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def campaign_conn(campaign_id: int):
    target = _campaign_db_path(campaign_id)
    conn = _connect(target)
    conn.executescript(CAMPAIGN_SCHEMA)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_academy() -> Path:
    with academy_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1')")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO academy_setting (key, value, updated_at) VALUES (?,?,?)",
                (key, value, _now()))
    return paths.academy_db_path()


def _registry_row(conn, campaign_id: int):
    return conn.execute("SELECT * FROM training_campaign WHERE id = ?",
                        (int(campaign_id),)).fetchone()


def _campaign_db_path(campaign_id: int) -> Path:
    with academy_conn() as conn:
        row = _registry_row(conn, campaign_id)
    if row is not None and row["db_path"]:
        return Path(row["db_path"])
    # A campaign DB only exists for registered campaigns.
    raise ValueError(f"Unknown training campaign {campaign_id}")


# ------------------------------------------------------------------ registry

def create_training_campaign(name: str = "Academy practice", scenario: str = "economic_development",
                             difficulty: str = "normal", seed: int | None = None) -> dict:
    init_academy()
    if scenario not in academy_sim.SCENARIOS:
        scenario = "economic_development"
    if difficulty not in academy_sim.DIFFICULTIES:
        difficulty = "normal"
    stamp = _now()
    with academy_conn() as conn:
        cur = conn.execute(
            "INSERT INTO training_campaign (name, scenario, difficulty, seed, status, speed_mode, "
            "db_path, turn, max_turns, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ((name or "Academy practice").strip()[:120], scenario, difficulty,
             int(seed) if seed is not None else None, "idle", "normal", "", 0,
             int(academy_sim.scenario_info(scenario).get("override", {}).get(
                 "max_turns", academy_sim.DEFAULT_TURNS)), stamp, stamp))
        cid = int(cur.lastrowid)
        target = paths.training_db_path(cid)
        conn.execute("UPDATE training_campaign SET db_path = ? WHERE id = ?", (str(target), cid))
    seed_value = int(seed) if seed is not None else 20261217 + cid
    state = academy_sim.new_state(scenario, difficulty, seed_value)
    with campaign_conn(cid) as conn:
        conn.execute("INSERT OR REPLACE INTO state (id, status, turn, state_json, updated_at) "
                     "VALUES (1, 'idle', 0, ?, ?)", (json.dumps(state), timestamp()))
    record_event(cid, "created", "Training campaign created",
                 {"scenario": scenario, "difficulty": difficulty, "database": str(target)})
    return get_training_campaign(cid)


def timestamp() -> str:
    return _now()


def get_training_campaign(campaign_id: int) -> dict | None:
    with academy_conn() as conn:
        row = _registry_row(conn, campaign_id)
    return _campaign_dict(row) if row else None


def _campaign_dict(row) -> dict:
    data = dict(row)
    scenario = academy_sim.SCENARIOS.get(data.get("scenario"), {})
    data["label"] = (f"{scenario.get('title', data.get('scenario'))}"
                     f" [{data.get('difficulty')}]")
    data["objective"] = scenario.get("objective", "")
    data["ruleset_id"] = scenario.get("ruleset_id", academy_sim.RULESET_ID)
    return data


def list_training_campaigns() -> list[dict]:
    init_academy()
    with academy_conn() as conn:
        rows = conn.execute("SELECT * FROM training_campaign ORDER BY id").fetchall()
    return [_campaign_dict(row) for row in rows]


def ensure_default_campaign() -> dict:
    rows = list_training_campaigns()
    if rows:
        return rows[0]
    return create_training_campaign("Academy practice", "economic_development", "normal")


def rename_training_campaign(campaign_id: int, name: str) -> dict:
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET name = ?, updated_at = ? WHERE id = ?",
                     ((name or "Academy practice").strip()[:120], _now(), int(campaign_id)))
    return get_training_campaign(campaign_id)


def set_campaign_status(campaign_id: int, status: str, error: str | None = None) -> None:
    if status not in STATUSES:
        return
    stamp = _now()
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET status = ?, last_error = ?, updated_at = ? "
                     "WHERE id = ?", (status, error, stamp, int(campaign_id)))
    try:
        with campaign_conn(campaign_id) as conn:
            conn.execute("UPDATE state SET status = ?, updated_at = ? WHERE id = 1",
                         (status, stamp))
    except Exception:                         # noqa: BLE001 - keep status call safe
        pass


# ----------------------------------------------------------------------- state

def load_state(campaign_id: int) -> dict:
    with campaign_conn(campaign_id) as conn:
        row = conn.execute("SELECT state_json FROM state WHERE id = 1").fetchone()
    if row is None:
        return recover_campaign(campaign_id)["state"]
    return json.loads(row["state_json"])


def save_state(campaign_id: int, state: dict, status: str | None = None) -> None:
    stamp = _now()
    current_status = status or _state_status(campaign_id)
    with campaign_conn(campaign_id) as conn:
        conn.execute(
            "INSERT INTO state (id, status, turn, state_json, updated_at) VALUES (1, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, turn=excluded.turn, "
            "state_json=excluded.state_json, updated_at=excluded.updated_at",
            (current_status, int(state.get("turn", 0)), json.dumps(state), stamp))
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET turn = ?, max_turns = ?, updated_at = ? "
                     "WHERE id = ?", (int(state.get("turn", 0)),
                                      int(state.get("max_turns", academy_sim.DEFAULT_TURNS)),
                                      stamp, int(campaign_id)))


def _state_status(campaign_id: int) -> str:
    try:
        with campaign_conn(campaign_id) as conn:
            row = conn.execute("SELECT status FROM state WHERE id = 1").fetchone()
        return row["status"] if row else "idle"
    except Exception:                         # noqa: BLE001
        return "idle"


def record_event(campaign_id: int, kind: str, title: str, detail: dict | None = None,
                 turn: int | None = None) -> int:
    if turn is None:
        try:
            turn = int(load_state(campaign_id).get("turn", 0))
        except Exception:                     # noqa: BLE001
            turn = 0
    with campaign_conn(campaign_id) as conn:
        cur = conn.execute(
            "INSERT INTO event (turn, kind, title, detail_json, created_at) VALUES (?,?,?,?,?)",
            (int(turn), kind, title, json.dumps(detail or {}, default=str), _now()))
        return int(cur.lastrowid)


def events(campaign_id: int, limit: int = 100) -> list[dict]:
    with campaign_conn(campaign_id) as conn:
        rows = conn.execute("SELECT * FROM event ORDER BY id DESC LIMIT ?",
                            (int(limit),)).fetchall()
    return [dict(row) for row in rows]


def reset_training(campaign_id: int, scenario: str | None = None,
                   difficulty: str | None = None) -> dict:
    """Reset one training campaign to turn 0. Only this training DB is cleared."""
    campaign = get_training_campaign(campaign_id)
    if not campaign:
        raise ValueError(f"Unknown training campaign {campaign_id}")
    stop_auto_run(campaign_id)
    scenario = scenario or campaign["scenario"]
    if scenario not in academy_sim.SCENARIOS:
        scenario = campaign["scenario"]
    difficulty = difficulty or campaign["difficulty"]
    if difficulty not in academy_sim.DIFFICULTIES:
        difficulty = campaign["difficulty"]
    state = academy_sim.new_state(scenario, difficulty, campaign.get("seed") or (20261217 + campaign_id))
    state["turn"] = 0
    with campaign_conn(campaign_id) as conn:
        for table in ("decision", "event", "checkpoint", "exercise_result", "run"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("INSERT OR REPLACE INTO state (id, status, turn, state_json, updated_at) "
                     "VALUES (1, 'idle', 0, ?, ?)", (json.dumps(state), _now()))
        conn.execute("INSERT INTO event (turn, kind, title, detail_json, created_at) "
                     "VALUES (0, 'reset', 'Training campaign reset', ?, ?)",
                     (json.dumps({"scenario": scenario, "difficulty": difficulty}), _now()))
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET scenario = ?, difficulty = ?, status = 'idle', "
                     "turn = 0, max_turns = ?, last_checkpoint_turn = NULL, "
                     "last_checkpoint_json = NULL, updated_at = ? WHERE id = ?",
                     (scenario, difficulty, int(state.get("max_turns", academy_sim.DEFAULT_TURNS)),
                      _now(), int(campaign_id)))
    return state


# ----------------------------------------------------------------- checkpoints

def save_checkpoint(campaign_id: int, name: str = "checkpoint") -> dict:
    state = load_state(campaign_id)
    stamp = _now()
    with campaign_conn(campaign_id) as conn:
        cur = conn.execute(
            "INSERT INTO checkpoint (name, turn, state_json, created_at) VALUES (?,?,?,?)",
            ((name or "checkpoint").strip()[:80], int(state.get("turn", 0)),
             json.dumps(state), stamp))
        checkpoint_id = int(cur.lastrowid)
        conn.execute("INSERT INTO event (turn, kind, title, detail_json, created_at) "
                     "VALUES (?, 'checkpoint', 'Checkpoint saved', ?, ?)",
                     (int(state.get("turn", 0)), json.dumps({"id": checkpoint_id, "name": name}),
                      stamp))
        limit = int(get_setting("keep_checkpoints", 10) or 10)
        old = conn.execute("SELECT id FROM checkpoint ORDER BY id DESC LIMIT -1 OFFSET ?",
                           (max(1, limit),)).fetchall()
        for row in old:
            conn.execute("DELETE FROM checkpoint WHERE id = ?", (row["id"],))
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET last_checkpoint_turn = ?, "
                     "last_checkpoint_json = ?, updated_at = ? WHERE id = ?",
                     (int(state.get("turn", 0)), json.dumps(state), stamp, int(campaign_id)))
    return {"id": checkpoint_id, "name": name, "turn": int(state.get("turn", 0)),
            "created_at": stamp}


def list_checkpoints(campaign_id: int) -> list[dict]:
    with campaign_conn(campaign_id) as conn:
        rows = conn.execute("SELECT id, name, turn, created_at, restored_at FROM checkpoint "
                            "ORDER BY id DESC").fetchall()
    return [dict(row) for row in rows]


def restore_checkpoint(campaign_id: int, checkpoint_id: int | None = None) -> dict:
    with campaign_conn(campaign_id) as conn:
        if checkpoint_id is None:
            row = conn.execute("SELECT * FROM checkpoint ORDER BY id DESC LIMIT 1").fetchone()
        else:
            row = conn.execute("SELECT * FROM checkpoint WHERE id = ?",
                               (int(checkpoint_id),)).fetchone()
        if row is None:
            raise ValueError("No checkpoint is stored for this training campaign.")
        state = json.loads(row["state_json"])
        stamp = _now()
        conn.execute("INSERT OR REPLACE INTO state (id, status, turn, state_json, updated_at) "
                     "VALUES (1, 'paused', ?, ?, ?)",
                     (int(state.get("turn", 0)), json.dumps(state), stamp))
        conn.execute("UPDATE checkpoint SET restored_at = ? WHERE id = ?", (stamp, row["id"]))
        conn.execute("INSERT INTO event (turn, kind, title, detail_json, created_at) "
                     "VALUES (?, 'restore', 'Checkpoint restored', ?, ?)",
                     (int(state.get("turn", 0)), json.dumps({"id": row["id"],
                                                             "name": row["name"]}), stamp))
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET status = 'paused', turn = ?, updated_at = ? "
                     "WHERE id = ?", (int(state.get("turn", 0)), stamp, int(campaign_id)))
    return {"restored": True, "checkpoint": dict(row), "state": state}


def recover_campaign(campaign_id: int) -> dict:
    """Recover a training campaign after crash or missing/corrupt campaign DB."""
    init_academy()
    with academy_conn() as conn:
        row = _registry_row(conn, campaign_id)
    if row is None:
        raise ValueError(f"Unknown training campaign {campaign_id}")
    target = Path(row["db_path"]) if row["db_path"] else paths.training_db_path(campaign_id)
    recovered_from = None
    state = None
    try:
        if target.exists():
            with campaign_conn(campaign_id) as conn:
                state_row = conn.execute("SELECT state_json FROM state WHERE id = 1").fetchone()
                if state_row:
                    state = json.loads(state_row["state_json"])
                    recovered_from = "campaign database"
    except (sqlite3.DatabaseError, json.JSONDecodeError, OSError):
        state = None
    if state is None:
        # Campaign DB is missing or broken: restore the last registry checkpoint, else reset.
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        checkpoint_json = row["last_checkpoint_json"]
        if checkpoint_json:
            try:
                state = json.loads(checkpoint_json)
                recovered_from = "registry checkpoint"
            except json.JSONDecodeError:
                state = None
        if state is None:
            state = academy_sim.new_state(row["scenario"], row["difficulty"],
                                          row["seed"] or (20261217 + campaign_id))
            recovered_from = "fresh scenario state"
        with campaign_conn(campaign_id) as conn:
            conn.execute("INSERT OR REPLACE INTO state (id, status, turn, state_json, updated_at) "
                         "VALUES (1, 'paused', ?, ?, ?)",
                         (int(state.get("turn", 0)), json.dumps(state), _now()))
            conn.execute("INSERT INTO event (turn, kind, title, detail_json, created_at) "
                         "VALUES (?, 'recovery', 'Campaign recovered', ?, ?)",
                         (int(state.get("turn", 0)), json.dumps({"from": recovered_from}),
                          _now()))
    with academy_conn() as conn:
        conn.execute("UPDATE training_campaign SET status = 'paused', turn = ?, updated_at = ? "
                     "WHERE id = ? AND db_path = ?",
                     (int(state.get("turn", 0)), _now(), int(campaign_id), str(target)))
    record_event(campaign_id, "recovery", "Campaign recovery checked",
                 {"from": recovered_from}, turn=int(state.get("turn", 0)))
    return {"recovered": True, "from": recovered_from, "state": state,
            "campaign_id": int(campaign_id)}


# ------------------------------------------------------ campaign designations

def authority_for(designation: str, bytro_authorized: bool = False,
                  test_environment: bool = False, game: str = "call_of_war") -> str:
    """Passive authority for live Call of War campaigns unless explicitly authorized."""
    if designation not in DESIGNATIONS:
        designation = "main"
    if game == "call_of_war" or game not in ("call_of_war", "supremacy_1914"):
        if not (bytro_authorized and test_environment):
            return {"main": "advisory_only", "training": "offline_training_only",
                    "observation_only": "observation_only"}[designation]
        return "test_environment_authorized_future"
    return {"main": "advisory_only", "training": "offline_training_only",
            "observation_only": "observation_only"}[designation]


def designate_campaign(campaign_id: int, designation: str = "main", note: str = "",
                       bytro_authorized: bool = False, test_environment: bool = False,
                       game: str | None = None) -> dict:
    """Designate one manually selected MAIN-DB campaign; never edits campaign data."""
    if designation not in DESIGNATIONS:
        raise ValueError(f"Designation must be one of {DESIGNATIONS}")
    init_academy()
    with db.connect() as main_conn:
        row = main_conn.execute("SELECT id, name, game FROM campaign WHERE id = ?",
                                (int(campaign_id),)).fetchone()
    if row is None:
        raise ValueError("Main campaign does not exist.")
    game_name = game or row["game"] or "call_of_war"
    authority = authority_for(designation, bytro_authorized=(bytro_authorized is True),
                              test_environment=bool(test_environment), game=game_name)
    stamp = _now()
    with academy_conn() as conn:
        conn.execute(
            "INSERT INTO campaign_designation (campaign_id, designation, authority, note, updated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(campaign_id) DO UPDATE SET designation=excluded.designation, "
            "authority=excluded.authority, note=excluded.note, updated_at=excluded.updated_at",
            (int(campaign_id), designation, authority, (note or "").strip()[:300], stamp))
    return get_designation(campaign_id, game=game_name)


def get_designation(campaign_id: int, game: str | None = None) -> dict:
    init_academy()
    with academy_conn() as conn:
        row = conn.execute("SELECT * FROM campaign_designation WHERE campaign_id = ?",
                           (int(campaign_id),)).fetchone()
    if row is not None:
        data = dict(row)
    else:
        data = {"campaign_id": int(campaign_id), "designation": "main",
                "authority": "advisory_only", "note": "", "updated_at": None}
    stored_authority = data.get("authority")
    computed_authority = authority_for(data["designation"], game=game or "call_of_war")
    data["authority"] = ("test_environment_authorized_future"
                         if stored_authority == "test_environment_authorized_future"
                         else computed_authority)
    data["label"] = DESIGNATION_LABELS.get(data["designation"], data["designation"])
    data["automated_participation"] = False
    data["passive_only"] = True
    data["reason"] = ("Live Call of War campaigns remain passive and advisory. "
                      "Automated game participation is not implemented.")
    return data


def list_campaign_designations() -> list[dict]:
    init_academy()
    try:
        rows = db.campaigns()
    except Exception:                         # noqa: BLE001 - main DB may not exist yet
        rows = []
    result = []
    for campaign in rows:
        campaign = dict(campaign)
        designation = get_designation(campaign["id"], game=campaign.get("game"))
        designation["campaign_name"] = campaign.get("name")
        designation["name"] = campaign.get("name")
        designation["game"] = campaign.get("game")
        result.append(designation)
    return result


def automation_status(campaign_id: int | None = None) -> dict:
    return {
        "automated_participation": False,
        "automation_implemented": EVIDENCE_READY,
        "live_call_of_war_automation": "disabled",
        "future_authorized_test_environment_hook": "prepared_passive_only",
        "passive_only": True,
        "reason": ("The Training Academy uses offline simulations only. "
                   "No input is sent to the game."),
        "campaign": get_designation(campaign_id) if campaign_id is not None else None,
    }


def integration_hook() -> dict:
    """Stable boundary for a future authorized test environment; not connected to any game."""
    return {
        "ready": True,
        "connected_to_game": False,
        "offline_only": True,
        "entry_points": ["academy_sim.new_state", "academy_sim.step", "training.load_state",
                         "training.save_state", "learning.record_decision", "learning.apply_outcome"],
        "rule": ("A future authorized test adapter must use these calls and must not alter live "
                 "Call of War campaigns. Current build: passive observation and advice only."),
    }


# ----------------------------------------------------------- settings/resources

def get_setting(key: str, default=None):
    init_academy()
    with academy_conn() as conn:
        row = conn.execute("SELECT value FROM academy_setting WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    value = row["value"]
    if value in ("0", "1"):
        return value == "1"
    return value


def set_setting(key: str, value) -> None:
    init_academy()
    stored = "1" if value is True else "0" if value is False else str(value)
    with academy_conn() as conn:
        conn.execute(
            "INSERT INTO academy_setting (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, stored, _now()))


def resource_settings() -> dict:
    init_academy()
    with academy_conn() as conn:
        rows = conn.execute("SELECT key, value FROM academy_setting").fetchall()
    raw = {row["key"]: row["value"] for row in rows}
    def flag(key):
        return str(raw.get(key, DEFAULT_SETTINGS.get(key, "0"))).lower() in ("1", "true", "yes")
    def number(key):
        try:
            return float(raw.get(key, DEFAULT_SETTINGS.get(key, "0")))
        except (TypeError, ValueError):
            return float(DEFAULT_SETTINGS.get(key, 0))
    return {
        "cpu_first": flag("cpu_first"),
        "low_priority_background": flag("low_priority_background"),
        "idle_gpu_only": flag("idle_gpu_only"),
        "gpu_inference_enabled": flag("gpu_inference_enabled"),
        "max_turns_per_run": max(1, int(number("max_turns_per_run"))),
        "max_background_workers": 1,
        "normal_turn_delay_s": max(MIN_TURN_DELAY, number("normal_turn_delay_s")),
        "keep_checkpoints": max(1, int(number("keep_checkpoints"))),
        "gpu_note": ("GPU inference is off and no model is loaded. The idle-only option is "
                     "stored for future optional use."),
        "cpu_note": "Training runs on the CPU with short turns and a low-priority background thread.",
    }


def set_resource_settings(**values) -> dict:
    allowed = {"cpu_first", "low_priority_background", "idle_gpu_only", "gpu_inference_enabled",
               "normal_turn_delay_s", "max_turns_per_run", "keep_checkpoints"}
    for key, value in values.items():
        if key not in allowed:
            continue
        if key == "normal_turn_delay_s":
            value = max(MIN_TURN_DELAY, min(10.0, float(value)))
        elif key in ("max_turns_per_run", "keep_checkpoints"):
            value = max(1, min(200, int(value)))
        elif key in ("gpu_inference_enabled", "cpu_first"):
            value = bool(value)
            if key == "gpu_inference_enabled" and value:
                # No model loading or GPU work is performed by the academy in this build.
                value = False
        else:
            value = bool(value)
        if key == "max_background_workers":
            value = 1
        set_setting(key, value)
    return resource_settings()


def set_low_priority() -> bool:
    """Best-effort below-normal priority for the current training worker thread."""
    if not get_setting("low_priority_background", True):
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetCurrentThread()
            # THREAD_PRIORITY_BELOW_NORMAL = -1
            return bool(kernel32.SetThreadPriority(handle, -1))
        except Exception:                     # noqa: BLE001
            return False
    try:
        from . import resource_monitor
        result = resource_monitor.set_low_priority(10)
        return bool(result.get("changed"))
    except Exception:                         # noqa: BLE001
        try:
            os.nice(5)
            return True
        except Exception:
            return False


# --------------------------------------------------------------- runs/decisions

def _log_run(campaign_id: int, mode: str, speed: str, start_turn: int, end_turn: int,
             turns_run: int, status: str, elapsed: float, summary: dict) -> int:
    with campaign_conn(campaign_id) as conn:
        cur = conn.execute(
            "INSERT INTO run (mode, speed, start_turn, end_turn, turns_run, status, "
            "elapsed_seconds, summary_json, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (mode, speed, start_turn, end_turn, turns_run, status, round(elapsed, 3),
             json.dumps(summary, default=str), _now(), _now()))
        return int(cur.lastrowid)


def runs(campaign_id: int, limit: int = 30) -> list[dict]:
    with campaign_conn(campaign_id) as conn:
        rows = conn.execute("SELECT * FROM run ORDER BY id DESC LIMIT ?",
                            (int(limit),)).fetchall()
    result = []
    for row in rows:
        data = dict(row)
        try:
            data["summary"] = json.loads(data.get("summary_json") or "{}")
        except json.JSONDecodeError:
            data["summary"] = {}
        result.append(data)
    return result


def run_turns(campaign_id: int, turns: int = 1, speed: str = "accelerated",
              action: dict | None = None, on_turn=None, pause_event: threading.Event | None = None,
              stop_event: threading.Event | None = None, turn_delay: float | None = None,
              mode: str = "manual", strategy: str | None = None, weights=None) -> dict:
    """Run training turns synchronously. The UI can call this in a worker thread."""
    if speed not in SPEEDS:
        speed = "accelerated"
    settings = resource_settings()
    requested = max(1, int(turns))
    requested = min(requested, int(settings["max_turns_per_run"]))
    if turn_delay is None:
        turn_delay = (settings["normal_turn_delay_s"] if speed == "normal" else 0.0)
    state = load_state(campaign_id)
    start_turn = int(state.get("turn", 0))
    turns_run = 0
    started = time.perf_counter()
    status = "completed"
    if mode == "background":
        set_low_priority()
        set_campaign_status(campaign_id, "running")
    try:
        from . import learning  # local import avoids a module cycle
    except Exception:                         # noqa: BLE001 - sandbox still works
        learning = None
    for _ in range(requested):
        if stop_event is not None and stop_event.is_set():
            status = "stopped"
            break
        while pause_event is not None and pause_event.is_set():
            if stop_event is not None and stop_event.is_set():
                break
            time.sleep(0.03)
        if stop_event is not None and stop_event.is_set():
            status = "stopped"
            break
        state = load_state(campaign_id)
        if int(state.get("turn", 0)) >= int(state.get("max_turns", academy_sim.DEFAULT_TURNS)):
            status = "completed"
            break
        if action is not None:
            chosen_action = dict(action)
            reasoning = "Player-selected training action."
            alternatives = []
        elif strategy:
            chosen_action, reasoning, alternatives = academy_sim.strategy_action(
                state, strategy, weights=weights)
        else:
            chosen_action, reasoning, alternatives = academy_sim.auto_action(state)
        expected = academy_sim.expected_for(chosen_action)
        decision_id = None
        if learning is not None:
            try:
                decision_id = learning.record_decision(
                    campaign_id, int(state.get("turn", 0)) + 1, chosen_action.get("kind", "plan"),
                    chosen_action, alternatives, reasoning, expected)
            except Exception:                 # noqa: BLE001 - record failure must not stop practice
                decision_id = None
        result = academy_sim.step(state, chosen_action, state.get("difficulty"))
        new_state = result["state"]
        if int(new_state.get("turn", 0)) > int(state.get("max_turns", academy_sim.DEFAULT_TURNS)):
            new_state["turn"] = int(state.get("max_turns", academy_sim.DEFAULT_TURNS))
        save_state(campaign_id, new_state, status="running")
        actual = result["actual"]
        if learning is not None and decision_id is not None:
            try:
                learning.apply_outcome(campaign_id, decision_id, actual, result["mistakes"])
            except Exception:                 # noqa: BLE001
                pass
        turns_run += 1
        if on_turn is not None:
            try:
                on_turn(turns_run, new_state, result)
            except Exception:                 # noqa: BLE001 - UI callback must not stop run
                pass
        if turn_delay > 0:
            time.sleep(turn_delay)
    final_state = load_state(campaign_id)
    elapsed = round(time.perf_counter() - started, 3)
    if status == "completed" and mode == "background":
        if int(final_state.get("turn", 0)) >= int(final_state.get("max_turns", academy_sim.DEFAULT_TURNS)):
            set_campaign_status(campaign_id, "completed")
        else:
            set_campaign_status(campaign_id, "idle")
    summary = {"turns_run": turns_run, "start_turn": start_turn,
               "end_turn": int(final_state.get("turn", 0)), "speed": speed,
               "elapsed_seconds": elapsed, "status": status, "mode": mode,
               "turn_delay_s": turn_delay, "cpu_first": settings["cpu_first"],
               "low_priority": settings["low_priority_background"],
               "strategy": strategy or "balanced"}
    _log_run(campaign_id, mode, speed, start_turn, int(final_state.get("turn", 0)),
             turns_run, status, elapsed, summary)
    if learning is not None and turns_run:
        try:
            learning.record_exercise_result(campaign_id)
        except Exception:                     # noqa: BLE001
            pass
    summary["state"] = final_state
    return summary


# ----------------------------------------------------------- background runner

def start_auto_run(campaign_id: int, turns: int = 10, speed: str = "normal",
                   action: dict | None = None, strategy: str | None = None) -> dict:
    """Start one low-priority background training worker for this campaign."""
    if speed not in SPEEDS:
        speed = "normal"
    if get_setting("autonomous_cycle_active", False):
        return {"started": False,
                "reason": "Continuous training cycle is active; stop it before a manual run."}
    with _RUNNERS_LOCK:
        existing = _RUNNERS.get(campaign_id)
        if existing and existing["thread"].is_alive():
            return {"started": False, "reason": "A training run is already active for this campaign."}
        if len([item for item in _RUNNERS.values() if item["thread"].is_alive()]) >= 1:
            return {"started": False, "reason": "One background training worker is the limit."}
        pause_event = threading.Event()
        stop_event = threading.Event()
        holder: dict = {"pause": pause_event, "stop": stop_event, "speed": speed,
                        "turns": int(turns), "status": "running", "summary": None}
        def worker():
            try:
                summary = run_turns(campaign_id, turns=turns, speed=speed, action=action,
                                    pause_event=pause_event, stop_event=stop_event,
                                    mode="background", strategy=strategy)
                holder["summary"] = {key: value for key, value in summary.items() if key != "state"}
                holder["status"] = summary.get("status", "completed")
            except Exception as exc:          # noqa: BLE001 - record and stop cleanly
                holder["status"] = "error"
                holder["error"] = f"{type(exc).__name__}: {exc}"
                set_campaign_status(campaign_id, "idle", error=holder["error"])
            finally:
                with _RUNNERS_LOCK:
                    if _RUNNERS.get(campaign_id) is holder:
                        _RUNNERS.pop(campaign_id, None)
        thread = threading.Thread(target=worker, name="lwc-training-worker", daemon=True)
        holder["thread"] = thread
        _RUNNERS[campaign_id] = holder
        set_campaign_status(campaign_id, "running")
        thread.start()
    return {"started": True, "speed": speed, "turns": int(turns), "thread": "lwc-training-worker"}


def request_pause(campaign_id: int) -> bool:
    with _RUNNERS_LOCK:
        holder = _RUNNERS.get(campaign_id)
        if not holder or not holder["thread"].is_alive():
            return False
        holder["pause"].set()
        holder["status"] = "paused"
    set_campaign_status(campaign_id, "paused")
    return True


def resume_training(campaign_id: int) -> bool:
    with _RUNNERS_LOCK:
        holder = _RUNNERS.get(campaign_id)
        if not holder or not holder["thread"].is_alive():
            # Resume a paused/manual campaign by clearing the stored status.
            if get_training_campaign(campaign_id):
                set_campaign_status(campaign_id, "idle")
                return True
            return False
        holder["pause"].clear()
        holder["status"] = "running"
    set_campaign_status(campaign_id, "running")
    return True


def stop_auto_run(campaign_id: int, timeout: float = 3.0) -> bool:
    with _RUNNERS_LOCK:
        holder = _RUNNERS.get(campaign_id)
        if not holder:
            return False
        holder["stop"].set()
        holder["pause"].clear()
        thread = holder["thread"]
    if thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _RUNNERS_LOCK:
        if _RUNNERS.get(campaign_id) is holder:
            _RUNNERS.pop(campaign_id, None)
    set_campaign_status(campaign_id, "idle" if not thread.is_alive() else "paused")
    return not thread.is_alive()


def training_run_status(campaign_id: int) -> dict:
    with _RUNNERS_LOCK:
        holder = _RUNNERS.get(campaign_id)
        if holder and holder["thread"].is_alive():
            return {"active": True, "status": "paused" if holder["pause"].is_set() else "running",
                    "speed": holder["speed"], "turns": holder["turns"],
                    "thread": holder["thread"].name}
    campaign = get_training_campaign(campaign_id)
    return {"active": False, "status": campaign.get("status") if campaign else "missing",
            "speed": None, "turns": None}


def shutdown_runs() -> None:
    """Stop all Training Academy workers (used on application shutdown)."""
    with _RUNNERS_LOCK:
        ids = list(_RUNNERS)
    for campaign_id in ids:
        try:
            stop_auto_run(campaign_id)
        except Exception:                     # noqa: BLE001
            pass


def active_worker_count() -> int:
    with _RUNNERS_LOCK:
        return sum(1 for item in _RUNNERS.values() if item["thread"].is_alive())
