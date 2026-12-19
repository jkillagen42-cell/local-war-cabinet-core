"""Controlled local-network knowledge synchronization.

Exchange packages are versioned, signed JSON files placed in a user-chosen
exchange folder (for example a local-network shared folder). No service or
socket is opened, no writable SQLite database is shared, and received data is
validated before it is applied. Only validated strategic lessons can enter
trusted knowledge; practice-only values and unverified OCR keep their guards.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import (academy_sim, autonomous, evidence_library, learning, maintenance, paths,
               training, worker_protocol)

SYNC_FORMAT_VERSION = 1
CANONICAL_NAME = worker_protocol.CANONICAL_NAME
CANONICAL_VERSION = worker_protocol.CANONICAL_VERSION
KNOWLEDGE_FORMAT_VERSION = worker_protocol.KNOWLEDGE_FORMAT_VERSION
PACKAGE_KIND = "lwc_sync_package"
PACKAGE_TYPES = (
    "validated_lessons", "knowledge_revisions", "supervisor_findings",
    "training_progress", "ruleset_update", "gameplay_evidence",
)
ROLES = ("campaign_advisor", "training_worker")
MIN_PAIRING_CODE = 8
MAX_EVIDENCE_FILE_BYTES = 2 * 1024 * 1024
MAX_PACKAGE_BYTES = 16 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_peer (
    peer_id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    secret TEXT NOT NULL,
    authorized INTEGER NOT NULL DEFAULT 1,
    authorized_at TEXT,
    note TEXT,
    last_sequence INTEGER NOT NULL DEFAULT 0,
    last_seen_at TEXT,
    last_sync_at TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS sync_package (
    package_id TEXT PRIMARY KEY,
    sender TEXT,
    recipient TEXT,
    package_type TEXT,
    sequence INTEGER,
    checksum TEXT,
    direction TEXT,
    status TEXT,
    detail_json TEXT,
    created_at TEXT,
    processed_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_rollback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT,
    kind TEXT,
    record_id INTEGER,
    before_json TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_conflict (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT,
    sender TEXT,
    item_key TEXT,
    local_json TEXT,
    remote_json TEXT,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_supervisor_finding (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT,
    sender TEXT,
    remote_id INTEGER,
    kind TEXT,
    severity TEXT,
    title TEXT,
    detail TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT UNIQUE,
    sender TEXT,
    snapshot_json TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_ruleset_update (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT,
    sender TEXT,
    version INTEGER,
    ruleset_id TEXT,
    simulation_version TEXT,
    fingerprint TEXT,
    status TEXT,
    detail_json TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT,
    sender TEXT,
    remote_id INTEGER,
    local_evidence_id INTEGER,
    category TEXT,
    trusted_as_fact INTEGER NOT NULL DEFAULT 0,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_knowledge_revision (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT,
    sender TEXT,
    remote_key TEXT,
    remote_version INTEGER,
    action TEXT,
    note TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_item_map (
    peer_id TEXT,
    remote_key TEXT,
    local_item_id INTEGER,
    remote_version INTEGER,
    content_hash TEXT,
    updated_at TEXT,
    PRIMARY KEY (peer_id, remote_key)
);
CREATE INDEX IF NOT EXISTS idx_sync_package_type ON sync_package (package_type, direction);
"""

_ROLLBACK_READY = set()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (json.JSONDecodeError, TypeError):
        return default


