"""Local SQLite store: versioned game rules plus campaign memory.

Schema version is stored in `meta`. Rulesets are seeded from JSON files in
lwc/data so game data can be updated without touching the application code.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .paths import DATA_DIR, db_path

SCHEMA_VERSION = 11

# Cheap, lock-protected measurements for Diagnostics. These cover every
# SQLite read/write operation made through connect(), so a slow database is
# visible without logging any campaign, intelligence value or credential.
_TIMING_LOCK = threading.Lock()
_DB_TIMING = {"count": 0, "total": 0.0, "max": 0.0, "last": 0.0, "lastAt": None}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS ruleset (
    id TEXT PRIMARY KEY,
    game TEXT NOT NULL,
    name TEXT NOT NULL,
    game_version TEXT NOT NULL,
    source TEXT NOT NULL,
    verified_on TEXT NOT NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS rule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ruleset_id TEXT NOT NULL REFERENCES ruleset(id),
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'verified',
    UNIQUE (ruleset_id, category, key)
);

CREATE TABLE IF NOT EXISTS unit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ruleset_id TEXT NOT NULL REFERENCES ruleset(id),
    generic_name TEXT NOT NULL,
    unit_name TEXT NOT NULL,
    level INTEGER NOT NULL,
    doctrine TEXT NOT NULL,
    category TEXT,
    armor_class TEXT NOT NULL,
    hitpoints REAL NOT NULL,
    average_damage REAL,
    combat TEXT NOT NULL,
    terrain TEXT NOT NULL,
    costs TEXT NOT NULL,
    build_time_s REAL,
    special TEXT NOT NULL,
    source TEXT NOT NULL,
    UNIQUE (ruleset_id, generic_name, level, doctrine)
);

CREATE TABLE IF NOT EXISTS building (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ruleset_id TEXT NOT NULL REFERENCES ruleset(id),
    name TEXT NOT NULL,
    level INTEGER,
    costs TEXT,
    effect TEXT,
    source TEXT NOT NULL,
    UNIQUE (ruleset_id, name, level)
);

CREATE TABLE IF NOT EXISTS campaign (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    game TEXT NOT NULL,
    nation TEXT,
    doctrine TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    notes TEXT,
    campaign_uid TEXT
);

CREATE TABLE IF NOT EXISTS observation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    evidence TEXT NOT NULL,
    uncertainty TEXT,
    capture_path TEXT,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS intel (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    owner TEXT,
    quantity REAL,
    unit_type TEXT,
    province TEXT,
    confidence REAL NOT NULL,
    status TEXT NOT NULL,
    stale INTEGER NOT NULL DEFAULT 0,
    evidence TEXT,
    UNIQUE (campaign_id, kind, label, province)
);

CREATE TABLE IF NOT EXISTS recommendation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    created_at TEXT NOT NULL,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    title TEXT NOT NULL,
    evidence TEXT NOT NULL,
    action TEXT NOT NULL,
    benefit TEXT,
    risk TEXT,
    confidence TEXT NOT NULL,
    stats TEXT,
    outcome TEXT,
    outcome_at TEXT,
    order_uid TEXT,
    department TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Pending',
    decision_at TEXT,
    commander_note TEXT,
    reason TEXT,
    guided_steps TEXT NOT NULL DEFAULT '[]',
    expires_at TEXT,
    completed_at TEXT,
    failure_reason TEXT
);

CREATE TABLE IF NOT EXISTS intel_record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    session TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL DEFAULT '',
    value TEXT,
    numeric REAL,
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    confirmed INTEGER NOT NULL DEFAULT 0,
    stale INTEGER NOT NULL DEFAULT 0,
    observed_at TEXT NOT NULL,
    report_date TEXT,
    source TEXT,
    screen TEXT,
    notes TEXT,
    data TEXT,
    status TEXT NOT NULL DEFAULT 'estimated',
    method TEXT,
    provenance TEXT,
    UNIQUE (campaign_id, kind, subject, attribute, value)
);

CREATE INDEX IF NOT EXISTS idx_intel_record_campaign ON intel_record (campaign_id, kind, subject);
CREATE INDEX IF NOT EXISTS idx_intel_record_seen ON intel_record (campaign_id, observed_at);

CREATE TABLE IF NOT EXISTS intel_conflict (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL DEFAULT '',
    confirmed_record_id INTEGER,
    confirmed_value TEXT,
    new_value TEXT,
    confidence REAL NOT NULL DEFAULT 0.5,
    source TEXT,
    session TEXT NOT NULL DEFAULT '',
    payload TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    resolution TEXT,
    resolved_value TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_intel_conflict_campaign ON intel_conflict (campaign_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_intel_conflict_open ON intel_conflict
    (campaign_id, kind, subject, attribute, confirmed_record_id, new_value)
    WHERE status = 'open';

CREATE TABLE IF NOT EXISTS live_screen_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    session TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    screen TEXT NOT NULL,
    status TEXT NOT NULL,
    method TEXT,
    seconds REAL,
    source TEXT,
    frame INTEGER,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_live_screen_log_campaign ON live_screen_log (campaign_id, observed_at);

CREATE TABLE IF NOT EXISTS event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    happened_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    description TEXT NOT NULL,
    delta TEXT
);

CREATE TABLE IF NOT EXISTS operation_report (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    created_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    kinds TEXT NOT NULL DEFAULT '[]',
    game_day INTEGER,
    game_speed REAL,
    significant INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_operation_report_campaign ON operation_report (campaign_id, id);

CREATE TABLE IF NOT EXISTS command_profile (
    campaign_id INTEGER PRIMARY KEY REFERENCES campaign(id),
    desired_finish TEXT NOT NULL DEFAULT '',
    victory_conditions TEXT NOT NULL DEFAULT '',
    short_term_objectives TEXT NOT NULL DEFAULT '',
    long_term_objectives TEXT NOT NULL DEFAULT '',
    territorial_ambitions TEXT NOT NULL DEFAULT '',
    defensive_priorities TEXT NOT NULL DEFAULT '',
    economic_priorities TEXT NOT NULL DEFAULT '',
    military_priorities TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    instructions_revision INTEGER NOT NULL DEFAULT 0,
    instructions_updated_at TEXT,
    instructions_revoked INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS command_agreement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    kind TEXT NOT NULL,
    counterparty TEXT NOT NULL,
    terms TEXT NOT NULL DEFAULT '',
    agreed_position TEXT NOT NULL DEFAULT '',
    conditions_invalidate TEXT NOT NULL DEFAULT '',
    official_status TEXT NOT NULL DEFAULT 'unknown',
    official_seen_at TEXT,
    confirmation TEXT NOT NULL DEFAULT 'player_confirmed',
    status TEXT NOT NULL DEFAULT 'active',
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_command_agreement_campaign
    ON command_agreement (campaign_id, status);

CREATE TABLE IF NOT EXISTS command_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    action TEXT NOT NULL,
    summary TEXT NOT NULL,
    snapshot TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_command_history_campaign
    ON command_history (campaign_id, created_at);

CREATE TABLE IF NOT EXISTS command_alert (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    fingerprint TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    verification TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE (campaign_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_command_alert_campaign
    ON command_alert (campaign_id, status);

-- Military intelligence: diplomatic identities, aliases, coalition members and armies.
CREATE TABLE IF NOT EXISTS diplomatic_identity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    kind TEXT NOT NULL DEFAULT 'coalition',
    canonical_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'other',
    confirmed INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'player',
    evidence TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (campaign_id, kind, normalized_name)
);
CREATE INDEX IF NOT EXISTS idx_diplomatic_identity_campaign
    ON diplomatic_identity (campaign_id, confirmed);

CREATE TABLE IF NOT EXISTS diplomatic_alias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    identity_id INTEGER NOT NULL REFERENCES diplomatic_identity(id),
    alias TEXT NOT NULL,
    normalized_alias TEXT NOT NULL,
    confirmed INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'proposal',
    created_at TEXT NOT NULL,
    UNIQUE (campaign_id, normalized_alias)
);
CREATE INDEX IF NOT EXISTS idx_diplomatic_alias_campaign
    ON diplomatic_alias (campaign_id, identity_id);

CREATE TABLE IF NOT EXISTS diplomatic_member (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    identity_id INTEGER NOT NULL REFERENCES diplomatic_identity(id),
    nation_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    confirmed INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'proposal',
    created_at TEXT NOT NULL,
    UNIQUE (campaign_id, identity_id, normalized_name)
);
CREATE INDEX IF NOT EXISTS idx_diplomatic_member_campaign
    ON diplomatic_member (campaign_id, identity_id);

CREATE TABLE IF NOT EXISTS military_army (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    track_key TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'army_panel',
    army_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    owner_identity_id INTEGER,
    side TEXT NOT NULL DEFAULT 'unknown',
    side_basis TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    destination TEXT NOT NULL DEFAULT '',
    arrival_text TEXT NOT NULL DEFAULT '',
    arrival_seconds INTEGER,
    unit_fraction_text TEXT NOT NULL DEFAULT '',
    unit_count REAL,
    unit_capacity REAL,
    health_current REAL,
    health_max REAL,
    health_percent REAL,
    speed REAL,
    condition_percent REAL,
    strength_value REAL,
    counter_count REAL,
    coalition TEXT NOT NULL DEFAULT '',
    terrain TEXT NOT NULL DEFAULT '',
    terrain_modifier REAL,
    speed_modifier REAL,
    combat_stats TEXT NOT NULL DEFAULT '{}',
    unit_types TEXT NOT NULL DEFAULT '[]',
    uncertain_fields TEXT NOT NULL DEFAULT '[]',
    ocr_notes TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    confirmed INTEGER NOT NULL DEFAULT 0,
    presence TEXT NOT NULL DEFAULT 'visible',
    last_seen_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_missing_at TEXT,
    source TEXT,
    screen TEXT,
    notes TEXT,
    provenance TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (campaign_id, track_key)
);
CREATE INDEX IF NOT EXISTS idx_military_army_campaign
    ON military_army (campaign_id, side, last_seen_at);

CREATE TABLE IF NOT EXISTS military_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    army_record_id INTEGER,
    track_key TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    action TEXT NOT NULL,
    changes TEXT NOT NULL DEFAULT '{}',
    snapshot TEXT NOT NULL DEFAULT '{}',
    confidence REAL NOT NULL DEFAULT 0.5,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_military_history_campaign
    ON military_history (campaign_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_military_history_army
    ON military_history (campaign_id, army_record_id);

-- Persistent strategic map memory: campaign-specific geographic knowledge.
CREATE TABLE IF NOT EXISTS geo_province (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    geo_key TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'province',
    owner TEXT NOT NULL DEFAULT '',
    coalition TEXT NOT NULL DEFAULT '',
    side TEXT NOT NULL DEFAULT 'unknown',
    victory_points REAL,
    resource TEXT NOT NULL DEFAULT '',
    production TEXT NOT NULL DEFAULT '[]',
    infrastructure TEXT NOT NULL DEFAULT '[]',
    fortifications REAL,
    fortification_note TEXT NOT NULL DEFAULT '',
    city INTEGER NOT NULL DEFAULT 0,
    importance TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    confirmed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'provisional',
    first_seen_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    source TEXT,
    notes TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (campaign_id, geo_key)
);
CREATE INDEX IF NOT EXISTS idx_geo_province_campaign
    ON geo_province (campaign_id, name);

CREATE TABLE IF NOT EXISTS geo_observation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    observed_at TEXT NOT NULL,
    source TEXT,
    screen TEXT,
    zoom_bucket TEXT NOT NULL DEFAULT 'unknown',
    viewport TEXT NOT NULL DEFAULT '{}',
    label_count INTEGER NOT NULL DEFAULT 0,
    counter_count INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT NOT NULL,
    repeat_count INTEGER NOT NULL DEFAULT 1,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_geo_observation_campaign
    ON geo_observation (campaign_id, observed_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_geo_observation_fingerprint
    ON geo_observation (campaign_id, fingerprint);

CREATE TABLE IF NOT EXISTS geo_relation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    from_key TEXT NOT NULL,
    to_key TEXT NOT NULL,
    dx REAL NOT NULL,
    dy REAL NOT NULL,
    distance REAL NOT NULL DEFAULT 0,
    bearing REAL NOT NULL DEFAULT 0,
    zoom_bucket TEXT NOT NULL DEFAULT 'unknown',
    observations INTEGER NOT NULL DEFAULT 1,
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    confirmed INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    UNIQUE (campaign_id, from_key, to_key)
);
CREATE INDEX IF NOT EXISTS idx_geo_relation_campaign
    ON geo_relation (campaign_id, from_key, to_key);

CREATE TABLE IF NOT EXISTS geo_ownership_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    geo_key TEXT NOT NULL,
    province_name TEXT NOT NULL,
    previous_owner TEXT NOT NULL DEFAULT '',
    new_owner TEXT NOT NULL DEFAULT '',
    previous_side TEXT NOT NULL DEFAULT '',
    new_side TEXT NOT NULL DEFAULT '',
    previous_coalition TEXT NOT NULL DEFAULT '',
    new_coalition TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    source TEXT,
    confidence REAL NOT NULL DEFAULT 0.5,
    confirmed INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_geo_ownership_campaign
    ON geo_ownership_history (campaign_id, observed_at);

CREATE TABLE IF NOT EXISTS geo_sighting (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    sighting_key TEXT NOT NULL,
    province_key TEXT NOT NULL DEFAULT '',
    province_name TEXT NOT NULL DEFAULT '',
    nearest_label TEXT NOT NULL DEFAULT '',
    count REAL,
    side TEXT NOT NULL DEFAULT 'unknown',
    owner TEXT NOT NULL DEFAULT '',
    army_record_id INTEGER,
    source_kind TEXT NOT NULL DEFAULT 'map_counter',
    confidence REAL NOT NULL DEFAULT 0.5,
    observed_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    source TEXT,
    notes TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}',
    UNIQUE (campaign_id, sighting_key)
);
CREATE INDEX IF NOT EXISTS idx_geo_sighting_campaign
    ON geo_sighting (campaign_id, last_seen_at);

-- Persistent economic intelligence: observed economy values, value history,
-- protected-value conflicts and detected economic disruptions.
CREATE TABLE IF NOT EXISTS econ_metric (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL DEFAULT '',
    value TEXT,
    numeric REAL,
    unit TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    confirmed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'provisional',
    stale INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    source TEXT,
    screen TEXT,
    notes TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (campaign_id, kind, subject, attribute)
);
CREATE INDEX IF NOT EXISTS idx_econ_metric_campaign
    ON econ_metric (campaign_id, kind, subject);

CREATE TABLE IF NOT EXISTS econ_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    metric_id INTEGER,
    observed_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL DEFAULT '',
    value TEXT,
    numeric REAL,
    unit TEXT NOT NULL DEFAULT '',
    previous_value TEXT,
    previous_numeric REAL,
    delta REAL,
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    confirmed INTEGER NOT NULL DEFAULT 0,
    source TEXT,
    screen TEXT,
    notes TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_econ_history_campaign
    ON econ_history (campaign_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_econ_history_metric
    ON econ_history (campaign_id, kind, subject, attribute);

CREATE TABLE IF NOT EXISTS econ_conflict (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    metric_id INTEGER,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL DEFAULT '',
    confirmed_value TEXT,
    new_value TEXT,
    confidence REAL NOT NULL DEFAULT 0.5,
    source TEXT,
    screen TEXT,
    payload TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    resolution TEXT,
    resolved_value TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_econ_conflict_campaign
    ON econ_conflict (campaign_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_econ_conflict_open
    ON econ_conflict (campaign_id, kind, subject, attribute, confirmed_value, new_value)
    WHERE status = 'open';

CREATE TABLE IF NOT EXISTS econ_disruption (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaign(id),
    detected_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    detail TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'Medium',
    basis TEXT NOT NULL DEFAULT 'observed',
    evidence_class TEXT NOT NULL DEFAULT 'observed',
    status TEXT NOT NULL DEFAULT 'open',
    source TEXT,
    screen TEXT,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_econ_disruption_campaign
    ON econ_disruption (campaign_id, detected_at);
"""


