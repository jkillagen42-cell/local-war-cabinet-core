"""Retention and archival controls for long-running training workers.

Keeps the live academy database and campaign folder bounded. Old cycle rows
move into a separate archive database. Old completed campaign databases move
into an archive folder and the registry pointer is updated, so data stays
readable. Nothing in the main campaign database is touched.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import autonomous, paths, training

DEFAULTS = {
    "keep_cycle_iterations": 2000,
    "keep_campaign_files": 200,
    "keep_archive_rows": 20000,
    "keep_sync_packages": 500,
}
SETTING_KEYS = {
    "keep_cycle_iterations": "retention_keep_cycle_iterations",
    "keep_campaign_files": "retention_keep_campaign_files",
    "keep_archive_rows": "retention_keep_archive_rows",
    "keep_sync_packages": "retention_keep_sync_packages",
}

ARCHIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS cycle_iteration_archive (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    original_id INTEGER,
    cycle_id INTEGER,
    owner_id INTEGER,
    iteration INTEGER,
    data_json TEXT NOT NULL,
    archived_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_archive_owner ON cycle_iteration_archive (owner_id, iteration);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def archive_dir() -> Path:
    folder = paths.academy_dir() / "archive"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def campaign_archive_dir() -> Path:
    folder = archive_dir() / "campaigns"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def archive_db_path() -> Path:
    return archive_dir() / "cycle_archive.db"


def _archive_conn():
    target = archive_db_path()
    conn = sqlite3.connect(target, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(ARCHIVE_SCHEMA)
    return conn


def _clamp(value, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return low


def retention_settings() -> dict:
    training.init_academy()
    result = {}
    with training.academy_conn() as conn:
        for key, setting in SETTING_KEYS.items():
            row = conn.execute("SELECT value FROM academy_setting WHERE key = ?",
                               (setting,)).fetchone()
            fallback = DEFAULTS[key]
            try:
                result[key] = int(row["value"]) if row is not None else fallback
            except (TypeError, ValueError):
                result[key] = fallback
    return {
        "keep_cycle_iterations": _clamp(result["keep_cycle_iterations"], 1, 1000000),
        "keep_campaign_files": _clamp(result["keep_campaign_files"], 1, 100000),
        "keep_archive_rows": _clamp(result["keep_archive_rows"], 1, 2000000),
        "keep_sync_packages": _clamp(result["keep_sync_packages"], 1, 100000),
        "mode": "archive first; live growth stays bounded",
    }


def set_retention_settings(**values) -> dict:
    training.init_academy()
    with training.academy_conn() as conn:
        for key, setting in SETTING_KEYS.items():
            if key not in values or values[key] is None:
                continue
            value = _clamp(values[key], 1, 1000000)
            conn.execute(
                "INSERT INTO academy_setting (key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at", (setting, str(value), _now()))
    return retention_settings()


def _archive_cycle_rows(keep: int, dry_run: bool = False) -> dict:
    archived = 0
    with training.academy_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM cycle_iteration ORDER BY id DESC LIMIT -1 OFFSET ?",
            (keep,)).fetchall()
        if rows and not dry_run:
            stamp = _now()
            archive = _archive_conn()
            try:
                for row in rows:
                    data = dict(row)
                    original_id = int(data.pop("id"))
                    archive.execute(
                        "INSERT INTO cycle_iteration_archive (original_id, cycle_id, owner_id, "
                        "iteration, data_json, archived_at) VALUES (?,?,?,?,?,?)",
                        (original_id, data.get("cycle_id"), data.get("owner_id"),
                         data.get("iteration"), json.dumps(data, default=str), stamp))
                    conn.execute("DELETE FROM cycle_iteration WHERE id = ?", (original_id,))
                    archived += 1
                archive.commit()
            finally:
                archive.close()
        else:
            archived = len(rows)
    return {"eligible": len(rows), "archived": archived if not dry_run else 0,
            "would_archive": archived, "dry_run": dry_run}


def _trim_archive_rows(keep: int, dry_run: bool = False) -> int:
    archive = _archive_conn()
    try:
        rows = archive.execute(
            "SELECT id FROM cycle_iteration_archive ORDER BY id ASC LIMIT -1 OFFSET ?",
            (keep,)).fetchall()
        if rows and not dry_run:
            archive.executemany("DELETE FROM cycle_iteration_archive WHERE id = ?",
                                [(int(row["id"]),) for row in rows])
            archive.commit()
        return len(rows)
    finally:
        archive.close()


def _protected_campaign_ids() -> set[int]:
    protected = set()
    try:
        with training.academy_conn() as conn:
            active_cycles = conn.execute(
                "SELECT owner_id FROM learning_cycle WHERE status IN ('running','paused','stopping')"
            ).fetchall()
            for row in active_cycles:
                lt = conn.execute(
                    "SELECT training_campaign_id FROM long_term_campaign WHERE id = ?",
                    (row["owner_id"],)).fetchone()
                if lt and lt["training_campaign_id"]:
                    protected.add(int(lt["training_campaign_id"]))
            long_rows = conn.execute(
                "SELECT training_campaign_id FROM long_term_campaign "
                "WHERE training_campaign_id IS NOT NULL ORDER BY updated_at DESC LIMIT 10"
            ).fetchall()
            for row in long_rows:
                protected.add(int(row["training_campaign_id"]))
            campaigns = conn.execute(
                "SELECT id, status, db_path FROM training_campaign ORDER BY id").fetchall()
            for row in campaigns:
                if row["status"] == "running":
                    protected.add(int(row["id"]))
    except Exception:                         # noqa: BLE001
        pass
    protected.update(int(cid) for cid in training._RUNNERS.keys())
    return protected


def _archive_campaign_files(keep: int, dry_run: bool = False) -> dict:
    """Move the oldest inactive campaign DB files out of the live folder."""
    protected = _protected_campaign_ids()
    moved = []
    with training.academy_conn() as conn:
        rows = conn.execute(
            "SELECT id, db_path, status, updated_at FROM training_campaign "
            "ORDER BY id ASC").fetchall()
    candidates = []
    live_folder = paths.training_campaigns_dir().resolve()
    for row in rows:
        if int(row["id"]) in protected:
            continue
        path = Path(row["db_path"] or "")
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if not path.exists() or resolved.parent != live_folder:
            continue
        candidates.append((int(row["id"]), path, row["status"]))
    excess = max(0, len(candidates) - max(1, int(keep)))
    for cid, path, _status in candidates[:excess]:
        target = campaign_archive_dir() / f"training_{cid}_{_now().replace(':', '').replace('-', '')}.db"
        if not dry_run:
            try:
                shutil.move(str(path), str(target))
            except OSError:
                continue
            with training.academy_conn() as conn:
                conn.execute("UPDATE training_campaign SET db_path = ?, updated_at = ? "
                             "WHERE id = ?", (str(target), _now(), cid))
        moved.append({"id": cid, "from": str(path), "to": str(target)})
    return {"live_candidates": len(candidates), "moved": len(moved),
            "would_move": excess, "items": moved[:20], "dry_run": dry_run,
            "archive_folder": str(campaign_archive_dir())}


def _prune_sync_packages(keep: int, dry_run: bool = False) -> int:
    try:
        with training.academy_conn() as conn:
            rows = conn.execute(
                "SELECT package_id FROM sync_package ORDER BY rowid DESC LIMIT -1 OFFSET ?",
                (keep,)).fetchall()
            if rows and not dry_run:
                conn.executemany("DELETE FROM sync_package WHERE package_id = ?",
                                 [(row["package_id"],) for row in rows])
            return len(rows)
    except Exception:                         # noqa: BLE001 - sync may not be initialised
        return 0


def run_retention(dry_run: bool = False, **overrides) -> dict:
    """Apply retention and archival. Returns exact counts and sizes."""
    settings = retention_settings()
    for key, value in overrides.items():
        if key in settings and value is not None:
            settings[key] = _clamp(value, 1, 1000000)
    before = autonomous.database_metrics()
    archive_rows_before = 0
    try:
        archive = _archive_conn()
        archive_rows_before = int(archive.execute(
            "SELECT COUNT(*) AS n FROM cycle_iteration_archive").fetchone()["n"])
        archive.close()
    except sqlite3.DatabaseError:
        pass
    cycle = _archive_cycle_rows(int(settings["keep_cycle_iterations"]), dry_run=dry_run)
    trimmed = _trim_archive_rows(int(settings["keep_archive_rows"]), dry_run=dry_run)
    campaigns = _archive_campaign_files(int(settings["keep_campaign_files"]), dry_run=dry_run)
    sync_pruned = _prune_sync_packages(int(settings["keep_sync_packages"]), dry_run=dry_run)
    if not dry_run:
        try:
            with training.academy_conn() as conn:
                conn.execute("VACUUM")
        except sqlite3.DatabaseError:
            pass
    after = autonomous.database_metrics()
    archive_bytes = 0
    for path in archive_dir().rglob("*"):
        try:
            if path.is_file():
                archive_bytes += path.stat().st_size
        except OSError:
            pass
    return {
        "dry_run": bool(dry_run), "settings": settings,
        "cycle_iterations": cycle,
        "archive_rows_trimmed": trimmed,
        "archive_rows_before": archive_rows_before,
        "campaign_files": campaigns,
        "sync_packages_pruned": sync_pruned,
        "live_bytes_before": int(before["total_bytes"]),
        "live_bytes_after": int(after["total_bytes"]),
        "live_reduction_bytes": int(before["total_bytes"]) - int(after["total_bytes"]),
        "campaign_files_before": int(before["campaign_files"]),
        "campaign_files_after": int(after["campaign_files"]),
        "archive_bytes": archive_bytes,
        "archive_mb": round(archive_bytes / (1024 * 1024), 3),
        "archive_db": str(archive_db_path()),
        "campaign_archive_folder": str(campaign_archive_dir()),
        "existing_data_preserved": True,
        "note": ("Archives keep data readable and prune only retention-managed copies. "
                 "No main campaign database is touched."),
    }


def retention_status() -> dict:
    settings = retention_settings()
    metrics = autonomous.database_metrics()
    archive_rows = 0
    archive_db_bytes = 0
    try:
        archive = _archive_conn()
        archive_rows = int(archive.execute(
            "SELECT COUNT(*) AS n FROM cycle_iteration_archive").fetchone()["n"])
        archive.close()
    except sqlite3.DatabaseError:
        pass
    try:
        archive_db_bytes = archive_db_path().stat().st_size
    except OSError:
        pass
    archive_files = []
    try:
        for path in sorted(campaign_archive_dir().glob("*.db")):
            try:
                archive_files.append({"name": path.name, "bytes": path.stat().st_size})
            except OSError:
                continue
    except OSError:
        pass
    return {
        "settings": settings,
        "live": metrics,
        "archive_cycle_rows": archive_rows,
        "archive_db_bytes": archive_db_bytes,
        "archive_campaign_files": len(archive_files),
        "archive_campaign_sample": archive_files[-10:],
        "archive_folder": str(archive_dir()),
        "controls": ("Archive old cycle iterations, move inactive campaign DBs to the archive "
                     "folder, trim archive rows and prune old sync-package log rows."),
    }


def retention_text(report: dict | None = None) -> str:
    status = report or retention_status()
    cfg = status.get("settings") or {}
    live = status.get("live") or {}
    lines = [
        "TRAINING RETENTION AND ARCHIVAL",
        f"Keep newest cycle iterations: {cfg.get('keep_cycle_iterations')} | "
        f"keep live campaign files: {cfg.get('keep_campaign_files')} | "
        f"keep archived rows: {cfg.get('keep_archive_rows')} | "
        f"keep sync log rows: {cfg.get('keep_sync_packages')}",
        f"Live data: {live.get('total_mb')} MB across {live.get('campaign_files')} campaign DB(s)",
        f"Archive: {status.get('archive_cycle_rows')} cycle row(s), "
        f"{status.get('archive_db_bytes')} byte archive DB, "
        f"{status.get('archive_campaign_files')} archived campaign DB(s) in "
        f"{status.get('archive_folder')}",
    ]
    if "cycle_iterations" in status:
        lines.append(
            f"Last run: archived {status['cycle_iterations'].get('archived')} cycle row(s), "
            f"moved {status['campaign_files'].get('moved')} campaign file(s), "
            f"pruned {status.get('archive_rows_trimmed')} archive row(s), "
            f"live reduction {status.get('live_reduction_bytes')} bytes")
    lines.append("No main campaign database is touched. Archives keep history readable.")
    return "\n".join(lines)