def _canonical(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _init() -> None:
    training.init_academy()
    key = str(paths.academy_db_path())
    if key in _ROLLBACK_READY:
        return
    with training.academy_conn() as conn:
        conn.executescript(SCHEMA)
    _ROLLBACK_READY.add(key)


def exchange_dir(custom: str | Path | None = None) -> Path:
    folder = Path(custom) if custom else paths.academy_dir() / "sync"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _get_setting(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM sync_meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    return _loads(row["value"], row["value"])


def _set_setting(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO sync_meta (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, json.dumps(value, default=str), _now()))


def default_identity() -> tuple[str, str]:
    if os.name == "nt":
        return "windows-advisor", "campaign_advisor"
    host = "".join(ch for ch in platform.node().lower() if ch.isalnum() or ch in "-_") or "linux"
    return f"linux-worker-{host}", "training_worker"


def configure_identity(peer_id: str, role: str, pairing_code: str | None = None,
                       note: str = "") -> dict:
    """Set this machine's sync identity. Pairing code is stored locally only."""
    _init()
    if role not in ROLES:
        raise ValueError(f"Role must be one of {ROLES}")
    peer_id = str(peer_id).strip()[:80]
    if not peer_id or any(ch.isspace() for ch in peer_id):
        raise ValueError("Peer id must be one token without spaces.")
    if pairing_code is None:
        pairing_code = uuid.uuid4().hex
    pairing_code = str(pairing_code)
    if len(pairing_code) < MIN_PAIRING_CODE:
        raise ValueError(f"Pairing code must have at least {MIN_PAIRING_CODE} characters.")
    with training.academy_conn() as conn:
        _set_setting(conn, "identity", {"peer_id": peer_id, "role": role,
                                        "secret": pairing_code, "note": note,
                                        "configured_at": _now()})
    return {"peer_id": peer_id, "role": role, "configured": True,
            "pairing_code_required": True, "pairing_code_hint": pairing_code[:2] + "…",
            "secret_saved_locally": True, "note": "Share the pairing code only over a trusted local channel."}


def local_identity(create: bool = True) -> dict | None:
    _init()
    with training.academy_conn() as conn:
        data = _get_setting(conn, "identity")
        if data:
            return dict(data)
        if not create:
            return None
        peer_id, role = default_identity()
        secret = uuid.uuid4().hex
        data = {"peer_id": peer_id, "role": role, "secret": secret,
                "configured_at": _now(), "auto": True}
        _set_setting(conn, "identity", data)
    return data


def _local_sender(conn) -> dict:
    data = local_identity(create=True)
    if not data:
        raise ValueError("No local sync identity configured.")
    return data


def authorize_peer(peer_id: str, role: str, pairing_code: str, note: str = "") -> dict:
    """Explicitly authorize another machine by peer id, role and shared code."""
    _init()
    if role not in ROLES:
        raise ValueError(f"Role must be one of {ROLES}")
    peer_id = str(peer_id).strip()[:80]
    pairing_code = str(pairing_code or "")
    if not peer_id or any(ch.isspace() for ch in peer_id):
        raise ValueError("Peer id must be one token without spaces.")
    if len(pairing_code) < MIN_PAIRING_CODE:
        raise ValueError(f"Pairing code must have at least {MIN_PAIRING_CODE} characters.")
    local = local_identity(create=True) or {}
    if peer_id == local.get("peer_id"):
        raise ValueError("A machine cannot authorize its own peer id.")
    stamp = _now()
    with training.academy_conn() as conn:
        conn.execute(
            "INSERT INTO sync_peer (peer_id, role, secret, authorized, authorized_at, note) "
            "VALUES (?,?,?,1,?,?) ON CONFLICT(peer_id) DO UPDATE SET role=excluded.role, "
            "secret=excluded.secret, authorized=1, authorized_at=excluded.authorized_at, "
            "note=excluded.note, last_error=NULL", (peer_id, role, pairing_code, stamp,
                                                   (note or "").strip()[:300]))
    return {"peer_id": peer_id, "role": role, "authorized": True, "authorized_at": stamp,
            "pairing_code_saved_locally": True,
            "note": "Both machines must authorize each other with the same pairing code."}


def revoke_peer(peer_id: str) -> dict:
    _init()
    with training.academy_conn() as conn:
        conn.execute("UPDATE sync_peer SET authorized = 0 WHERE peer_id = ?", (str(peer_id),))
    return {"peer_id": str(peer_id), "authorized": False}


def list_peers() -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM sync_peer ORDER BY peer_id").fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data.pop("secret", None)
        data["authorized"] = bool(data.get("authorized"))
        result.append(data)
    return result


def _peer(conn, peer_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM sync_peer WHERE peer_id = ?", (peer_id,)).fetchone()
    return dict(row) if row else None


def ruleset_file_hash() -> str | None:
    target = Path(__file__).resolve().parent / "data" / "cow_rules.json"
    try:
        return hashlib.sha256(target.read_bytes()).hexdigest()[:32]
    except OSError:
        return None


def ruleset_manifest() -> dict:
    return {
        "ruleset_id": academy_sim.RULESET_ID,
        "simulation_version": academy_sim.SIM_VERSION,
        "ruleset_fingerprint": autonomous.ruleset_fingerprint(),
        "ruleset_file_hash": ruleset_file_hash(),
        "canonical_version": CANONICAL_VERSION,
        "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
        "scenario_count": len(academy_sim.SCENARIOS),
        "updated_at": _now(),
    }


# ----------------------------------------------------------------- payloads

def _payload_validated_lessons() -> dict:
    items = []
    for item in learning.trusted_knowledge():
        items.append({
            "category": item["category"], "title": item["title"], "content": item["content"],
            "status": item["status"], "confidence": float(item["confidence"]),
            "evidence_count": int(item["evidence_count"]),
            "source_refs": item.get("source_refs") or [],
            "version": int(item.get("version") or 1),
            "updated_at": item.get("updated_at"),
            "content_hash": _sha256(_canonical({"title": item["title"],
                                                "content": item["content"]})),
        })
    return {"items": items, "count": len(items),
            "note": "Only active promoted validated strategic lessons are exported."}


def _payload_knowledge_revisions() -> dict:
    revisions = []
    for item in learning.knowledge_items(category="validated_strategic_lessons"):
        for revision in learning.knowledge_revisions(int(item["id"])):
            revisions.append({
                "remote_key": item["title"], "remote_version": int(revision.get("version") or 0),
                "action": revision.get("action"), "note": revision.get("note") or "",
                "created_at": revision.get("created_at"),
                "remote_item_version": int(item.get("version") or 1),
                "remote_status": item.get("status"),
            })
    revisions.sort(key=lambda row: (row["remote_key"], row["remote_version"], row["action"]))
    return {"revisions": revisions, "count": len(revisions)}


def _payload_supervisor_findings(limit: int = 200) -> dict:
    training.init_academy()
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM supervisor_finding ORDER BY id DESC LIMIT ?",
                            (int(limit),)).fetchall()
        assessments = conn.execute(
            "SELECT id, owner_id, verdict, summary_json, created_at "
            "FROM supervisor_assessment ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall() \
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='supervisor_assessment'").fetchone() else []
    findings = [{"remote_id": row["id"], "kind": row["kind"], "severity": row["severity"],
                 "title": row["title"], "detail": row["detail"], "status": row["status"],
                 "campaign_id": row["campaign_id"], "created_at": row["created_at"]}
                for row in rows]
    assessment_rows = []
    for row in assessments:
        summary = _loads(row["summary_json"], {})
        assessment_rows.append({
            "remote_id": row["id"], "owner_id": row["owner_id"],
            "scenario": summary.get("scenario") if isinstance(summary, dict) else None,
            "verdict": row["verdict"], "summary": summary,
            "created_at": row["created_at"],
        })
    return {"findings": findings, "assessments": assessment_rows,
            "count": len(findings), "assessment_count": len(assessment_rows),
            "note": "Supervisor findings and assessments are advisory and are never auto-executed."}


def _payload_training_progress() -> dict:
    status = autonomous.cycle_status()
    cycle = status.get("cycle")
    metrics = autonomous.cycle_metrics(cycle_id=cycle["id"]) if cycle else {}
    curricula = []
    if cycle:
        try:
            curricula = autonomous.curriculum_rows(int(cycle["owner_id"]))
        except Exception:                     # noqa: BLE001
            curricula = []
    long_term = []
    try:
        long_term = autonomous.list_long_term_campaigns(limit=10)
    except Exception:                     # noqa: BLE001
        long_term = []
    return {
        "cycle": ({key: cycle.get(key) for key in
                   ("id", "owner_id", "status", "goal", "iterations", "checkups", "checkpoints",
                    "started_at", "updated_at", "last_iteration_at", "last_note", "wait_reason",
                    "last_error", "thread_name", "cpu_seconds", "peak_ram_mb")}
                  if cycle else None),
        "cycle_status": {key: status.get(key) for key in
                         ("active", "worker_count", "note", "daily_work_seconds")},
        "metrics": {key: metrics.get(key) for key in
                    ("iterations", "total_duration_s", "total_cpu_seconds", "peak_ram_mb",
                     "genuine_improvements", "difficulty_changes", "verdicts",
                     "avg_score_delta", "avg_objective_delta", "lessons_recorded")}
        if metrics else {},
        "curriculum": [{"scenario": row.get("scenario"), "difficulty": row.get("difficulty"),
                        "attempts": row.get("attempts"), "priority": row.get("priority"),
                        "last_verdict": row.get("last_verdict")} for row in curricula],
        "long_term_campaigns": [{"id": row.get("id"), "title": row.get("title"),
                                 "scenario": row.get("scenario"), "status": row.get("status"),
                                 "turns_run": row.get("turns_run"),
                                 "score": row.get("score"),
                                 "objective_progress": row.get("objective_progress")}
                                for row in long_term],
        "exported_at": _now(),
        "note": "Progress is advisory status, not a command. Receivers do not start work from it.",
    }


def _payload_ruleset_update() -> dict:
    manifest = ruleset_manifest()
    manifest.update({
        "version": 1,
        "update_kind": "metadata_manifest_only",
        "notes": ("Manifest and version metadata only. No script or code is sent. "
                  "Receivers store it for review and never replace simulator code automatically."),
    })
    return manifest


def _payload_gameplay_evidence(evidence_ids: list[int] | None = None,
                               limit: int = 8) -> dict:
    if evidence_ids:
        items = [evidence_library.get(int(item_id)) for item_id in evidence_ids]
        items = [item for item in items if item]
    else:
        items = evidence_library.recent_items(limit=limit)
    exported = []
    skipped = []
    for item in items:
        path = Path(item.get("path") or "")
        try:
            size = path.stat().st_size
        except OSError:
            skipped.append({"id": item.get("id"), "reason": "file missing"})
            continue
        if size > MAX_EVIDENCE_FILE_BYTES:
            skipped.append({"id": item.get("id"), "reason": "file too large for selected evidence"})
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            skipped.append({"id": item.get("id"), "reason": str(exc)})
            continue
        trust = evidence_library.evidence_trust(item)
        exported.append({
            "remote_id": item.get("id"), "category": item.get("category"),
            "screen": item.get("screen"), "label": item.get("label"),
            "session": item.get("session"), "source": item.get("source"),
            "captured_at": item.get("captured_at"),
            "provenance": item.get("provenance") or {},
            "content_hash": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "file_name": path.name, "content_base64": base64.b64encode(raw).decode("ascii"),
            "trust_status": trust.get("status"),
            "trusted_as_fact": bool(trust.get("trusted_as_fact")),
        })
    return {"items": exported, "count": len(exported), "skipped": skipped,
            "note": ("Selected evidence only. Unverified OCR stays flagged and is never treated "
                     "as an established fact.")}


def _payload_for(package_type: str, payload: dict | None) -> dict:
    if payload is not None:
        return dict(payload)
    if package_type == "validated_lessons":
        return _payload_validated_lessons()
    if package_type == "knowledge_revisions":
        return _payload_knowledge_revisions()
    if package_type == "supervisor_findings":
        return _payload_supervisor_findings()
    if package_type == "training_progress":
        return _payload_training_progress()
    if package_type == "ruleset_update":
        return _payload_ruleset_update()
    if package_type == "gameplay_evidence":
        return _payload_gameplay_evidence()
    raise ValueError(f"Unknown sync package type: {package_type}")


# --------------------------------------------------------------- envelopes

def _sign_body(body: dict, secret: str) -> dict:
    checksum = _sha256(_canonical(body))
    signed = dict(body)
    signed["checksum"] = checksum
    signed["signature"] = hmac.new(secret.encode("utf-8"), checksum.encode("utf-8"),
                                   hashlib.sha256).hexdigest()
    return signed


def make_package(package_type: str, recipient: str, payload: dict,
                 sender: str | None = None) -> dict:
    _init()
    if package_type not in PACKAGE_TYPES:
        raise ValueError(f"Unknown sync package type: {package_type}")
    with training.academy_conn() as conn:
        local = _local_sender(conn)
        seq = int(_get_setting(conn, "export_sequence", 0) or 0) + 1
        _set_setting(conn, "export_sequence", seq)
        sender = sender or local["peer_id"]
        if sender != local["peer_id"]:
            raise ValueError("Sender must match the local sync identity.")
        fingerprint = autonomous.ruleset_fingerprint()
        body = {
            "kind": PACKAGE_KIND, "format_version": SYNC_FORMAT_VERSION,
            "canonical_app": CANONICAL_NAME, "canonical_version": CANONICAL_VERSION,
            "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
            "protocol_version": worker_protocol.PROTOCOL_VERSION,
            "ruleset_id": academy_sim.RULESET_ID,
            "ruleset_fingerprint": fingerprint,
            "package_id": uuid.uuid4().hex, "sequence": seq,
            "sender": sender, "sender_role": local["role"], "recipient": str(recipient),
            "package_type": package_type, "created_at": _now(),
            "payload": payload, "payload_hash": _sha256(_canonical(payload)),
            "note": "Local exchange package. No remote service or automatic code execution.",
        }
        signed = _sign_body(body, local["secret"])
        conn.execute(
            "INSERT INTO sync_package (package_id, sender, recipient, package_type, sequence, "
            "checksum, direction, status, detail_json, created_at, processed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (signed["package_id"], sender, recipient, package_type, seq, signed["checksum"],
             "outbound", "exported", json.dumps({"payload_hash": signed["payload_hash"]}),
             signed["created_at"], signed["created_at"]))
    return signed


def export_package(package_type: str, recipient: str, custom_dir: str | Path | None = None,
                   payload: dict | None = None) -> dict:
    """Create one signed package and write it atomically to the exchange folder."""
    _init()
    with training.academy_conn() as conn:
        peer = _peer(conn, str(recipient))
    if peer is None or not peer.get("authorized"):
        raise ValueError(f"Recipient '{recipient}' is not authorized. Authorize the peer first.")
    data = _payload_for(package_type, payload)
    package = make_package(package_type, recipient, data)
    folder = exchange_dir(custom_dir)
    name = (f"sync-{int(package['sequence']):08d}-{package_type}-"
            f"{package['package_id'][:12]}.json")
    target = folder / name
    temp = folder / (name + f".part-{os.getpid()}")
    wire = json.dumps(package, sort_keys=True, indent=2, default=str)
    temp.write_text(wire, encoding="utf-8")
    os.replace(temp, target)
    return {"exported": True, "package_type": package_type, "package_id": package["package_id"],
            "sequence": package["sequence"], "recipient": recipient,
            "file": str(target), "bytes": len(wire.encode("utf-8")),
            "checksum": package["checksum"], "payload_count": _payload_count(package_type, data)}


def export_all(recipient: str, custom_dir: str | Path | None = None,
               evidence_ids: list[int] | None = None,
               package_types: list[str] | None = None) -> dict:
    types = list(package_types or PACKAGE_TYPES)
    packages = []
    for package_type in types:
        payload = None
        if package_type == "gameplay_evidence":
            payload = _payload_gameplay_evidence(evidence_ids)
        try:
            packages.append(export_package(package_type, recipient, custom_dir, payload=payload))
        except ValueError as exc:
            packages.append({"exported": False, "package_type": package_type,
                             "reason": str(exc)})
    with training.academy_conn() as conn:
        _set_setting(conn, "last_export_at", _now())
    return {"exported": sum(1 for item in packages if item.get("exported")),
            "recipient": recipient, "packages": packages,
            "exchange_dir": str(exchange_dir(custom_dir)), "no_network_service": True}


def _change_digest(package_type: str, payload: dict) -> str:
    """Stable payload digest that ignores volatile export timestamps."""
    try:
        stable = json.loads(_canonical(payload))
    except (TypeError, json.JSONDecodeError):
        stable = payload
    if isinstance(stable, dict) and package_type == "ruleset_update":
        stable.pop("updated_at", None)
    if isinstance(stable, dict) and package_type == "training_progress":
        stable.pop("exported_at", None)
        status = stable.get("cycle_status")
        if isinstance(status, dict):
            status.pop("daily_work_seconds", None)
        cycle = stable.get("cycle")
        if isinstance(cycle, dict):
            cycle.pop("updated_at", None)
    return _sha256(_canonical(stable))


def export_changes(recipient: str, custom_dir: str | Path | None = None,
                   evidence_ids: list[int] | None = None,
                   package_types: list[str] | None = None,
                   force: bool = False) -> dict:
    """Export only changed signed packages. Unchanged types are skipped."""
    _init()
    with training.academy_conn() as conn:
        peer = _peer(conn, str(recipient))
        hashes = _get_setting(conn, "export_hashes", {}) or {}
    if peer is None or not peer.get("authorized"):
        return {"exported": 0, "unchanged": 0, "recipient": recipient,
                "packages": [], "reason": "recipient is not authorized"}
    types = list(package_types or PACKAGE_TYPES)
    packages = []
    exported_count = 0
    unchanged_count = 0
    if not isinstance(hashes, dict):
        hashes = {}
    for package_type in types:
        payload = _payload_for(package_type, None)
        if package_type == "gameplay_evidence":
            payload = _payload_gameplay_evidence(evidence_ids)
        digest = _change_digest(package_type, payload)
        key = f"{recipient}:{package_type}"
        if not force and hashes.get(key) == digest:
            unchanged_count += 1
            packages.append({"exported": False, "unchanged": True,
                             "package_type": package_type, "recipient": recipient})
            continue
        try:
            result = export_package(package_type, recipient, custom_dir, payload=payload)
        except ValueError as exc:
            packages.append({"exported": False, "package_type": package_type,
                             "recipient": recipient, "reason": str(exc)})
            continue
        exported_count += 1
        packages.append(result)
        hashes[key] = digest
        with training.academy_conn() as conn:
            _set_setting(conn, "export_hashes", hashes)
    if exported_count:
        with training.academy_conn() as conn:
            _set_setting(conn, "last_export_at", _now())
    return {"exported": exported_count, "unchanged": unchanged_count,
            "recipient": recipient, "packages": packages,
            "exchange_dir": str(exchange_dir(custom_dir)), "no_network_service": True}


def sync_cycle(custom_inbox: str | Path | None = None,
               custom_outbox: str | Path | None = None,
               recipient: str | None = None) -> dict:
    """One automatic cycle: import signed inbox packages, export changed outbox packages.

    The transport between computers is separate and user-controlled. This function
    only touches local files and SQLite. It never opens a network connection.
    """
    _init()
    inbox = exchange_dir(custom_inbox)
    outbox = exchange_dir(custom_outbox)
    imported = import_packages(inbox)
    local = local_identity(create=True) or {}
    recipients = [str(recipient)] if recipient else [
        peer["peer_id"] for peer in list_peers()
        if peer.get("authorized") and peer.get("peer_id") != local.get("peer_id")]
    exports = []
    exported_total = 0
    unchanged_total = 0
    for peer_id in recipients:
        result = export_changes(peer_id, outbox)
        exports.append(result)
        exported_total += int(result.get("exported") or 0)
        unchanged_total += int(result.get("unchanged") or 0)
    return {"ran": True, "inbox": str(inbox), "outbox": str(outbox),
            "imported": int(imported.get("imported") or 0),
            "quarantined": int(imported.get("quarantined") or 0),
            "rejected": int(imported.get("rejected") or 0),
            "unauthorized": int(imported.get("unauthorized") or 0),
            "duplicates": int(imported.get("duplicates") or 0),
            "stale": int(imported.get("stale") or 0),
            "exported": exported_total, "unchanged": unchanged_total,
            "recipients": recipients, "import_result": imported, "export_results": exports,
            "no_network_service": True, "completed_at": _now()}


def _payload_count(package_type: str, payload: dict) -> int:
    if package_type == "validated_lessons":
        return len(payload.get("items") or [])
    if package_type == "knowledge_revisions":
        return len(payload.get("revisions") or [])
    if package_type == "supervisor_findings":
        return len(payload.get("findings") or [])
    if package_type == "gameplay_evidence":
        return len(payload.get("items") or [])
    return 1


def validate_package(package: dict, peer: dict | None = None) -> dict:
    """Validate structure, version, checksum, payload hash and signature."""
    if not isinstance(package, dict):
        raise ValueError("Package is not a JSON object.")
    if package.get("kind") != PACKAGE_KIND:
        raise ValueError("Wrong package kind.")
    if package.get("canonical_app") != CANONICAL_NAME:
        raise ValueError("Package is not for Local War Cabinet.")
    if package.get("canonical_version") != CANONICAL_VERSION:
        raise ValueError("Version mismatch: package canonical version does not match.")
    if int(package.get("format_version") or 0) != SYNC_FORMAT_VERSION:
        raise ValueError("Version mismatch: sync format version is not supported.")
    if int(package.get("knowledge_format_version") or 0) != KNOWLEDGE_FORMAT_VERSION:
        raise ValueError("Version mismatch: knowledge format is not supported.")
    if package.get("package_type") not in PACKAGE_TYPES:
        raise ValueError("Unknown package type.")
    if not package.get("package_id") or not package.get("sender"):
        raise ValueError("Package id or sender is missing.")
    body = {key: value for key, value in package.items()
            if key not in ("checksum", "signature")}
    expected = _sha256(_canonical(body))
    if package.get("checksum") != expected:
        raise ValueError("Corrupted package: checksum mismatch.")
    if package.get("payload_hash") != _sha256(_canonical(package.get("payload") or {})):
        raise ValueError("Corrupted package: payload hash mismatch.")
    if peer is not None:
        expected_sig = hmac.new(str(peer.get("secret") or "").encode("utf-8"),
                                expected.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(package.get("signature") or ""), expected_sig):
            raise ValueError("Unauthorized or corrupted package: signature does not match the "
                             "authorized peer.")
    return package


# --------------------------------------------------------------- import

def _record_package(conn, package: dict, direction: str, status: str, detail: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO sync_package (package_id, sender, recipient, package_type, "
        "sequence, checksum, direction, status, detail_json, created_at, processed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (package.get("package_id"), package.get("sender"), package.get("recipient"),
         package.get("package_type"), package.get("sequence"), package.get("checksum"),
         direction, status, json.dumps(detail, default=str),
         package.get("created_at"), _now()))


def _quarantine(path: Path, folder: Path, status: str, detail: dict, package: dict | None = None):
    target_dir = folder / "quarantine"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / path.name
    try:
        os.replace(path, target)
    except OSError:
        pass
    _init()
    with training.academy_conn() as conn:
        if package:
            _record_package(conn, package, "inbound", status, detail)
        _set_setting(conn, "last_error", f"{status}: {detail.get('reason') or detail}")


def _processed(path: Path, folder: Path) -> None:
    target_dir = folder / "processed"
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(path, target_dir / path.name)
    except OSError:
        pass


def _content_hash(item: dict) -> str:
    return _sha256(_canonical({"title": item.get("title"), "content": item.get("content")}))


def _record_conflict(conn, package: dict, item_key: str, local: dict | None,
                     remote: dict, reason: str) -> int:
    cur = conn.execute(
        "INSERT INTO sync_conflict (package_id, sender, item_key, local_json, remote_json, "
        "reason, status, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (package.get("package_id"), package.get("sender"), str(item_key),
         json.dumps(local or {}, default=str), json.dumps(remote or {}, default=str),
         reason, "open", _now()))
    return int(cur.lastrowid)