def now_iso() -> str:
    return _now_iso()


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _record_timing(seconds: float) -> None:
    value = max(0.0, float(seconds))
    with _TIMING_LOCK:
        _DB_TIMING["count"] += 1
        _DB_TIMING["total"] += value
        _DB_TIMING["max"] = max(_DB_TIMING["max"], value)
        _DB_TIMING["last"] = value
        _DB_TIMING["lastAt"] = now_iso()


def timing() -> dict:
    """Measurements of database operations, for the live Diagnostics panel."""
    with _TIMING_LOCK:
        count = int(_DB_TIMING["count"])
        total = float(_DB_TIMING["total"])
        return {
            "operations": count,
            "totalMs": round(total * 1000.0, 3),
            "averageMs": round((total / count) * 1000.0, 3) if count else 0.0,
            "maxMs": round(float(_DB_TIMING["max"]) * 1000.0, 3),
            "lastMs": round(float(_DB_TIMING["last"]) * 1000.0, 3),
            "lastAt": _DB_TIMING["lastAt"],
        }


@contextmanager
def connect(path: Path | None = None):
    """One SQLite connection. WAL and a busy timeout keep live capture from blocking."""
    started = time.perf_counter()
    conn = sqlite3.connect(path or db_path(), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error:
        # An older or read-only database still works without WAL.
        pass
    try:
        yield conn
        conn.commit()
    finally:
        try:
            conn.close()
        finally:
            _record_timing(time.perf_counter() - started)


def init_db(path: Path | None = None, reseed: bool = False) -> Path:
    target = path or db_path()
    previous = None
    target = Path(target)
    if target.exists() and target.stat().st_size > 0:
        try:
            with connect(target) as conn:
                previous = _get_meta(conn, "schema_version")
        except sqlite3.Error:
            previous = None
    if previous and str(previous).isdigit() and int(previous) < SCHEMA_VERSION:
        # A verified copy is written before any additive migration touches the file.
        try:
            backup_database(path=target)
        except Exception:                      # noqa: BLE001 - the migration still runs
            pass
    with connect(target) as conn:
        conn.executescript(SCHEMA)
        _set_meta(conn, "schema_version", str(SCHEMA_VERSION))
        _set_meta(conn, "created_at", _get_meta(conn, "created_at") or now_iso())
        if reseed or not conn.execute("SELECT 1 FROM ruleset LIMIT 1").fetchone():
            seed_rulesets(conn)
        conn.executescript(SCHEMA)  # keep schema current after reseed
        _migrate(conn)
        _set_meta(conn, "schema_version", str(SCHEMA_VERSION))
    return target


def _migrate(conn) -> None:
    """Additive schema updates for databases made by older versions."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(intel_record)")}
    for name, ddl in (("status", "TEXT NOT NULL DEFAULT 'estimated'"),
                      ("method", "TEXT"), ("provenance", "TEXT")):
        if name not in columns:
            conn.execute(f"ALTER TABLE intel_record ADD COLUMN {name} {ddl}")
    army_columns = {row["name"] for row in conn.execute("PRAGMA table_info(military_army)")}
    for name, ddl in (("coalition", "TEXT NOT NULL DEFAULT ''"),
                      ("terrain", "TEXT NOT NULL DEFAULT ''"),
                      ("terrain_modifier", "REAL"),
                      ("speed_modifier", "REAL"),
                      ("combat_stats", "TEXT NOT NULL DEFAULT '{}'"),
                      ("uncertain_fields", "TEXT NOT NULL DEFAULT '[]'"),
                      ("ocr_notes", "TEXT NOT NULL DEFAULT ''")):
        if army_columns and name not in army_columns:
            conn.execute(f"ALTER TABLE military_army ADD COLUMN {name} {ddl}")

    # Schema v10: stable campaign identity for the app and its order lifecycle.
    campaign_columns = {row["name"] for row in conn.execute("PRAGMA table_info(campaign)")}
    if "campaign_uid" not in campaign_columns:
        conn.execute("ALTER TABLE campaign ADD COLUMN campaign_uid TEXT")
    for row in conn.execute(
            "SELECT id FROM campaign WHERE campaign_uid IS NULL OR campaign_uid = ''").fetchall():
        conn.execute("UPDATE campaign SET campaign_uid = ? WHERE id = ?",
                     (str(uuid.uuid4()), row["id"]))
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_campaign_uid ON campaign(campaign_uid)")
    except sqlite3.IntegrityError:
        pass

    # Schema v11: the continuous campaign clock (no turns, no rounds).
    campaign_columns = {row["name"] for row in conn.execute("PRAGMA table_info(campaign)")}
    for name, ddl in (("game_day", "INTEGER"), ("game_speed", "REAL"),
                      ("observed_from", "TEXT")):
        if name not in campaign_columns:
            conn.execute(f"ALTER TABLE campaign ADD COLUMN {name} {ddl}")

    recommendation_columns = {row["name"] for row in conn.execute("PRAGMA table_info(recommendation)")}
    for name, ddl in (("order_uid", "TEXT"), ("department", "TEXT NOT NULL DEFAULT ''"),
                      ("status", "TEXT NOT NULL DEFAULT 'Pending'"), ("decision_at", "TEXT"),
                      ("commander_note", "TEXT"), ("reason", "TEXT"),
                      ("guided_steps", "TEXT NOT NULL DEFAULT '[]'"), ("expires_at", "TEXT"),
                      ("completed_at", "TEXT"), ("failure_reason", "TEXT")):
        if recommendation_columns and name not in recommendation_columns:
            conn.execute(f"ALTER TABLE recommendation ADD COLUMN {name} {ddl}")
    if recommendation_columns:
        for row in conn.execute(
                "SELECT id FROM recommendation WHERE order_uid IS NULL OR order_uid = ''").fetchall():
            conn.execute("UPDATE recommendation SET order_uid = ? WHERE id = ?",
                         (str(uuid.uuid4()), row["id"]))
        try:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_recommendation_order_uid "
                         "ON recommendation(order_uid)")
        except sqlite3.IntegrityError:
            pass


def _get_meta(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _set_meta(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_meta(key: str, path: Path | None = None) -> str | None:
    """Read one internal value (for example a collection session)."""
    with connect(path) as conn:
        return _get_meta(conn, str(key))


def set_meta(key: str, value: str | None, path: Path | None = None) -> None:
    """Store or remove one internal value. No campaign intelligence is changed."""
    with connect(path) as conn:
        if value is None:
            conn.execute("DELETE FROM meta WHERE key = ?", (str(key),))
        else:
            _set_meta(conn, str(key), str(value))


def seed_rulesets(conn) -> None:
    for name in ("cow_rules.json", "s1914_rules.json"):
        path = DATA_DIR / name
        if not path.exists():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        _seed_payload(conn, payload)


def _seed_payload(conn, payload: dict) -> None:
    ruleset = payload["ruleset"]
    conn.execute(
        """INSERT INTO ruleset(id, game, name, game_version, source, verified_on, notes)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET game_version=excluded.game_version,
             source=excluded.source, verified_on=excluded.verified_on, notes=excluded.notes""",
        (
            ruleset["id"],
            ruleset["game"],
            ruleset["name"],
            ruleset["game_version"],
            ruleset["source"],
            ruleset["verified_on"],
            ruleset.get("notes", ""),
        ),
    )
    for category, entries in payload.get("rules", {}).items():
        for key, item in entries.items():
            conn.execute(
                """INSERT INTO rule(ruleset_id, category, key, value, source, confidence)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(ruleset_id, category, key) DO UPDATE SET
                     value=excluded.value, source=excluded.source, confidence=excluded.confidence""",
                (
                    ruleset["id"],
                    category,
                    key,
                    json.dumps(item["value"]),
                    item["source"],
                    item.get("confidence", "verified"),
                ),
            )
    for unit in payload.get("units", []):
        conn.execute(
            """INSERT INTO unit(ruleset_id, generic_name, unit_name, level, doctrine, category,
                     armor_class, hitpoints, average_damage, combat, terrain, costs, build_time_s,
                     special, source)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(ruleset_id, generic_name, level, doctrine) DO UPDATE SET
                 unit_name=excluded.unit_name, category=excluded.category,
                 armor_class=excluded.armor_class, average_damage=excluded.average_damage,
                 hitpoints=excluded.hitpoints,
                 combat=excluded.combat, terrain=excluded.terrain, costs=excluded.costs,
                 build_time_s=excluded.build_time_s, special=excluded.special,
                 source=excluded.source""",
            (
                ruleset["id"],
                unit["generic_name"],
                unit["unit_name"],
                unit["level"],
                unit["doctrine"],
                unit.get("category"),
                unit["armor_class"],
                unit["hitpoints"],
                unit.get("average_damage"),
                json.dumps(unit["combat"]),
                json.dumps(unit["terrain"]),
                json.dumps(unit["costs"]),
                unit.get("min_time_seconds"),
                json.dumps(unit.get("special", [])),
                unit.get("source", ruleset["source"]),
            ),
        )
    for building in payload.get("buildings", []):
        conn.execute(
            """INSERT INTO building(ruleset_id, name, level, costs, effect, source) VALUES(?,?,?,?,?,?)
               ON CONFLICT(ruleset_id, name, level) DO UPDATE SET costs=excluded.costs,
                 effect=excluded.effect, source=excluded.source""",
            (
                ruleset["id"],
                building["name"],
                building.get("level"),
                json.dumps(building.get("costs", {})),
                building.get("effect", ""),
                building.get("source", ruleset["source"]),
            ),
        )


# ---------------------------------------------------------------- queries

def rulesets(path: Path | None = None) -> list[sqlite3.Row]:
    with connect(path) as conn:
        return conn.execute("SELECT * FROM ruleset ORDER BY name").fetchall()


def active_ruleset(game: str, path: Path | None = None) -> sqlite3.Row | None:
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM ruleset WHERE game = ? ORDER BY verified_on DESC LIMIT 1", (game,)
        ).fetchone()


def units_for(ruleset_id: str, doctrine: str = "Allies", path: Path | None = None) -> list[dict]:
    with connect(path) as conn:
        rows = conn.execute(
            """SELECT * FROM unit WHERE ruleset_id = ? AND doctrine = ?
               ORDER BY category, generic_name, level""",
            (ruleset_id, doctrine),
        ).fetchall()
    return [
        {
            "generic_name": r["generic_name"],
            "unit_name": r["unit_name"],
            "level": r["level"],
            "doctrine": r["doctrine"],
            "category": r["category"],
            "armor_class": r["armor_class"],
            "hitpoints": r["hitpoints"],
            "average_damage": r["average_damage"],
            "combat": json.loads(r["combat"]),
            "terrain": json.loads(r["terrain"]),
            "costs": json.loads(r["costs"]),
            "build_time_s": r["build_time_s"],
            "special": json.loads(r["special"]),
        }
        for r in rows
    ]


def unit_names(ruleset_id: str, doctrine: str = "Allies", path: Path | None = None) -> list[str]:
    with connect(path) as conn:
        rows = conn.execute(
            """SELECT DISTINCT generic_name FROM unit WHERE ruleset_id = ? AND doctrine = ?
               ORDER BY generic_name""",
            (ruleset_id, doctrine),
        ).fetchall()
    return [r["generic_name"] for r in rows]


def rules(ruleset_id: str, category: str | None = None, path: Path | None = None) -> list[dict]:
    sql = "SELECT * FROM rule WHERE ruleset_id = ?"
    args: list = [ruleset_id]
    if category:
        sql += " AND category = ?"
        args.append(category)
    with connect(path) as conn:
        rows = conn.execute(sql + " ORDER BY category, key", args).fetchall()
    return [{**dict(r), "value": json.loads(r["value"])} for r in rows]


# ---------------------------------------------------------------- campaigns

def create_campaign(name: str, game: str, nation: str = "", doctrine: str = "",
                    path: Path | None = None, uid: str | None = None) -> int:
    stamp = now_iso()
    campaign_uid = (uid or "").strip() or str(uuid.uuid4())
    with connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO campaign(name, game, nation, doctrine, created_at, updated_at, campaign_uid)
               VALUES(?,?,?,?,?,?,?)""",
            (name, game, nation, doctrine, stamp, stamp, campaign_uid),
        )
        return int(cur.lastrowid)


