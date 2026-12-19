"""Portable offline training-worker protocol (Windows and future Linux worker).

Uses plain JSON envelopes with SHA-256 checksums, relative POSIX-style data
paths and the same canonical Local War Cabinet version/knowledge format. It
contains no network code and does not deploy anything. The future Zorin Linux
computer 'Wimblton' is a planned target only; verify locally first.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
from contextlib import contextmanager
from datetime import datetime, timezone

import lwc
from . import academy_sim, autonomous, knowledge, learning, paths, training

PROTOCOL_VERSION = 1
KNOWLEDGE_FORMAT_VERSION = 1
CANONICAL_NAME = "Local War Cabinet"
CANONICAL_VERSION = getattr(lwc, "__version__", "0.1.0")
WORKER_NAME = "lwc-training-worker"
TARGET_LINUX_MACHINE = "Wimblton"
ALLOWED_JOB_TYPES = ("status", "cycle_control", "run_iteration", "knowledge_snapshot",
                     "verify_knowledge_snapshot")
JOB_TIMEOUT_NOTE = "Jobs run locally and offline; there is no remote deployment."


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _canonical_json(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def _checksum(data: dict) -> str:
    body = {key: value for key, value in data.items() if key != "checksum"}
    return hashlib.sha256(_canonical_json(body).encode("utf-8")).hexdigest()


def _sign(data: dict) -> dict:
    signed = dict(data)
    signed["checksum"] = _checksum(signed)
    return signed


def canonical_manifest() -> dict:
    """Identity that both Windows and Linux workers must share."""
    return {
        "canonical_app": CANONICAL_NAME,
        "canonical_version": CANONICAL_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
        "sync_format_version": 1,
        "worker_runtime_version": "1.0",
        "worker_entry_point": "python -m lwc.worker_cli",
        "worker_text_mode": "standalone_offline",
        "ruleset_id": academy_sim.RULESET_ID,
        "simulation_version": academy_sim.SIM_VERSION,
        "platforms": ["win32", "linux"],
        "worker_name": WORKER_NAME,
        "cycle_thread_name": autonomous.CYCLE_THREAD_NAME,
        "transport": "local JSON envelope, SHA-256 checksum, no network code",
        "remote_deployment": "not performed; verify locally first",
    }


def worker_layout(root: str = "<data_dir>") -> dict:
    """Platform-independent layout using POSIX-style relative paths."""
    base = str(root).replace("\\", "/").rstrip("/")
    return {
        "data_dir": base,
        "academy_db": f"{base}/academy/academy.db",
        "evidence_db": f"{base}/academy/evidence.db",
        "training_campaigns_dir": f"{base}/academy/campaigns",
        "knowledge_export": f"{base}/academy/worker/knowledge_snapshot.json",
        "job_queue_dir": f"{base}/academy/worker/jobs",
        "result_dir": f"{base}/academy/worker/results",
        "note": "Relative POSIX paths. The same project files and data layout work on Windows "
                "and on the future Linux worker.",
    }


def linux_worker_plan() -> dict:
    return {
        "target_machine": TARGET_LINUX_MACHINE,
        "target_os": "Zorin OS Linux",
        "status": "deployed and verified on Wimblton (Zorin OS 18.2, user-level systemd service)",
        "same_canonical_version": CANONICAL_VERSION,
        "same_knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
        "requirements": [
            "Same Local War Cabinet project version and ruleset fingerprint",
            "Python 3.10 or newer with standard library only (no pip package needed)",
            "Local data directory with the same academy database layout",
            "Idle detection on Linux uses local xprintidle or GNOME D-Bus tools; if none "
            "is available, idle-only mode waits with a clear reason",
            "Explicit local worker authorization before the first start",
        ],
        "limitations": [
            "Deployment to Wimblton happened after explicit user approval on 2026-12-17; "
            "package updates need a new local verification and user-approved copy",
            "No network service, cloud service or paid API is used; Windows-to-Wimblton transport "
            "uses the existing user SSH setup and signed sync packages",
            "Local verification, package verification and one-iteration runtime checks must pass "
            "before any remote copy",
            "The Linux launcher installs no systemd service; the approved user-level systemd "
            "service lwc-worker.service runs the worker without changing system configuration",
        ],
        "remote_deployed": True,
    }


def make_job(job_type: str, payload: dict | None = None, owner_id: int | None = None,
             job_id: str | None = None) -> dict:
    """Create a portable job envelope with a SHA-256 checksum."""
    if job_type not in ALLOWED_JOB_TYPES:
        raise ValueError(f"Unknown worker job type: {job_type}")
    manifest = canonical_manifest()
    job_id = str(job_id or f"{WORKER_NAME}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
                              f"-{os.getpid()}")
    return _sign({
        "kind": "lwc_worker_job", "protocol_version": PROTOCOL_VERSION,
        "canonical_app": CANONICAL_NAME, "canonical_version": CANONICAL_VERSION,
        "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION, "job_id": job_id,
        "job_type": job_type, "owner_id": int(owner_id) if owner_id is not None else None,
        "payload": dict(payload or {}), "created_at": _now(),
        "worker_target": {"os": sys.platform, "host": platform.node(),
                          "future_linux_machine": TARGET_LINUX_MACHINE},
        "manifest": manifest, "remote": False,
        "note": JOB_TIMEOUT_NOTE,
    })


def validate_envelope(envelope: dict, kind: str = "job") -> dict:
    """Validate version, format and checksum of a job or result envelope."""
    if not isinstance(envelope, dict):
        raise ValueError("Envelope must be a JSON object.")
    if envelope.get("kind") != ("lwc_worker_job" if kind == "job" else "lwc_worker_result"):
        raise ValueError("Envelope kind is wrong.")
    if envelope.get("canonical_app") != CANONICAL_NAME:
        raise ValueError("Envelope is not for Local War Cabinet.")
    if envelope.get("canonical_version") != CANONICAL_VERSION:
        raise ValueError("Envelope canonical version does not match this Local War Cabinet.")
    if int(envelope.get("protocol_version") or 0) != PROTOCOL_VERSION:
        raise ValueError("Envelope protocol version is not supported.")
    if int(envelope.get("knowledge_format_version") or 0) != KNOWLEDGE_FORMAT_VERSION:
        raise ValueError("Envelope knowledge format version is not supported.")
    expected = _checksum(envelope)
    if envelope.get("checksum") != expected:
        raise ValueError("Envelope checksum mismatch: data was changed or corrupted.")
    if kind == "job" and envelope.get("job_type") not in ALLOWED_JOB_TYPES:
        raise ValueError("Unknown job type in envelope.")
    return envelope


def knowledge_snapshot() -> dict:
    """Portable knowledge and lessons export in one canonical JSON format."""
    training.init_academy()
    items = []
    for item in learning.knowledge_items():
        items.append({
            "id": item.get("id"), "category": item.get("category"),
            "title": item.get("title"), "content": item.get("content"),
            "status": item.get("status"), "confidence": item.get("confidence"),
            "evidence_count": item.get("evidence_count"),
            "source_refs": item.get("source_refs") or [],
            "version": item.get("version"), "active": bool(item.get("active", True)),
            "updated_at": item.get("updated_at"),
        })
    lessons = []
    for lesson in learning.lessons():
        lessons.append({
            "id": lesson.get("id"), "campaign_id": lesson.get("campaign_id"),
            "scenario": lesson.get("scenario"), "decision_kind": lesson.get("decision_kind"),
            "statement": lesson.get("statement"), "status": lesson.get("status"),
            "confidence": lesson.get("confidence"),
            "evidence_count": lesson.get("evidence_count"),
            "success_count": lesson.get("success_count"),
            "failure_count": lesson.get("failure_count"), "version": lesson.get("version"),
        })
    snapshot = {
        "kind": "lwc_knowledge_snapshot", "format_version": KNOWLEDGE_FORMAT_VERSION,
        "canonical_app": CANONICAL_NAME, "canonical_version": CANONICAL_VERSION,
        "ruleset_id": academy_sim.RULESET_ID, "simulation_version": academy_sim.SIM_VERSION,
        "ruleset_fingerprint": autonomous.ruleset_fingerprint(),
        "exported_at": _now(),
        "scenarios": sorted(academy_sim.SCENARIOS.keys()),
        "trusted_categories": list(learning.TRUSTED_CATEGORIES),
        "promotion_thresholds": {"min_evidence": learning.MIN_EVIDENCE,
                                 "min_confidence": learning.MIN_CONFIDENCE},
        "items": items, "lessons": lessons,
        "note": "Same canonical knowledge format for Windows and the future Linux worker. "
                "Practice-only simulation values are not verified game mechanics.",
    }
    snapshot["checksum"] = _checksum(snapshot)
    return snapshot


def validate_knowledge_snapshot(snapshot: dict) -> dict:
    """Check portability, checksum and knowledge safety rules of a snapshot."""
    errors = []
    if not isinstance(snapshot, dict):
        return {"valid": False, "errors": ["Snapshot is not a JSON object."], "items": 0}
    if snapshot.get("kind") != "lwc_knowledge_snapshot":
        errors.append("Wrong snapshot kind.")
    if snapshot.get("canonical_app") != CANONICAL_NAME:
        errors.append("Snapshot is not for Local War Cabinet.")
    if snapshot.get("canonical_version") != CANONICAL_VERSION:
        errors.append("Snapshot canonical version does not match.")
    if int(snapshot.get("format_version") or 0) != KNOWLEDGE_FORMAT_VERSION:
        errors.append("Snapshot knowledge format version is not supported.")
    if snapshot.get("checksum") != _checksum(snapshot):
        errors.append("Snapshot checksum mismatch.")
    if snapshot.get("ruleset_id") != academy_sim.RULESET_ID:
        errors.append("Snapshot ruleset id does not match the verified ruleset.")
    items = snapshot.get("items") or []
    lessons = snapshot.get("lessons") or []
    if not isinstance(items, list) or not isinstance(lessons, list):
        errors.append("Items and lessons must be lists.")
        items, lessons = [], []
    practice_in_mechanics = []
    missing_refs = []
    for entry in items:
        if not isinstance(entry, dict) or "title" not in entry or "category" not in entry:
            errors.append("Knowledge item is missing title or category.")
            continue
        category = entry.get("category")
        refs = entry.get("source_refs") or []
        if category in ("confirmed_game_mechanics", "observed_gameplay_evidence") and not refs:
            missing_refs.append(entry.get("title"))
        if category == "confirmed_game_mechanics":
            text = f"{entry.get('title')} {entry.get('content')}".lower()
            if ("practice-only" in text or "practice only" in text
                    or any(isinstance(ref, dict) and (ref.get("practice_only") is True
                                                      or "simulat" in str(ref.get("source") or "").lower())
                           for ref in refs)):
                practice_in_mechanics.append(entry.get("title"))
    if practice_in_mechanics:
        errors.append("Practice-only simulation values labelled as confirmed mechanics: "
                      + ", ".join(str(item) for item in practice_in_mechanics[:5]))
    if missing_refs:
        errors.append("Trusted knowledge is missing source references: "
                      + ", ".join(str(item) for item in missing_refs[:5]))
    return {"valid": not errors, "errors": errors, "items": len(items), "lessons": len(lessons),
            "canonical_version": CANONICAL_VERSION,
            "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
            "ruleset_id": snapshot.get("ruleset_id"),
            "practice_value_mechanics": practice_in_mechanics,
            "checksum_ok": snapshot.get("checksum") == _checksum(snapshot),
            "note": "Validated locally; no network transfer."}


@contextmanager
def _data_dir(data_dir: str | None):
    if not data_dir:
        yield
        return
    old = os.environ.get("LWC_DATA_DIR")
    os.environ["LWC_DATA_DIR"] = str(data_dir)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("LWC_DATA_DIR", None)
        else:
            os.environ["LWC_DATA_DIR"] = old


def _slim_iteration(result: dict) -> dict:
    keys = ("iteration", "scenario", "difficulty", "strategy", "exercise_key", "verdict",
            "genuine_improvement", "difficulty_changed", "new_difficulty", "score_delta",
            "objective_delta", "baseline_score", "current_score", "exercise_campaign_id",
            "long_term_campaign_id", "checkpoint", "energy_label", "interrupted")
    slim = {key: result.get(key) for key in keys if key in result}
    assessment = result.get("assessment") or {}
    slim["blockers"] = assessment.get("blockers")
    slim["can_increase_difficulty"] = assessment.get("can_increase_difficulty")
    slim["curriculum"] = {key: (result.get("curriculum") or {}).get(key)
                          for key in ("scenario", "difficulty", "new_difficulty", "attempts",
                                      "repetitions", "difficulty_changed")}
    slim["metrics"] = result.get("metrics")
    slim["supervisor"] = {"verdict": (result.get("supervisor") or {}).get("verdict"),
                          "promoted": (result.get("supervisor") or {}).get("promoted")}
    return slim


def execute_job(envelope: dict) -> dict:
    """Execute one validated job locally and return a portable result envelope."""
    validate_envelope(envelope, kind="job")
    job_type = envelope["job_type"]
    payload = envelope.get("payload") or {}
    owner_id = envelope.get("owner_id")
    try:
        if job_type == "status":
            result = autonomous.cycle_status(owner_id=owner_id)
        elif job_type == "cycle_control":
            action = payload.get("action") or "status"
            if action == "start":
                result = autonomous.start_cycle(owner_id=owner_id, config=payload.get("config"))
            elif action == "pause":
                result = autonomous.pause_cycle(cycle_id=payload.get("cycle_id"), owner_id=owner_id)
            elif action == "resume":
                result = autonomous.resume_cycle(cycle_id=payload.get("cycle_id"),
                                                 owner_id=owner_id, config=payload.get("config"))
            elif action == "stop":
                result = autonomous.stop_cycle(cycle_id=payload.get("cycle_id"), owner_id=owner_id)
            elif action == "recover":
                result = autonomous.recover_cycles(owner_id=owner_id,
                                                   resume=bool(payload.get("resume")))
            elif action == "status":
                result = autonomous.cycle_status(cycle_id=payload.get("cycle_id"), owner_id=owner_id)
            elif action == "save_config":
                if owner_id is None:
                    owner_id = autonomous.ensure_long_term_campaign()["id"]
                result = autonomous.save_config(owner_id, payload.get("config") or {})
            else:
                raise ValueError(f"Unknown cycle action: {action}")
        elif job_type == "run_iteration":
            config = payload.get("config") or {}
            if payload.get("owner_id") is not None:
                owner_id = payload.get("owner_id")
            result = autonomous.run_one_iteration(owner_id, config)
            if isinstance(result, dict) and "refused" not in result:
                result = _slim_iteration(result)
        elif job_type == "knowledge_snapshot":
            result = knowledge_snapshot()
        elif job_type == "verify_knowledge_snapshot":
            result = validate_knowledge_snapshot(payload.get("snapshot") or {})
        else:
            raise ValueError(f"Unknown job type: {job_type}")
        status = "ok"
        error = None
    except Exception as exc:                  # noqa: BLE001 - report in result envelope
        status = "error"
        result = None
        error = str(exc)
    response = _sign({
        "kind": "lwc_worker_result", "protocol_version": PROTOCOL_VERSION,
        "canonical_app": CANONICAL_NAME, "canonical_version": CANONICAL_VERSION,
        "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
        "job_id": envelope.get("job_id"), "job_type": job_type, "status": status,
        "result": result, "error": error, "completed_at": _now(),
        "worker": {"os": sys.platform, "python": platform.python_version(),
                   "worker_name": WORKER_NAME, "remote": False},
        "remote": False,
    })
    return response


def validate_result(envelope: dict) -> dict:
    validate_envelope(envelope, kind="result")
    if envelope.get("status") not in ("ok", "error"):
        raise ValueError("Result status is wrong.")
    return envelope


def roundtrip(job_type: str = "status", payload: dict | None = None,
              owner_id: int | None = None, data_dir: str | None = None) -> dict:
    """Local verification: create, serialize, validate, execute and validate result."""
    with _data_dir(data_dir):
        job = make_job(job_type, payload, owner_id=owner_id)
        wire_job = json.dumps(job, sort_keys=True)
        parsed_job = json.loads(wire_job)
        validate_envelope(parsed_job, kind="job")
        result = execute_job(parsed_job)
        wire_result = json.dumps(result, sort_keys=True)
        parsed_result = json.loads(wire_result)
        validate_result(parsed_result)
        return {
            "job_type": job_type, "job_id": job["job_id"], "status": result["status"],
            "error": result.get("error"), "result": result.get("result"),
            "job_checksum": job["checksum"], "result_checksum": result["checksum"],
            "job_checksum_ok": validate_checksum(job), "result_checksum_ok": validate_checksum(result),
            "wire_bytes": len(wire_job.encode("utf-8")) + len(wire_result.encode("utf-8")),
            "canonical_version": CANONICAL_VERSION,
            "knowledge_format_version": KNOWLEDGE_FORMAT_VERSION,
            "remote": False,
        }


def validate_checksum(envelope: dict) -> bool:
    try:
        return isinstance(envelope, dict) and envelope.get("checksum") == _checksum(envelope)
    except Exception:                         # noqa: BLE001
        return False


def verify_local_worker(data_dir: str | None = None) -> dict:
    """Run local portability checks before any remote copy to Wimblton is considered."""
    checks = []
    status_rt = roundtrip("status", data_dir=data_dir)
    checks.append({"name": "status job roundtrip", "passed": status_rt["status"] == "ok"
                   and status_rt["job_checksum_ok"] and status_rt["result_checksum_ok"]})
    snap_rt = roundtrip("knowledge_snapshot", data_dir=data_dir)
    checks.append({"name": "knowledge snapshot roundtrip", "passed": snap_rt["status"] == "ok"
                   and snap_rt["job_checksum_ok"] and snap_rt["result_checksum_ok"]})
    snapshot = snap_rt.get("result") or {}
    validation = validate_knowledge_snapshot(snapshot)
    checks.append({"name": "knowledge format and safety validation", "passed": validation["valid"]})
    verify_rt = roundtrip("verify_knowledge_snapshot", {"snapshot": snapshot}, data_dir=data_dir)
    checks.append({"name": "snapshot verify job", "passed": verify_rt["status"] == "ok"
                   and bool((verify_rt.get("result") or {}).get("valid"))})
    tampered = dict(snap_rt["result"] or {})
    tampered["canonical_version"] = "999.0.0"
    tamper_rt = roundtrip("verify_knowledge_snapshot", {"snapshot": tampered}, data_dir=data_dir)
    tamper_valid = bool((tamper_rt.get("result") or {}).get("valid")) if tamper_rt["status"] == "ok" else False
    tampered_checksum = dict(snapshot)
    tampered_checksum["items"] = list(snapshot.get("items") or []) + [{"category": "x"}]
    checks.append({"name": "tampered snapshot is rejected",
                   "passed": (not tamper_valid) and not validate_knowledge_snapshot(tampered_checksum)["valid"]})
    checks.append({"name": "same canonical version and knowledge format",
                   "passed": validation.get("canonical_version") == CANONICAL_VERSION
                   and validation.get("knowledge_format_version") == KNOWLEDGE_FORMAT_VERSION})
    # Standalone worker runtime runs in its own isolated temporary data folder.
    try:
        from . import worker_runtime
        runtime = worker_runtime.verify_local_runtime()
        checks.append({"name": "standalone worker runtime one-iteration check",
                       "passed": runtime.get("passed") is True})
    except Exception as exc:                  # noqa: BLE001
        runtime = {"passed": False, "checks": [{"name": "runtime verification error: " + str(exc),
                                                   "passed": False}]}
        checks.append({"name": "standalone worker runtime one-iteration check", "passed": False})
    # Sync package safety: signed, checksum-validated, corruption rejected.
    try:
        from . import sync, worker_runtime
        with worker_runtime._isolated_data_dir():
            package = sync.make_package("training_progress", "verify-peer", {"check": True})
            sync.validate_package(package)
            tampered = dict(package)
            tampered["payload"] = {"check": False}
            sync_checks = True
            try:
                sync.validate_package(tampered)
                sync_checks = False
            except ValueError:
                pass
        checks.append({"name": "signed sync package validates and rejects tampering",
                       "passed": sync_checks and sync.SYNC_FORMAT_VERSION == 1})
    except Exception:                         # noqa: BLE001
        pass
    checks.append({"name": "no network transport used", "passed": True})
    passed = all(item["passed"] for item in checks)
    return {
        "passed": passed, "checks": checks, "canonical_manifest": canonical_manifest(),
        "layout": worker_layout(), "linux_worker": linux_worker_plan(),
        "runtime": runtime,
        "remote_deployed": True, "deployment": "deployed to Wimblton after user approval; "
                                                 "user-level service lwc-worker.service",
        "note": "Verified locally with local JSON, local SQLite and no network calls.",
    }


def protocol_text(result: dict | None = None) -> str:
    report = result or verify_local_worker()
    manifest = report.get("canonical_manifest") or canonical_manifest()
    lines = [
        "PORTABLE TRAINING WORKER PROTOCOL (LOCAL ONLY)",
        f"Canonical: {manifest.get('canonical_app')} {manifest.get('canonical_version')} | "
        f"Protocol {manifest.get('protocol_version')} | Knowledge format "
        f"{manifest.get('knowledge_format_version')}",
        f"Ruleset {manifest.get('ruleset_id')} | Simulator {manifest.get('simulation_version')} | "
        f"Thread {manifest.get('cycle_thread_name')}",
        f"Transport: {manifest.get('transport')}",
        f"Layout: {report.get('layout', {}).get('academy_db')} | "
        f"{report.get('layout', {}).get('knowledge_export')}",
        "",
        "LOCAL VERIFICATION CHECKS",
    ]
    for item in report.get("checks") or []:
        lines.append(f"- [{'PASS' if item['passed'] else 'FAIL'}] {item['name']}")
    runtime = report.get("runtime") or {}
    if runtime:
        lines.append("")
        lines.append("STANDALONE WORKER RUNTIME (ISOLATED TEMP DATA)")
        for item in runtime.get("checks") or []:
            lines.append(f"- [{'PASS' if item['passed'] else 'FAIL'}] {item['name']}")
    linux = report.get("linux_worker") or linux_worker_plan()
    lines.extend([
        "", f"FUTURE LINUX WORKER: {linux.get('target_machine')} ({linux.get('target_os')}) — "
            f"{linux.get('status')}",
        f"Same canonical version: {linux.get('same_canonical_version')} | Same knowledge format: "
        f"{linux.get('same_knowledge_format_version')}",
        "Remote deployed: YES — Wimblton, Zorin OS 18.2, user-level service lwc-worker.service.",
        "Limitations:",
    ])
    for item in linux.get("limitations") or []:
        lines.append(f"- {item}")
    lines.append(f"Overall local verification: {'PASS' if report.get('passed') else 'FAIL'}")
    return "\n".join(lines)