def _import_lessons(conn, package: dict, payload: dict) -> dict:
    counts = {"imported": 0, "updated": 0, "duplicates": 0, "conflicts": 0,
              "rolled_back_kept": 0, "rejected": 0}
    sender = package.get("sender")
    package_id = package.get("package_id")
    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("Validated lesson package has no item list.")
    for raw in items:
        item = raw if isinstance(raw, dict) else {}
        title = str(item.get("title") or "").strip()
        content = str(item.get("content") or "").strip()
        refs = item.get("source_refs") or []
        try:
            confidence = float(item.get("confidence") or 0.0)
            evidence = int(item.get("evidence_count") or 0)
            version = int(item.get("version") or 1)
        except (TypeError, ValueError):
            counts["rejected"] += 1
            continue
        valid = (title and content and isinstance(refs, list) and refs
                 and item.get("category") == "validated_strategic_lessons"
                 and item.get("status") == "promoted" and item.get("active", True)
                 and confidence >= learning.MIN_CONFIDENCE
                 and evidence >= learning.MIN_EVIDENCE
                 and item.get("content_hash") in (None, _content_hash(item)))
        if not valid:
            counts["rejected"] += 1
            _record_conflict(conn, package, title or "unknown", None, item,
                             "lesson failed validation safeguards")
            continue
        key = title
        remote_hash = _content_hash(item)
        mapped = conn.execute("SELECT * FROM sync_item_map WHERE peer_id = ? AND remote_key = ?",
                              (sender, key)).fetchone()
        if mapped:
            local = learning.knowledge_item(int(mapped["local_item_id"]))
            if local is None:
                conn.execute("DELETE FROM sync_item_map WHERE peer_id = ? AND remote_key = ?",
                             (sender, key))
                mapped = None
        if mapped:
            local = learning.knowledge_item(int(mapped["local_item_id"]))
            if local.get("status") == "rolled_back" or not local.get("active"):
                counts["rolled_back_kept"] += 1
                _record_conflict(conn, package, key, local, item,
                                 "local rollback is preserved; stale or rolled-back lesson not reimported")
                continue
            local_hash = _content_hash(local)
            if local_hash == remote_hash:
                counts["duplicates"] += 1
                if version > int(mapped["remote_version"] or 0):
                    conn.execute("UPDATE sync_item_map SET remote_version = ?, updated_at = ? "
                                 "WHERE peer_id = ? AND remote_key = ?",
                                 (version, _now(), sender, key))
                continue
            if version <= int(mapped["remote_version"] or 0):
                counts["conflicts"] += 1
                _record_conflict(conn, package, key, local, item,
                                 "remote version is stale or conflicting; local kept")
                continue
            before = dict(local)
            conn.execute(
                "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
                "VALUES (?,?,?,?,?)",
                (package_id, "knowledge_item_update", int(local["id"]),
                 json.dumps(before, default=str), _now()))
            new_version = int(local.get("version") or 1) + 1
            new_refs = list(local.get("source_refs") or [])
            sync_ref = {"sync_origin": "peer_package", "package_id": package_id,
                        "authorized_sender": sender, "remote_version": version,
                        "validated_by": "remote supervisor and signed package"}
            if sync_ref not in new_refs:
                new_refs.append(sync_ref)
            conn.execute(
                "UPDATE knowledge_item SET title = ?, content = ?, confidence = ?, "
                "evidence_count = ?, source_refs = ?, status = 'promoted', active = 1, "
                "version = ?, updated_at = ? WHERE id = ?",
                (title, content, confidence, evidence, json.dumps(new_refs), new_version,
                 _now(), int(local["id"])))
            conn.execute(
                "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, note, "
                "created_at) VALUES (?,?,?,?,?,?)",
                (int(local["id"]), new_version, "sync_update", json.dumps(before, default=str),
                 f"Updated from verified package {package_id} from {sender}", _now()))
            conn.execute(
                "UPDATE sync_item_map SET remote_version = ?, content_hash = ?, updated_at = ? "
                "WHERE peer_id = ? AND remote_key = ?",
                (version, remote_hash, _now(), sender, key))
            counts["updated"] += 1
            continue
        # Not mapped yet: guard against a different local lesson with the same title.
        existing_same_title = None
        for local in learning.knowledge_items(category="validated_strategic_lessons"):
            if str(local.get("title") or "").strip() == title:
                existing_same_title = local
                break
        if existing_same_title:
            if _content_hash(existing_same_title) == remote_hash:
                conn.execute(
                    "INSERT OR REPLACE INTO sync_item_map (peer_id, remote_key, local_item_id, "
                    "remote_version, content_hash, updated_at) VALUES (?,?,?,?,?,?)",
                    (sender, key, int(existing_same_title["id"]), version, remote_hash, _now()))
                counts["duplicates"] += 1
            else:
                counts["conflicts"] += 1
                _record_conflict(conn, package, key, existing_same_title, item,
                                 "same title exists locally with different content; local kept")
            continue
        refs_with_origin = list(refs) + [{
            "sync_origin": "peer_package", "package_id": package_id,
            "authorized_sender": sender, "remote_version": version,
            "validated_by": "remote supervisor and signed package",
        }]
        conn.commit()
        proposal = learning.propose_knowledge(
            "validated_strategic_lessons", title, content, evidence_count=evidence,
            confidence=confidence, source_refs=refs_with_origin)
        conn.commit()
        promoted = learning.promote_knowledge(
            proposal["id"], supervisor_approved=True,
            note=f"Imported signed validated lesson package {package_id} from {sender}")
        conn.commit()
        if not promoted.get("promoted"):
            counts["rejected"] += 1
            _record_conflict(conn, package, key, proposal, item,
                             promoted.get("reason") or "local promotion guard rejected lesson")
            continue
        local_id = int(proposal["id"])
        conn.execute(
            "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
            "VALUES (?,?,?,?,?)",
            (package_id, "knowledge_item_new", local_id,
             json.dumps({"proposal": proposal}, default=str), _now()))
        conn.execute(
            "INSERT OR REPLACE INTO sync_item_map (peer_id, remote_key, local_item_id, "
            "remote_version, content_hash, updated_at) VALUES (?,?,?,?,?,?)",
            (sender, key, local_id, version, remote_hash, _now()))
        counts["imported"] += 1
    return counts