def campaigns(path: Path | None = None) -> list[sqlite3.Row]:
    with connect(path) as conn:
        return conn.execute("SELECT * FROM campaign ORDER BY id DESC").fetchall()


def get_campaign(campaign_id: int, path: Path | None = None) -> sqlite3.Row | None:
    with connect(path) as conn:
        return conn.execute("SELECT * FROM campaign WHERE id = ?", (int(campaign_id),)).fetchone()


def campaign_by_uid(uid: str, path: Path | None = None) -> sqlite3.Row | None:
    value = (uid or "").strip()
    if not value:
        return None
    with connect(path) as conn:
        return conn.execute("SELECT * FROM campaign WHERE campaign_uid = ?", (value,)).fetchone()


def ensure_campaign_uid(campaign_id: int, uid: str | None = None,
                        path: Path | None = None) -> str:
    """Return the stable campaign uid, creating it once when an older row has none."""
    with connect(path) as conn:
        row = conn.execute("SELECT campaign_uid FROM campaign WHERE id = ?",
                           (int(campaign_id),)).fetchone()
        if row is None:
            raise ValueError("Campaign not found.")
        current = (row["campaign_uid"] or "").strip()
        if current:
            return current
        value = (uid or "").strip() or str(uuid.uuid4())
        conn.execute("UPDATE campaign SET campaign_uid = ? WHERE id = ?",
                     (value, int(campaign_id)))
        return value


def touch_campaign(campaign_id: int, path: Path | None = None) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?", (now_iso(), campaign_id))


def add_observation(campaign_id: int, source: str, evidence: dict, payload: dict,
                    uncertainty: str = "", capture_path: str = "",
                    path: Path | None = None) -> int:
    with connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO observation(campaign_id, observed_at, source, evidence, uncertainty,
                     capture_path, payload) VALUES(?,?,?,?,?,?,?)""",
            (
                campaign_id,
                now_iso(),
                source,
                json.dumps(evidence),
                uncertainty,
                capture_path,
                json.dumps(payload),
            ),
        )
        return int(cur.lastrowid)


def observations(campaign_id: int, limit: int = 50, path: Path | None = None) -> list[sqlite3.Row]:
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM observation WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
            (campaign_id, limit),
        ).fetchall()


def upsert_intel(campaign_id: int, item: dict, path: Path | None = None) -> None:
    """Store confirmed intel and keep history. Old sightings are flagged stale, never deleted."""
    stamp = now_iso()
    with connect(path) as conn:
        row = conn.execute(
            """SELECT id, first_seen FROM intel WHERE campaign_id=? AND kind=? AND label=?
               AND COALESCE(province,'')=COALESCE(?,'')""",
            (campaign_id, item["kind"], item["label"], item.get("province", "")),
        ).fetchone()
        if row:
            conn.execute(
                """UPDATE intel SET last_seen=?, observed_at=?, confidence=?, status=?,
                     quantity=COALESCE(?, quantity), owner=COALESCE(?, owner), stale=0 WHERE id=?""",
                (
                    stamp,
                    stamp,
                    item.get("confidence", 0.5),
                    item.get("status", "observed"),
                    item.get("quantity"),
                    item.get("owner"),
                    row["id"],
                ),
            )
        else:
            conn.execute(
                """INSERT INTO intel(campaign_id, first_seen, last_seen, observed_at, kind, label,
                         owner, quantity, unit_type, province, confidence, status, stale, evidence)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?)""",
                (
                    campaign_id,
                    stamp,
                    stamp,
                    stamp,
                    item["kind"],
                    item["label"],
                    item.get("owner"),
                    item.get("quantity"),
                    item.get("unit_type"),
                    item.get("province"),
                    item.get("confidence", 0.5),
                    item.get("status", "observed"),
                    json.dumps(item.get("evidence", {})),
                ),
            )


def mark_stale(campaign_id: int, keep_labels: set[tuple[str, str]], path: Path | None = None) -> int:
    """Flag intel that was not seen in the newest observation. Nothing is assumed to stay put."""
    changed = 0
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT id, kind, label, province FROM intel WHERE campaign_id = ? AND stale = 0",
            (campaign_id,),
        ).fetchall()
        for r in rows:
            if (r["kind"], r["label"]) not in keep_labels:
                conn.execute("UPDATE intel SET stale = 1 WHERE id = ?", (r["id"],))
                changed += 1
    return changed


def intel_items(campaign_id: int, include_stale: bool = True, path: Path | None = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM intel WHERE campaign_id = ?"
    if not include_stale:
        sql += " AND stale = 0"
    with connect(path) as conn:
        return conn.execute(sql + " ORDER BY stale, last_seen DESC", (campaign_id,)).fetchall()


ORDER_STATUSES = ("Pending", "Awaiting Information", "Approved", "In Progress",
                  "Completed", "Rejected", "Failed", "Expired")
ORDER_DECIDED = ("Completed", "Rejected", "Failed", "Expired")
ORDER_OUTCOMES = ("Achieved", "Not Achieved", "Unknown")
ORDER_DECISIONS = {
    "approve": "Approved", "approved": "Approved",
    "reject": "Rejected", "rejected": "Rejected",
    "defer": "Awaiting Information", "deferred": "Awaiting Information",
    "await": "Awaiting Information", "awaiting": "Awaiting Information",
    "start": "In Progress", "in_progress": "In Progress", "progress": "In Progress",
    "complete": "Completed", "completed": "Completed",
    "fail": "Failed", "failed": "Failed",
    "expire": "Expired", "expired": "Expired",
    "pending": "Pending", "reopen": "Pending",
}


def normalize_order_status(value, default: str = "Pending") -> str:
    text = str(value or "").strip()
    if not text:
        return default
    key = text.casefold().replace("_", " ").replace("-", " ")
    for status in ORDER_STATUSES:
        if status.casefold() == key:
            return status
    return ORDER_DECISIONS.get(key, default)


def normalize_order_outcome(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    key = text.casefold().replace("_", " ").replace("-", " ")
    if "not" in key or "miss" in key or "fail" in key:
        return "Not Achieved"
    if "achiev" in key or "success" in key:
        return "Achieved"
    if "unknown" in key:
        return "Unknown"
    return "Unknown"


def _confidence_text(value) -> str:
    if isinstance(value, (int, float)):
        if value >= 0.7:
            return "High"
        if value >= 0.4:
            return "Moderate"
        return "Low"
    text = str(value or "").strip()
    if text.casefold() in ("high", "moderate", "low"):
        return text.capitalize()
    return "Moderate"


def _order_row(row) -> dict:
    item = dict(row)
    try:
        item["guided_steps"] = json.loads(item.get("guided_steps") or "[]")
    except (json.JSONDecodeError, TypeError):
        item["guided_steps"] = []
    if not isinstance(item["guided_steps"], list):
        item["guided_steps"] = []
    try:
        stats = json.loads(item.get("stats") or "{}")
    except (json.JSONDecodeError, TypeError):
        stats = {}
    item["stats"] = stats if isinstance(stats, dict) else {}
    return item


def _order_uid_for(row) -> str:
    value = (dict(row).get("order_uid") or "").strip()
    return value or str(uuid.uuid4())


def add_recommendation(campaign_id: int, rec: dict, path: Path | None = None) -> int:
    with connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO recommendation(campaign_id, created_at, category, priority, title,
                     evidence, action, benefit, risk, confidence, stats, order_uid, status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                campaign_id,
                now_iso(),
                rec["category"],
                rec["priority"],
                rec["title"],
                rec["evidence"],
                rec["action"],
                rec.get("benefit", ""),
                rec.get("risk", ""),
                rec.get("confidence", "Moderate"),
                json.dumps(rec.get("stats", {})),
                str(uuid.uuid4()),
                normalize_order_status(rec.get("status"), "Pending"),
            ),
        )
        return int(cur.lastrowid)


def recommendations(campaign_id: int, limit: int = 40, path: Path | None = None) -> list[sqlite3.Row]:
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM recommendation WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
            (campaign_id, limit),
        ).fetchall()


def set_recommendation_outcome(rec_id: int, outcome: str, path: Path | None = None) -> None:
    with connect(path) as conn:
        conn.execute(
            "UPDATE recommendation SET outcome = ?, outcome_at = ? WHERE id = ?",
            (outcome, now_iso(), rec_id),
        )


# ------------------------------------------------------- orders (Phase 2, v10)

def add_order(campaign_id: int, order: dict, path: Path | None = None) -> dict:
    """Insert one proposed order with its approval lifecycle (additive v10 row)."""
    now = now_iso()
    order_uid = str(order.get("order_uid") or order.get("id") or "").strip() or str(uuid.uuid4())
    title = (order.get("title") or "").strip()[:300] or "Untitled order"
    department = (order.get("department") or "").strip()[:80]
    category = (order.get("category") or department or "Strategic Planning").strip()[:80]
    objective = (order.get("objective") or order.get("action") or "").strip()
    reasoning = (order.get("reasoning") or order.get("evidence") or "").strip()
    stats = dict(order.get("stats") or {}) if isinstance(order.get("stats"), dict) else {}
    for key in ("dedupe_key", "dedupeKey", "affected_targets", "affectedTargets",
                "required_resources", "requiredResources", "estimated_minutes",
                "estimatedMinutes", "objective", "reasoning", "evidence_record_ids"):
        if order.get(key) is not None:
            stats[key] = order.get(key)
    guided = order.get("guided_steps") or order.get("guidedSteps") or []
    if not isinstance(guided, list):
        guided = []
    outcome = normalize_order_outcome(order.get("outcome"))
    status = normalize_order_status(order.get("status"), "Pending")
    created_at = str(order.get("created_at") or order.get("createdAt") or now)
    expires_at = order.get("expires_at") or order.get("expiresAt")
    decision_at = order.get("decision_at") or order.get("decidedAt")
    completed_at = order.get("completed_at") or order.get("completedAt")
    confidence = _confidence_text(order.get("confidence", "Moderate"))
    with connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO recommendation(campaign_id, created_at, category, priority, title,
                     evidence, action, benefit, risk, confidence, stats, outcome, outcome_at,
                     order_uid, department, status, decision_at, commander_note, reason,
                     guided_steps, expires_at, completed_at, failure_reason)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(campaign_id), created_at, category,
             order.get("priority") or "Medium", title, reasoning, objective,
             order.get("benefit") or order.get("expectedBenefit") or "",
             order.get("risk") or "", confidence, json.dumps(stats), outcome,
             now if outcome else None, order_uid, department, status,
             decision_at, order.get("commander_note") or order.get("commanderNote"),
             order.get("reason"), json.dumps(guided), expires_at, completed_at,
             order.get("failure_reason") or order.get("failureReason")),
        )
        row = conn.execute("SELECT * FROM recommendation WHERE id = ?",
                           (int(cur.lastrowid),)).fetchone()
    return _order_row(row)


def _find_order(conn, ref) -> sqlite3.Row | None:
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        row = conn.execute("SELECT * FROM recommendation WHERE id = ?",
                           (int(ref),)).fetchone()
        if row is not None:
            return row
    if ref is None:
        return None
    return conn.execute("SELECT * FROM recommendation WHERE order_uid = ?",
                        (str(ref).strip(),)).fetchone()


def get_order(ref, path: Path | None = None) -> dict | None:
    with connect(path) as conn:
        row = _find_order(conn, ref)
    return _order_row(row) if row is not None else None


def orders(campaign_id: int, status: str | None = None, path: Path | None = None) -> list[dict]:
    sql = "SELECT * FROM recommendation WHERE campaign_id = ?"
    args: list = [int(campaign_id)]
    if status:
        sql += " AND status = ?"
        args.append(normalize_order_status(status))
    sql += " ORDER BY created_at ASC, id ASC"
    with connect(path) as conn:
        return [_order_row(row) for row in conn.execute(sql, args).fetchall()]


def update_order(ref, path: Path | None = None, **fields) -> dict | None:
    """Update an order without rewriting its history. Only given fields change."""
    column_values: dict = {}
    for key in ("title", "evidence", "action", "benefit", "risk", "category", "priority",
                "decision_at", "commander_note", "reason", "expires_at", "completed_at",
                "failure_reason"):
        if key in fields and fields[key] is not None:
            column_values[key] = fields[key]
    if "department" in fields and fields["department"] is not None:
        column_values["department"] = str(fields["department"])[:80]
    if "status" in fields and fields["status"] is not None:
        column_values["status"] = normalize_order_status(fields["status"])
    if "confidence" in fields and fields["confidence"] is not None:
        column_values["confidence"] = _confidence_text(fields["confidence"])
    if "objective" in fields and fields["objective"] is not None:
        column_values["action"] = fields["objective"]
    if "guided_steps" in fields and fields["guided_steps"] is not None:
        guided = fields["guided_steps"] if isinstance(fields["guided_steps"], list) else []
        column_values["guided_steps"] = json.dumps(guided)
    if "stats" in fields and isinstance(fields["stats"], dict):
        column_values["stats"] = json.dumps(fields["stats"])
    if "outcome" in fields:
        outcome = normalize_order_outcome(fields.get("outcome"))
        column_values["outcome"] = outcome
        column_values["outcome_at"] = now_iso() if outcome else None
    with connect(path) as conn:
        row = _find_order(conn, ref)
        if row is None:
            return None
        if column_values:
            sets = ", ".join(f"{name} = ?" for name in column_values)
            conn.execute(f"UPDATE recommendation SET {sets} WHERE id = ?",
                         list(column_values.values()) + [row["id"]])
        updated = conn.execute("SELECT * FROM recommendation WHERE id = ?",
                               (row["id"],)).fetchone()
    return _order_row(updated)


def decide_order(ref, decision: str, note: str = "", reason: str = "",
                  outcome: str | None = None, path: Path | None = None) -> dict | None:
    """Record the Supreme Commander's decision on an order (advisory workflow)."""
    key = str(decision or "").strip().casefold().replace("_", " ").replace("-", " ")
    status = normalize_order_status(decision, "")
    if not status:
        status = ORDER_DECISIONS.get(key, "")
    if not status:
        raise ValueError("Unknown order decision.")
    now = now_iso()
    fields: dict = {"status": status}
    if status in ("Approved", "Rejected", "Awaiting Information", "Pending"):
        fields["decision_at"] = now
    if status == "Completed":
        fields["completed_at"] = now
    if status == "Failed" and reason:
        fields["failure_reason"] = reason
    if reason:
        fields["reason"] = reason
    if note:
        fields["commander_note"] = note
    if outcome is not None and str(outcome).strip() != "":
        fields["outcome"] = normalize_order_outcome(outcome)
    updated = update_order(ref, path=path, **fields)
    if updated is None:
        return None
    with connect(path) as conn:
        conn.execute("UPDATE campaign SET updated_at = ? WHERE id = ?",
                     (now, updated["campaign_id"]))
    return updated