def _import_revisions(conn, package: dict, payload: dict) -> dict:
    revisions = payload.get("revisions")
    if not isinstance(revisions, list):
        raise ValueError("Knowledge revision package has no revision list.")
    counts = {"recorded": 0, "rollbacks_propagated": 0, "skipped": 0}
    sender = package.get("sender")
    for raw in revisions:
        if not isinstance(raw, dict) or not raw.get("remote_key"):
            counts["skipped"] += 1
            continue
        key = str(raw.get("remote_key"))
        action = str(raw.get("action") or "")
        note = str(raw.get("note") or "")
        version = int(raw.get("remote_version") or 0)
        conn.execute(
            "INSERT INTO sync_knowledge_revision (package_id, sender, remote_key, remote_version, "
            "action, note, created_at) VALUES (?,?,?,?,?,?,?)",
            (package.get("package_id"), sender, key, version, action, note, _now()))
        counts["recorded"] += 1
        if action not in ("rolled_back", "rollback"):
            continue
        mapped = conn.execute("SELECT * FROM sync_item_map WHERE peer_id = ? AND remote_key = ?",
                              (sender, key)).fetchone()
        if not mapped:
            counts["skipped"] += 1
            continue
        local = learning.knowledge_item(int(mapped["local_item_id"]))
        if not local or local.get("status") == "rolled_back" or not local.get("active"):
            counts["skipped"] += 1
            continue
        if version < int(mapped["remote_version"] or 0):
            counts["skipped"] += 1
            continue
        before = dict(local)
        conn.execute(
            "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
            "VALUES (?,?,?,?,?)",
            (package.get("package_id"), "knowledge_item_peer_rollback",
             int(local["id"]), json.dumps(before, default=str), _now()))
        conn.commit()
        result = learning.rollback_knowledge(
            int(local["id"]),
            note=f"Rolled back by remote revision package {package.get('package_id')} from {sender}")
        conn.commit()
        if result.get("rolled_back"):
            counts["rollbacks_propagated"] += 1
            conn.execute("UPDATE sync_item_map SET remote_version = ?, updated_at = ? "
                         "WHERE peer_id = ? AND remote_key = ?",
                         (version, _now(), sender, key))
    return counts