def add_event(campaign_id: int, kind: str, description: str, delta: dict | None = None,
              path: Path | None = None) -> int:
    with connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO event(campaign_id, happened_at, kind, description, delta) VALUES(?,?,?,?,?)",
            (campaign_id, now_iso(), kind, description, json.dumps(delta or {})),
        )
        return int(cur.lastrowid)


def events(campaign_id: int, limit: int = 60, path: Path | None = None) -> list[sqlite3.Row]:
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM event WHERE campaign_id = ? ORDER BY id DESC LIMIT ?", (campaign_id, limit)
        ).fetchall()


# ------------------------------------------------------- continuous campaign clock

def set_campaign_clock(campaign_id: int, game_day=None, game_speed=None,
                       observed_from=None, path: Path | None = None) -> dict:
    """Record the observed in-game day and speed. Absent values are left untouched."""
    updates: list[str] = []
    values: list = []
    if game_day is not None:
        try:
            day = int(game_day)
        except (TypeError, ValueError):
            day = None
        if day is not None and 1 <= day <= 100000:
            updates.append("game_day = ?")
            values.append(day)
    if game_speed is not None:
        try:
            speed = float(game_speed)
        except (TypeError, ValueError):
            speed = None
        if speed is not None and 0.1 <= speed <= 1000:
            updates.append("game_speed = ?")
            values.append(speed)
    if observed_from is not None:
        updates.append("observed_from = ?")
        values.append(str(observed_from))
    current = campaign_clock(campaign_id, path=path)
    if updates and not current.get("observedFrom") and observed_from is None:
        # The first clock reading marks when observation of this campaign began.
        updates.append("observed_from = ?")
        values.append(now_iso())
    if not updates:
        return campaign_clock(campaign_id, path=path)
    values.append(int(campaign_id))
    with connect(path) as conn:
        conn.execute(f"UPDATE campaign SET {', '.join(updates)} WHERE id = ?", values)
    return campaign_clock(campaign_id, path=path)