def _import_findings(conn, package: dict, payload: dict) -> dict:
    findings = payload.get("findings") or []
    if not isinstance(findings, list):
        raise ValueError("Findings package has no findings list.")
    count = 0
    for raw in findings:
        if not isinstance(raw, dict) or not raw.get("title"):
            continue
        conn.execute(
            "INSERT INTO sync_supervisor_finding (package_id, sender, remote_id, kind, severity, "
            "title, detail, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (package.get("package_id"), package.get("sender"), raw.get("remote_id"),
             raw.get("kind"), raw.get("severity"), str(raw.get("title"))[:300],
             raw.get("detail"), raw.get("created_at")))
        count += 1
    if count:
        conn.execute(
            "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
            "VALUES (?,?,?,?,?)", (package.get("package_id"), "sync_finding_rows", 0,
                                   json.dumps({"count": count}), _now()))
    return {"findings_imported": count}


def _import_progress(conn, package: dict, payload: dict) -> dict:
    cur = conn.execute(
        "INSERT OR REPLACE INTO sync_progress (package_id, sender, snapshot_json, created_at) "
        "VALUES (?,?,?,?)",
        (package.get("package_id"), package.get("sender"),
         json.dumps(payload, default=str), _now()))
    progress_id = int(conn.execute("SELECT id FROM sync_progress WHERE package_id = ?",
                                   (package.get("package_id"),)).fetchone()["id"])
    conn.execute(
        "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
        "VALUES (?,?,?,?,?)", (package.get("package_id"), "sync_progress_row", progress_id,
                               json.dumps({"inserted": True}), _now()))
    return {"progress_saved": 1}


def _import_ruleset(conn, package: dict, payload: dict) -> dict:
    local = ruleset_manifest()
    incoming = {
        "ruleset_id": payload.get("ruleset_id"),
        "simulation_version": payload.get("simulation_version"),
        "fingerprint": payload.get("ruleset_fingerprint") or payload.get("fingerprint"),
        "version": int(payload.get("version") or 1),
        "ruleset_file_hash": payload.get("ruleset_file_hash"),
    }
    same_canonical = (payload.get("canonical_version") in (None, CANONICAL_VERSION)
                      and int(payload.get("knowledge_format_version") or KNOWLEDGE_FORMAT_VERSION)
                      == KNOWLEDGE_FORMAT_VERSION)
    compatible = (same_canonical and incoming["ruleset_id"] == local["ruleset_id"]
                  and incoming["simulation_version"] == local["simulation_version"]
                  and incoming["fingerprint"] == local["ruleset_fingerprint"])
    accepted_version = int(_get_setting(conn, "accepted_ruleset_version", 0) or 0)
    if not same_canonical:
        status = "version_mismatch"
    elif not compatible:
        status = "pending_review"
    elif incoming["version"] < accepted_version:
        status = "stale"
    else:
        status = "accepted_metadata_only"
        _set_setting(conn, "accepted_ruleset_version", incoming["version"])
    cur = conn.execute(
        "INSERT INTO sync_ruleset_update (package_id, sender, version, ruleset_id, "
        "simulation_version, fingerprint, status, detail_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (package.get("package_id"), package.get("sender"), incoming["version"],
         incoming["ruleset_id"], incoming["simulation_version"], incoming["fingerprint"],
         status, json.dumps({"local": local, "incoming": incoming,
                             "message": ("Metadata stored only. No code or simulator files "
                                         "were changed.")}, default=str), _now()))
    conn.execute(
        "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
        "VALUES (?,?,?,?,?)", (package.get("package_id"), "sync_ruleset_row",
                               int(cur.lastrowid), json.dumps({"status": status}), _now()))
    return {"ruleset_status": status, "ruleset_accepted": status == "accepted_metadata_only",
            "version_mismatch": not same_canonical, "no_code_executed": True}