def campaign_clock(campaign_id: int, path: Path | None = None) -> dict:
    """The stored game clock: day, speed and when observation began."""
    with connect(path) as conn:
        row = conn.execute(
            "SELECT game_day, game_speed, observed_from FROM campaign WHERE id = ?",
            (int(campaign_id),)).fetchone()
    if row is None:
        return {"gameDay": None, "gameSpeed": None, "observedFrom": None}
    day = row["game_day"]
    speed = row["game_speed"]
    return {"gameDay": int(day) if day is not None else None,
            "gameSpeed": float(speed) if speed is not None else None,
            "observedFrom": row["observed_from"] or None}


def save_operation_report(campaign_id: int, payload: dict, revision: int = 0,
                          kinds=None, significant: bool = False,
                          path: Path | None = None) -> int:
    """Keep one consolidated report so the cycle survives a restart."""
    clock = campaign_clock(campaign_id, path=path)
    with connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO operation_report (campaign_id, created_at, revision, kinds, game_day, "
            "game_speed, significant, payload) VALUES (?,?,?,?,?,?,?,?)",
            (int(campaign_id), now_iso(), int(revision),
             json.dumps(sorted(set(kinds or [])), default=str), clock["gameDay"],
             clock["gameSpeed"], 1 if significant else 0,
             json.dumps(payload, default=str)))
        report_id = int(cur.lastrowid)
        # Bound the history: the cycle runs for hours, so keep the newest 200.
        conn.execute(
            "DELETE FROM operation_report WHERE campaign_id = ? AND id NOT IN "
            "(SELECT id FROM operation_report WHERE campaign_id = ? ORDER BY id DESC LIMIT 200)",
            (int(campaign_id), int(campaign_id)))
    return report_id