def _import_evidence(conn, package: dict, payload: dict) -> dict:
    items = payload.get("items") or []
    if not isinstance(items, list):
        raise ValueError("Evidence package has no item list.")
    counts = {"imported": 0, "duplicates": 0, "rejected": 0}
    for raw in items:
        if not isinstance(raw, dict) or not raw.get("screen"):
            counts["rejected"] += 1
            continue
        try:
            blob = base64.b64decode(str(raw.get("content_base64") or ""), validate=True)
        except ValueError:
            counts["rejected"] += 1
            continue
        if len(blob) > MAX_EVIDENCE_FILE_BYTES or _sha256(blob) != raw.get("content_hash"):
            counts["rejected"] += 1
            continue
        temp_dir = Path(tempfile.mkdtemp(prefix="lwc_sync_evidence_"))
        try:
            temp_file = temp_dir / (str(raw.get("file_name") or "evidence.png").replace("/", "_")
                                    .replace("\\", "_"))
            temp_file.write_bytes(blob)
            provenance = dict(raw.get("provenance") or {})
            provenance.update({
                "sync_origin": "signed_package", "sync_sender": package.get("sender"),
                "sync_package_id": package.get("package_id"),
                "remote_trust_status": raw.get("trust_status"),
                "unverified_ocr": not bool(raw.get("trusted_as_fact")),
                "sync_note": "Received evidence keeps its OCR trust label and is never a fact.",
            })
            result = evidence_library.collect(
                0, temp_file, screen=raw.get("screen"), label=raw.get("label") or "",
                session=raw.get("session") or "", source="sync_package",
                provenance=provenance, captured_at=raw.get("captured_at"))
        except Exception as exc:              # noqa: BLE001
            counts["rejected"] += 1
            result = {"saved": False, "reason": str(exc)}
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        if result.get("saved"):
            counts["imported"] += 1
            cur = conn.execute(
                "INSERT INTO sync_evidence (package_id, sender, remote_id, local_evidence_id, "
                "category, trusted_as_fact, created_at) VALUES (?,?,?,?,?,?,?)",
                (package.get("package_id"), package.get("sender"), raw.get("remote_id"),
                 int(result["id"]), result.get("category") or raw.get("category"),
                 1 if raw.get("trusted_as_fact") else 0, _now()))
            conn.execute(
                "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
                "VALUES (?,?,?,?,?)", (package.get("package_id"), "sync_evidence_row",
                                       int(cur.lastrowid), json.dumps({"inserted": True}), _now()))
        elif result.get("duplicate"):
            counts["duplicates"] += 1
        else:
            counts["rejected"] += 1
    return counts


def _dispatch_import(conn, package: dict) -> tuple[dict, str]:
    package_type = package.get("package_type")
    payload = package.get("payload") or {}
    if package_type == "validated_lessons":
        result = _import_lessons(conn, package, payload)
        status = "imported"
        if result.get("conflicts"):
            status = "imported_with_conflicts"
        elif result.get("imported", 0) == 0 and result.get("updated", 0) == 0:
            status = "duplicate_or_rejected"
        return result, status
    if package_type == "knowledge_revisions":
        result = _import_revisions(conn, package, payload)
        return result, "imported"
    if package_type == "supervisor_findings":
        return _import_findings(conn, package, payload), "imported"
    if package_type == "training_progress":
        return _import_progress(conn, package, payload), "imported"
    if package_type == "ruleset_update":
        result = _import_ruleset(conn, package, payload)
        if result["ruleset_status"] == "version_mismatch":
            return result, "version_mismatch"
        return result, result["ruleset_status"]
    if package_type == "gameplay_evidence":
        result = _import_evidence(conn, package, payload)
        status = "imported_with_conflicts" if result.get("rejected") else "imported"
        return result, status
    raise ValueError(f"Unknown package type: {package_type}")


def import_packages(custom_dir: str | Path | None = None, limit: int = 200,
                    allow_ruleset_mismatch: bool = False) -> dict:
    """Validate and import pending signed packages from the exchange folder."""
    _init()
    folder = exchange_dir(custom_dir)
    local = local_identity(create=True)
    summary = {"scanned": 0, "imported": 0, "duplicates": 0, "stale": 0, "rejected": 0,
               "quarantined": 0, "unauthorized": 0, "ignored": 0, "results": [],
               "exchange_dir": str(folder), "local_peer": local["peer_id"],
               "no_network_service": True}
    if not local.get("secret"):
        raise ValueError("Local sync identity has no pairing secret.")
    files = sorted(folder.glob("*.json"))[:max(1, int(limit))]
    for path in files:
        if path.name.startswith("."):
            continue
        summary["scanned"] += 1
        try:
            package = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            summary["quarantined"] += 1
            _quarantine(path, folder, "corrupted_json", {"reason": str(exc)})
            _init()
            with training.academy_conn() as conn:
                _record_package(conn, {"package_id": f"corrupt-{path.name}", "sender": "unknown",
                                       "recipient": local["peer_id"], "package_type": "unknown",
                                       "sequence": 0, "checksum": None},
                                "inbound", "corrupted_json", {"reason": str(exc), "file": path.name})
            continue
        if not isinstance(package, dict) or package.get("kind") != PACKAGE_KIND:
            summary["ignored"] += 1
            continue
        recipient = str(package.get("recipient") or "")
        if recipient not in (local["peer_id"], "*"):
            summary["ignored"] += 1
            continue
        sender = str(package.get("sender") or "")
        if sender == local["peer_id"]:
            continue
        _init()
        with training.academy_conn() as conn:
            peer = _peer(conn, sender)
        package_id = str(package.get("package_id") or "")
        if peer is None or not peer.get("authorized"):
            summary["unauthorized"] += 1
            _quarantine(path, folder, "unauthorized_sender",
                        {"reason": "sender is not an authorized peer", "sender": sender}, package)
            continue
        try:
            validate_package(package, peer)
        except ValueError as exc:
            reason = str(exc)
            status = ("version_mismatch" if "Version mismatch" in reason else
                      "corrupted" if "Corrupt" in reason else "invalid_package")
            summary["quarantined"] += 1
            _quarantine(path, folder, status, {"reason": reason, "sender": sender}, package)
            continue
        with training.academy_conn() as conn:
            seen = conn.execute("SELECT status FROM sync_package WHERE package_id = ?",
                                (package_id,)).fetchone()
            if seen is not None:
                summary["duplicates"] += 1
                _record_package(conn, package, "inbound", "duplicate",
                                {"reason": "package id already processed", "original": seen["status"]})
                _processed(path, folder)
                continue
            sequence = int(package.get("sequence") or 0)
            last_sequence = int(peer.get("last_sequence") or 0)
            if sequence and sequence <= last_sequence:
                summary["stale"] += 1
                _record_package(conn, package, "inbound", "stale",
                                {"reason": "package sequence is older than last accepted",
                                 "sequence": sequence, "last_sequence": last_sequence})
                _processed(path, folder)
                continue
            package_type = package.get("package_type")
            if package_type != "ruleset_update" and not allow_ruleset_mismatch:
                if (package.get("ruleset_id") != academy_sim.RULESET_ID
                        or package.get("ruleset_fingerprint") != autonomous.ruleset_fingerprint()):
                    summary["rejected"] += 1
                    conn.rollback()
                    _quarantine(path, folder, "ruleset_mismatch",
                                {"reason": "ruleset id or fingerprint does not match this machine",
                                 "sender": sender}, package)
                    continue
            try:
                result, status = _dispatch_import(conn, package)
            except Exception as exc:          # noqa: BLE001 - reject bad package safely
                summary["rejected"] += 1
                conn.rollback()
                _quarantine(path, folder, "import_error",
                            {"reason": f"{type(exc).__name__}: {exc}", "sender": sender}, package)
                continue
            _record_package(conn, package, "inbound", status, result)
            conn.execute(
                "UPDATE sync_peer SET last_sequence = MAX(last_sequence, ?), last_seen_at = ?, "
                "last_sync_at = ?, last_error = NULL WHERE peer_id = ?",
                (sequence, _now(), _now(), sender))
            _set_setting(conn, "last_import_at", _now())
            _set_setting(conn, "last_sender", sender)
        summary["imported"] += 1
        summary["results"].append({"package_id": package_id, "package_type": package_type,
                                   "sender": sender, "status": status, "result": result})
        _processed(path, folder)
    return summary


# ---------------------------------------------------------- conflict/rollback

def list_conflicts(status: str | None = None) -> list[dict]:
    _init()
    with training.academy_conn() as conn:
        if status:
            rows = conn.execute("SELECT * FROM sync_conflict WHERE status = ? ORDER BY id DESC",
                                (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sync_conflict ORDER BY id DESC").fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data["local"] = _loads(data.pop("local_json"), {})
        data["remote"] = _loads(data.pop("remote_json"), {})
        result.append(data)
    return result


def resolve_conflict(conflict_id: int, resolution: str = "keep_local") -> dict:
    """Resolve a logged conflict. Default keeps local safe knowledge."""
    _init()
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM sync_conflict WHERE id = ?",
                           (int(conflict_id),)).fetchone()
        if row is None:
            return {"resolved": False, "reason": "Conflict not found."}
        if resolution not in ("keep_local", "accept_remote"):
            return {"resolved": False, "reason": "Resolution must be keep_local or accept_remote."}
        if resolution == "keep_local":
            conn.execute("UPDATE sync_conflict SET status = 'kept_local', resolved_at = ? "
                         "WHERE id = ?", (_now(), int(conflict_id)))
            return {"resolved": True, "id": int(conflict_id), "resolution": "keep_local"}
        remote = _loads(row["remote_json"], {})
        mapped = conn.execute(
            "SELECT * FROM sync_item_map WHERE peer_id = ? AND remote_key = ?",
            (row["sender"], row["item_key"])).fetchone()
        conn.commit()
        local = learning.knowledge_item(int(mapped["local_item_id"])) if mapped else None
        if local is None:
            conn.execute("UPDATE sync_conflict SET status = 'unresolved_missing_local', "
                         "resolved_at = ? WHERE id = ?", (_now(), int(conflict_id)))
            return {"resolved": False, "reason": "No mapped local lesson exists for this conflict."}
        before = dict(local)
        content = str(remote.get("content") or "").strip()
        title = str(remote.get("title") or local.get("title") or "").strip()
        if not content or not title:
            return {"resolved": False, "reason": "Remote lesson is incomplete."}
        conn.execute(
            "INSERT INTO sync_rollback (package_id, kind, record_id, before_json, created_at) "
            "VALUES (?,?,?,?,?)",
            (row["package_id"], "knowledge_item_update", int(local["id"]),
             json.dumps(before, default=str), _now()))
        new_refs = list(local.get("source_refs") or [])
        new_refs.append({"sync_origin": "conflict_resolution", "package_id": row["package_id"],
                         "authorized_sender": row["sender"], "resolution": "accepted by user"})
        version = int(local.get("version") or 1) + 1
        conn.execute(
            "UPDATE knowledge_item SET title = ?, content = ?, confidence = ?, evidence_count = ?, "
            "source_refs = ?, status = 'promoted', active = 1, version = ?, updated_at = ? "
            "WHERE id = ?",
            (title, content, float(remote.get("confidence") or local.get("confidence") or 0.0),
             int(remote.get("evidence_count") or local.get("evidence_count") or 0),
             json.dumps(new_refs), version, _now(), int(local["id"])))
        conn.execute(
            "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, note, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (int(local["id"]), version, "sync_conflict_accept", json.dumps(before, default=str),
             f"Conflict {conflict_id} resolved by accepting verified remote lesson", _now()))
        conn.execute(
            "INSERT OR REPLACE INTO sync_item_map (peer_id, remote_key, local_item_id, "
            "remote_version, content_hash, updated_at) VALUES (?,?,?,?,?,?)",
            (row["sender"], row["item_key"], int(local["id"]),
             int(remote.get("version") or 1), _content_hash(remote), _now()))
        conn.execute("UPDATE sync_conflict SET status = 'accepted_remote', resolved_at = ? "
                     "WHERE id = ?", (_now(), int(conflict_id)))
    return {"resolved": True, "id": int(conflict_id), "resolution": "accept_remote",
            "local_item_id": int(local["id"])}


def rollback_package(package_id: str) -> dict:
    """Undo the applied effects of one imported package using stored before-images."""
    _init()
    package_id = str(package_id)
    with training.academy_conn() as conn:
        package = conn.execute("SELECT * FROM sync_package WHERE package_id = ?",
                               (package_id,)).fetchone()
        if package is None:
            return {"rolled_back": False, "reason": "Package not found."}
        rows = conn.execute("SELECT * FROM sync_rollback WHERE package_id = ? ORDER BY id DESC",
                            (package_id,)).fetchall()
        undone = []
        for row in rows:
            before = _loads(row["before_json"], {})
            kind = row["kind"]
            record_id = int(row["record_id"] or 0)
            conn.commit()
            if kind == "knowledge_item_new":
                if learning.knowledge_item(record_id):
                    result = learning.rollback_knowledge(
                        record_id, note=f"Rollback of imported package {package_id}")
                    conn.commit()
                    if result.get("rolled_back"):
                        undone.append({"kind": kind, "record_id": record_id, "action": "rolled_back"})
            elif kind in ("knowledge_item_update", "knowledge_item_peer_rollback"):
                current = learning.knowledge_item(record_id)
                conn.commit()
                if not current:
                    continue
                version = int(current.get("version") or 1) + 1
                conn.execute(
                    "UPDATE knowledge_item SET title = ?, content = ?, status = ?, active = ?, "
                    "confidence = ?, evidence_count = ?, source_refs = ?, version = ?, "
                    "updated_at = ? WHERE id = ?",
                    (before.get("title") or current.get("title"),
                     before.get("content") or current.get("content"),
                     before.get("status") or current.get("status"),
                     1 if before.get("active") else 0,
                     float(before.get("confidence") or current.get("confidence") or 0.0),
                     int(before.get("evidence_count") or current.get("evidence_count") or 0),
                     json.dumps(before.get("source_refs") or current.get("source_refs") or []),
                     version, _now(), record_id))
                conn.execute(
                    "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, "
                    "note, created_at) VALUES (?,?,?,?,?,?)",
                    (record_id, version, "sync_rollback", json.dumps(dict(current), default=str),
                     f"Restored before-image from package {package_id}", _now()))
                undone.append({"kind": kind, "record_id": record_id, "action": "restored"})
            elif kind == "sync_evidence_row":
                conn.execute("DELETE FROM sync_evidence WHERE id = ?", (record_id,))
                undone.append({"kind": kind, "record_id": record_id, "action": "removed"})
            elif kind == "sync_ruleset_row":
                conn.execute("UPDATE sync_ruleset_update SET status = 'rolled_back' WHERE id = ?",
                             (record_id,))
                undone.append({"kind": kind, "record_id": record_id, "action": "marked_rolled_back"})
            elif kind == "sync_progress_row":
                conn.execute("DELETE FROM sync_progress WHERE id = ?", (record_id,))
                undone.append({"kind": kind, "record_id": record_id, "action": "removed"})
            elif kind == "sync_finding_rows":
                conn.execute("DELETE FROM sync_supervisor_finding WHERE package_id = ?",
                             (package_id,))
                undone.append({"kind": kind, "action": "removed_imported_findings"})
        # Remove mappings only for newly imported items that are now rolled back.
        # Updated or peer-rolled-back items keep their peer mapping so later
        # versioned revisions and rollbacks can still be matched safely.
        conn.execute("DELETE FROM sync_item_map WHERE local_item_id IN ("
                     "SELECT record_id FROM sync_rollback WHERE package_id = ? "
                     "AND kind = 'knowledge_item_new')", (package_id,))
        conn.execute("UPDATE sync_package SET status = 'rolled_back', processed_at = ? "
                     "WHERE package_id = ?", (_now(), package_id))
        _set_setting(conn, "last_rollback_at", _now())
    return {"rolled_back": True, "package_id": package_id,
            "actions": undone, "count": len(undone),
            "history_preserved": True}