def last_operation_report(campaign_id: int, path: Path | None = None) -> dict | None:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM operation_report WHERE campaign_id = ? ORDER BY id DESC LIMIT 1",
            (int(campaign_id),)).fetchone()
    if row is None:
        return None
    item = dict(row)
    try:
        item["payload"] = json.loads(item.get("payload") or "{}")
    except (json.JSONDecodeError, TypeError):
        item["payload"] = {}
    try:
        item["kinds"] = json.loads(item.get("kinds") or "[]")
    except (json.JSONDecodeError, TypeError):
        item["kinds"] = []
    item["significant"] = bool(item.get("significant"))
    return item


def backup_database(keep: int = 12, path: Path | None = None) -> Path | None:
    """Copy the campaign database to a timestamped file and prune old copies.

    Runs on every start and after important changes. SQLite's own backup API is
    used so a WAL database is copied consistently while live observation is
    running; the campaign is never left half-written.
    """
    source = path or db_path()
    if not source.exists():
        return None
    folder = source.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"cabinet-{stamp}.db"
    if target.exists():
        return target
    temporary = target.with_suffix(".tmp")
    source_conn = None
    target_conn = None
    try:
        # Checkpoint first: the verified copy must not depend on a WAL file.
        try:
            with connect(source) as checkpoint:
                checkpoint.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        source_conn = sqlite3.connect(source, timeout=15.0)
        target_conn = sqlite3.connect(temporary, timeout=15.0)
        source_conn.backup(target_conn)
        target_conn.commit()
    except (sqlite3.Error, OSError):
        temporary.unlink(missing_ok=True)
        return None
    finally:
        if target_conn is not None:
            target_conn.close()
        if source_conn is not None:
            source_conn.close()
    os.replace(temporary, target)
    copies = sorted(folder.glob("cabinet-*.db"))
    for old in copies[:-max(1, keep)]:
        try:
            old.unlink()
        except OSError:
            pass
    return target


def integrity_check(path: Path | None = None) -> tuple[bool, str]:
    """SQLite integrity check plus the row counts the UI depends on."""
    with connect(path) as conn:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("campaign", "observation", "intel", "recommendation", "event", "unit", "rule",
                          "command_profile", "command_agreement", "command_history", "command_alert",
                          "diplomatic_identity", "diplomatic_alias", "diplomatic_member",
                          "military_army", "military_history", "geo_province", "geo_sighting",
                          "econ_metric", "econ_history", "econ_conflict", "econ_disruption")
        }
    return result == "ok", f"{result}; rows {counts}"


def set_campaign_field(campaign_id: int, field: str, value: str, path: Path | None = None) -> None:
    if field not in ("name", "nation", "doctrine", "notes"):
        raise ValueError(f"Unsupported field {field}")
    with connect(path) as conn:
        conn.execute(f"UPDATE campaign SET {field} = ?, updated_at = ? WHERE id = ?",
                     (value, now_iso(), campaign_id))