# --------------------------------------------------------------- inspection

def pending_imports(custom_dir: str | Path | None = None) -> dict:
    """Read-only view of valid packages waiting in the exchange folder."""
    _init()
    folder = exchange_dir(custom_dir)
    local = local_identity(create=True)
    packages = []
    lessons = []
    for path in sorted(folder.glob("*.json")):
        try:
            package = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(package, dict) or package.get("kind") != PACKAGE_KIND:
            continue
        if str(package.get("recipient") or "") not in (local["peer_id"], "*"):
            continue
        if package.get("sender") == local["peer_id"]:
            continue
        peer = None
        with training.academy_conn() as conn:
            peer = _peer(conn, str(package.get("sender") or ""))
            seen = conn.execute("SELECT 1 FROM sync_package WHERE package_id = ?",
                                (package.get("package_id"),)).fetchone()
        if seen is not None:
            continue
        valid = False
        error = None
        if peer and peer.get("authorized"):
            try:
                validate_package(package, peer)
                valid = True
            except ValueError as exc:
                error = str(exc)
        else:
            error = "sender is not authorized"
        entry = {"file": path.name, "package_id": package.get("package_id"),
                 "package_type": package.get("package_type"), "sender": package.get("sender"),
                 "created_at": package.get("created_at"), "valid": valid, "error": error}
        packages.append(entry)
        if valid and package.get("package_type") == "validated_lessons":
            for item in (package.get("payload") or {}).get("items") or []:
                lessons.append({"title": item.get("title"), "content": item.get("content"),
                                "confidence": item.get("confidence"),
                                "evidence_count": item.get("evidence_count"),
                                "package_id": package.get("package_id"),
                                "sender": package.get("sender")})
    return {"exchange_dir": str(folder), "packages": packages,
            "valid_packages": sum(1 for item in packages if item["valid"]),
            "invalid_packages": sum(1 for item in packages if not item["valid"]),
            "awaiting_lessons": lessons, "awaiting_lesson_count": len(lessons)}


def sync_status(custom_dir: str | Path | None = None) -> dict:
    _init()
    local = local_identity(create=True)
    peers = list_peers()
    with training.academy_conn() as conn:
        last_import = _get_setting(conn, "last_import_at")
        last_export = _get_setting(conn, "last_export_at")
        last_rollback = _get_setting(conn, "last_rollback_at")
        last_error = _get_setting(conn, "last_error")
        packages = conn.execute("SELECT status, direction, COUNT(*) AS n FROM sync_package "
                                "GROUP BY status, direction").fetchall()
        conflicts = conn.execute("SELECT COUNT(*) AS n FROM sync_conflict WHERE status = 'open'"
                                 ).fetchone()["n"]
        findings = conn.execute("SELECT severity, title, sender, created_at "
                                "FROM sync_supervisor_finding ORDER BY id DESC LIMIT 10").fetchall()
        progress = conn.execute("SELECT sender, snapshot_json, created_at FROM sync_progress "
                                "ORDER BY id DESC LIMIT 1").fetchone()
        revisions = conn.execute("SELECT COUNT(*) AS n FROM sync_knowledge_revision").fetchone()["n"]
        evidence_count = conn.execute("SELECT COUNT(*) AS n FROM sync_evidence").fetchone()["n"]
        rulesets = [dict(row) for row in conn.execute(
            "SELECT package_id, sender, version, ruleset_id, status, created_at "
            "FROM sync_ruleset_update ORDER BY id DESC LIMIT 5").fetchall()]
    pending = pending_imports(custom_dir)
    local_view = {"peer_id": local.get("peer_id"), "role": local.get("role"),
                  "configured": bool(local.get("peer_id")), "auto": bool(local.get("auto"))}
    return {
        "local": local_view, "peers": peers, "authorized_peers": sum(1 for p in peers if p["authorized"]),
        "exchange_dir": pending["exchange_dir"],
        "last_import_at": last_import, "last_export_at": last_export,
        "last_sync_at": max([stamp for stamp in (last_import, last_export) if stamp] or [None])
        if (last_import or last_export) else None,
        "last_rollback_at": last_rollback, "last_error": last_error,
        "packages": [dict(row) for row in packages],
        "open_conflicts": int(conflicts or 0), "revisions_recorded": int(revisions or 0),
        "evidence_imported": int(evidence_count or 0),
        "ruleset_updates": rulesets,
        "supervisor_findings": [dict(row) for row in findings],
        "latest_training_progress": (_loads(progress["snapshot_json"], {}) if progress else None),
        "latest_progress_sender": progress["sender"] if progress else None,
        "pending": pending, "awaiting_lessons": pending["awaiting_lessons"],
        "awaiting_lesson_count": pending["awaiting_lesson_count"],
        "transport": ("User-managed local exchange folder (for example a LAN shared folder). "
                      "No network service or writable shared database is used."),
        "no_network_service": True, "remote_execution": False,
    }


def sync_text(custom_dir: str | Path | None = None) -> str:
    status = sync_status(custom_dir)
    local = status["local"]
    lines = [
        "CONTROLLED KNOWLEDGE SYNCHRONIZATION (LOCAL EXCHANGE FOLDER)",
        f"Local peer: {local.get('peer_id')} ({local.get('role')}) | Authorized peers: "
        f"{status['authorized_peers']} | Exchange folder: {status['exchange_dir']}",
        f"Last import: {status.get('last_import_at') or 'never'} | Last export: "
        f"{status.get('last_export_at') or 'never'} | Open conflicts: {status['open_conflicts']}",
        "Transport: user-managed local LAN folder. No service, no socket, no shared database.",
        "",
        "AUTHORIZED PEERS",
    ]
    if status["peers"]:
        for peer in status["peers"]:
            lines.append(f"- {peer['peer_id']} role={peer['role']} "
                         f"authorized={'YES' if peer['authorized'] else 'NO'} "
                         f"last sync={peer.get('last_sync_at') or 'never'}")
    else:
        lines.append("- none. Authorize the other machine with a shared pairing code first.")
    lines.append("")
    lines.append("AWAITING IMPORT")
    lines.append(f"- Valid packages: {status['pending']['valid_packages']} | invalid: "
                 f"{status['pending']['invalid_packages']} | validated lessons awaiting import: "
                 f"{status['awaiting_lesson_count']}")
    for lesson in status["awaiting_lessons"][:8]:
        lines.append(f"  * {lesson['title']} (confidence {lesson['confidence']}, "
                     f"evidence {lesson['evidence_count']}, sender {lesson['sender']})")
    lines.append("")
    lines.append("IMPORTED SUPERVISOR FINDINGS")
    for row in status["supervisor_findings"][:8]:
        lines.append(f"- [{row['severity']}] {row['title']} (from {row['sender']})")
    if not status["supervisor_findings"]:
        lines.append("- none")
    lines.append("")
    lines.append(f"Imported evidence items: {status['evidence_imported']} | recorded revisions: "
                 f"{status['revisions_recorded']} | last error: {status.get('last_error') or 'none'}")
    return "\n".join(lines)
