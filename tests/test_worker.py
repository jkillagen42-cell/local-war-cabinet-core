"""Checks for the portable offline Linux/Windows Training Worker.

Covers resource monitoring, Linux idle detection helpers, standalone worker
runtime and authorization, lock/duplicate prevention, pause/resume/stop,
recovery, controlled signed synchronization with conflicts and rollback,
retention/archival, worker CLI, Training Worker management UI and local
deployment package verification. All data uses temporary folders. No network
service, cloud API or game input is used.
"""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("LWC_DATA_DIR", tempfile.mkdtemp(prefix="lwc_worker_import_"))

from PIL import Image  # noqa: E402

from lwc import (academy_sim, autonomous, db, evidence_library, learning, maintenance,  # noqa: E402
                 paths, reliability, remote_worker, resource_monitor, supervisor, sync,
                 training, worker_cli, worker_protocol, worker_runtime)

CHECKS = {"passed": 0, "failed": 0, "messages": []}
FAST = {"train_only_when_idle": False, "iteration_sleep_s": 0.0, "base_delay_s": 0.0,
        "max_cpu_percent": 95.0, "max_ram_mb": 2048.0, "checkpoint_every": 1}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_data(prefix: str = "lwc_worker_") -> Path:
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    return folder


def fast(**updates) -> dict:
    cfg = dict(FAST)
    cfg.update(updates)
    return cfg


def wait_until(predicate, timeout: float = 20.0, step: float = 0.04) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def make_png(folder: Path, name: str, color=(30, 100, 170)) -> Path:
    path = folder / name
    image = Image.new("RGB", (70, 40), color)
    pixels = image.load()
    for x in range(70):
        for y in range(40):
            if (x + y) % 5 == 0:
                pixels[x, y] = (220, 180, 60)
    image.save(path)
    return path


def close_worker():
    try:
        worker_runtime.stop_worker(timeout=3.0)
    except Exception:                         # noqa: BLE001
        pass
    worker_runtime._release_lock()


# -------------------------------------------------------- 1. resource monitor
def test_resource_monitoring_and_linux_idle_helpers():
    snapshot = resource_monitor.resource_snapshot()
    check("CPU and RAM monitoring return measured values",
          snapshot["cpu_seconds"] is not None and snapshot["cpu_seconds"] >= 0
          and snapshot["ram_mb"] is not None and snapshot["ram_mb"] > 0,
          str(snapshot.get("warnings")))
    check("resource snapshot is CPU-first and loads no GPU model",
          snapshot["cpu_first"] is True and snapshot["gpu_models_loaded"] is False
          and snapshot["gpu"]["models_loaded"] is False
          and snapshot["read_only"] is True and snapshot["network_used"] is False)
    check("GPU availability detection is optional and explicit",
          isinstance(snapshot["gpu"].get("available"), bool)
          and "models_loaded" in snapshot["gpu"]
          and "CPU" in snapshot["gpu"].get("note", ""))
    check("process priority can be read",
          "priority" in snapshot["priority"]
          and snapshot["priority"].get("source") is not None)
    before_priority = resource_monitor.process_priority()
    changed = resource_monitor.set_low_priority(5)
    check("process priority request reports before and after state",
          "changed" in changed and "before" in changed and "after" in changed)
    del before_priority
    health = resource_monitor.health_check({"max_ram_mb": 0.001, "train_only_when_idle": False})
    check("health check flags RAM above the configured limit",
          health["status"] == "degraded" and any("RAM" in item for item in health["issues"]))
    healthy = resource_monitor.health_check({"max_ram_mb": 100000,
                                             "train_only_when_idle": False})
    check("health check reports healthy below limits",
          healthy["healthy"] is True or not healthy["issues"],
          str(healthy.get("issues")))
    # Linux idle helper: no display is reported explicitly.
    original_platform = sys.platform
    original_env = {key: os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY")}
    original_which = resource_monitor.shutil.which
    original_run = resource_monitor.subprocess.run
    try:
        sys.platform = "linux"
        os.environ.pop("DISPLAY", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        value, source = resource_monitor.linux_idle_seconds()
        check("Linux idle helper explains a missing desktop session",
              value is None and "display" in source.lower(), source)

        class Result:
            returncode = 0
            stdout = "7500\n"
            stderr = ""

        resource_monitor.shutil.which = lambda name: "/usr/bin/xprintidle" if name == "xprintidle" else None
        resource_monitor.subprocess.run = lambda *args, **kwargs: Result()
        os.environ["DISPLAY"] = ":0"
        value, source = resource_monitor.linux_idle_seconds()
        check("Linux idle helper reads xprintidle milliseconds",
              abs(value - 7.5) < 0.001 and source == "xprintidle", f"{value} {source}")
        resource_monitor.shutil.which = lambda name: None
        value, source = resource_monitor.linux_idle_seconds()
        check("Linux idle helper reports no source without idle tools",
              value is None and "no linux idle source" in source.lower(), source)
        # D-Bus fallback parsing.
        resource_monitor.shutil.which = lambda name: "/usr/bin/gdbus" if name == "gdbus" else None

        class DbusResult:
            returncode = 0
            stdout = "(uint64 42000,)\n"
            stderr = ""

        resource_monitor.subprocess.run = lambda *args, **kwargs: DbusResult()
        value, source = resource_monitor.linux_idle_seconds()
        check("Linux idle helper parses GNOME/Mutter D-Bus idle time",
              abs(value - 42.0) < 0.001 and source == "gnome-mutter-idle-monitor", f"{value} {source}")
    finally:
        sys.platform = original_platform
        resource_monitor.shutil.which = original_which
        resource_monitor.subprocess.run = original_run
        for key, value in original_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    check("system CPU helper reports source and optional load average",
          "percent" in resource_monitor.system_cpu_percent()
          and "source" in resource_monitor.system_cpu_percent())
    check("Linux procfs statm fields are handled in reliability",
          "procfs" in (Path(ROOT / "lwc" / "reliability.py").read_text(encoding="utf-8")))


# ------------------------------------------------------- 2. worker runtime
def test_worker_runtime_controls_and_recovery():
    fresh_data("lwc_worker_runtime_")
    status = worker_runtime.worker_status()
    check("worker starts unauthorized and asks for explicit authorization",
          status["authorized"] is False
          and status["availability"] == "authorization_required")
    refused = worker_runtime.start_worker(fast(max_iterations_per_run=1))
    check("worker refuses to start without explicit authorization",
          refused.get("started") is False and "not authorized" in refused.get("reason", "").lower())
    auth = worker_runtime.authorize_worker("test-worker-token-123")
    check("explicit authorization succeeds and stores only a token hash",
          auth["authorized"] is True and worker_runtime.is_worker_authorized()
          and worker_runtime.verify_worker_token("test-worker-token-123")
          and not worker_runtime.verify_worker_token("wrong-token"))
    with training.academy_conn() as conn:
        saved = conn.execute("SELECT value FROM worker_meta WHERE key = 'authorization'").fetchone()["value"]
    check("authorization token is not stored in plain text",
          "test-worker-token-123" not in saved and "token_hash" in saved)
    started = worker_runtime.start_worker(fast(max_iterations_per_run=1), max_iterations=1)
    check("authorized standalone worker starts with one named daemon thread",
          started.get("started") is True
          and started.get("thread_name") == worker_runtime.WORKER_THREAD_NAME
          and worker_runtime.lock_path().exists())
    duplicate = worker_runtime.start_worker(fast(max_iterations_per_run=1))
    check("duplicate worker start is refused while the lock is live",
          duplicate.get("started") is False and "duplicate" in duplicate.get("reason", "").lower(),
          str(duplicate))
    check("heartbeat file is written while the worker runs",
          wait_until(lambda: worker_runtime.heartbeat_path().exists(), 3.0)
          and worker_runtime.heartbeat_age_s() is not None)
    finished = wait_until(lambda: not worker_runtime._thread_alive(), 45.0)
    cycle = autonomous.latest_cycle()
    check("worker completes a persistent cycle and saves a checkpoint",
          finished and cycle and int(cycle["iterations"]) >= 1
          and int(cycle["checkpoints"]) >= 1, str(cycle))
    check("worker releases its lock and leaves no duplicate threads",
          not worker_runtime.lock_path().exists()
          and not any(t.name == worker_runtime.WORKER_THREAD_NAME and t.is_alive()
                      for t in threading.enumerate())
          and not any(t.name == autonomous.CYCLE_THREAD_NAME and t.is_alive()
                      for t in threading.enumerate()))
    status = worker_runtime.worker_status()
    check("worker status reports availability, exercises, resources, findings and sync",
          status["authorized"] is True and status["running"] is False
          and status["availability"] == "available_authorized"
          and status["current_exercise"] is not None
          and status["resources"]["ram_mb"] > 0
          and "health" in status and "sync" in status
          and "validated_lessons_awaiting_import" in status
          and status["network_service_exposed"] is False)
    text = worker_runtime.worker_text(status)
    check("worker report contains all management fields",
          "Availability:" in text and "Training cycle:" in text
          and "Current/last exercise:" in text and "RESOURCE CONSUMPTION" in text
          and "VALIDATED LESSONS AWAITING IMPORT" in text
          and "SUPERVISOR FINDINGS" in text and "RECOVERY AND ERRORS" in text)
    # Persistent pause/resume/stop.
    started2 = worker_runtime.start_worker(
        fast(max_iterations_per_run=0, iteration_sleep_s=0.35))
    check("persistent worker starts again after clean finish",
          started2.get("started") is True, str(started2))
    check("first persistent iteration completes", wait_until(
        lambda: (autonomous.latest_cycle() or {}).get("iterations", 0) >= 2, 20.0))
    paused = worker_runtime.pause_worker()
    at_pause = int(autonomous.latest_cycle()["iterations"])
    time.sleep(0.55)
    after_pause = autonomous.latest_cycle()
    check("pause keeps the worker alive and stops new iterations",
          paused.get("paused") is True and after_pause["status"] == "paused"
          and int(after_pause["iterations"]) == at_pause
          and worker_runtime._thread_alive())
    resumed = worker_runtime.resume_worker()
    check("resume continues the same worker", resumed.get("resumed") is True
          and wait_until(lambda: autonomous.latest_cycle()["status"] == "running", 4.0))
    stopped = worker_runtime.stop_worker(timeout=4.0)
    check("stop shuts the worker cleanly and clears the active flag",
          stopped.get("stopped") is True and not worker_runtime.lock_path().exists()
          and not worker_runtime._thread_alive()
          and training.get_setting("worker_runtime_active", False) is False
          and not any(t.name == worker_runtime.WORKER_THREAD_NAME and t.is_alive()
                      for t in threading.enumerate()))
    # Recovery: abandoned cycle plus stale lock from a dead process.
    with training.academy_conn() as conn:
        conn.execute("UPDATE learning_cycle SET status = 'running' WHERE id = ?",
                     (autonomous.latest_cycle()["id"],))
    worker_runtime.lock_path().write_text(json.dumps(
        {"pid": 999999, "host": "dead-host", "heartbeat_at": "2000-01-01T00:00:00+00:00"}),
        encoding="utf-8")
    recovered = worker_runtime.recover_worker(resume=False)
    check("recovery marks abandoned cycles interrupted and removes stale locks",
          recovered["recovered"] == 1 and recovered["stale_lock_removed"] is True
          and not worker_runtime.lock_path().exists()
          and autonomous.latest_cycle()["status"] == "interrupted")
    resumed_after = worker_runtime.recover_worker(
        resume=True, config=fast(max_iterations_per_run=int(
            autonomous.latest_cycle()["iterations"]) + 1))
    check("recovery with resume restarts from saved state", resumed_after.get("resumed") is True,
          str(resumed_after)[:400])
    check("resumed worker completes one more iteration",
          wait_until(lambda: not worker_runtime._thread_alive()
                     and not any(t.name in (autonomous.CYCLE_THREAD_NAME,
                                            worker_runtime.WORKER_THREAD_NAME)
                                 and t.is_alive() for t in threading.enumerate()), 45.0)
          and autonomous.latest_cycle()["status"] == "completed")
    check("no hidden worker remains after recovery",
          training.active_worker_count() == 0
          and not any(t.name in (autonomous.CYCLE_THREAD_NAME, worker_runtime.WORKER_THREAD_NAME)
                      and t.is_alive() for t in threading.enumerate()))
    # Worker CLI smoke.
    cli_dir = Path(tempfile.mkdtemp(prefix="lwc_worker_cli_"))
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = worker_cli.main(["--data-dir", str(cli_dir), "authorize", "--token",
                                "cli-token-12345", "--json"])
    buffer2 = io.StringIO()
    with redirect_stdout(buffer2):
        code2 = worker_cli.main(["--data-dir", str(cli_dir), "status", "--json"])
    status_data = json.loads(buffer2.getvalue())
    check("worker CLI authorizes and reports JSON status",
          code == 0 and code2 == 0 and status_data["authorized"] is True
          and status_data["availability"] == "available_authorized")
    shutil.rmtree(cli_dir, ignore_errors=True)


# --------------------------------------------------------------- 3. sync
def _create_trusted_lesson(title: str, content: str, confidence: float = 0.9,
                           evidence: int = 5) -> dict:
    proposal = learning.propose_knowledge(
        "validated_strategic_lessons", title, content, evidence_count=evidence,
        confidence=confidence, source_refs=[{"decision_id": 1, "training_campaign_id": 1},
                                            {"decision_id": 2, "training_campaign_id": 1},
                                            {"decision_id": 3, "training_campaign_id": 1}])
    return learning.promote_knowledge(proposal["id"], supervisor_approved=True,
                                      note="Test supervisor-approved lesson")["item"]


def test_controlled_sync_packages_conflicts_and_rollback():
    base = Path(tempfile.mkdtemp(prefix="lwc_worker_sync_"))
    exchange = base / "exchange"
    exchange.mkdir()
    dir_a = base / "advisor"
    dir_b = base / "worker"
    dir_c = base / "unknown"
    code = "LOCAL-PAIR-CODE-123"
    old_data = os.environ.get("LWC_DATA_DIR")
    old_evidence = os.environ.get("LWC_EVIDENCE_DIR")
    try:
        os.environ["LWC_DATA_DIR"] = str(dir_a)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_a / "live_evidence")
        sync.configure_identity("windows-advisor", "campaign_advisor", code)
        sync.authorize_peer("linux-wimblton", "training_worker", code)
        check("explicit sync peer authorization works and hides the secret",
              sync.list_peers()[0]["authorized"] is True
              and "secret" not in sync.list_peers()[0])
        lesson = _create_trusted_lesson(
            "Sync lesson", "In long-term practice, validate supply before attacking.")
        learning.propose_knowledge("experimental_strategies", "Practice only note",
                                   "Not trusted; kept separate.")
        # Supervisor finding, training progress and evidence on the advisor side.
        with training.academy_conn() as conn:
            conn.execute(
                "INSERT INTO supervisor_finding (campaign_id, run_id, kind, severity, title, "
                "detail, evidence_json, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (1, 1, "repeated_mistakes", "High", "Supply blocked attack",
                 "Attack failed twice without supply.", "[]", "open", "2026-12-17T00:00:00+00:00"))
        autonomous.ensure_long_term_campaign()
        shots = base / "shots"
        shots.mkdir()
        good = evidence_library.collect(
            1, make_png(shots, "army.png"), screen="army_info", label="Verified army panel",
            session="sync-test", provenance={"reader_confidence": 0.92, "frame": 1})
        low = evidence_library.collect(
            1, make_png(shots, "army_low.png", (180, 70, 50)), screen="army_info",
            label="Uncertain army panel", session="sync-test",
            provenance={"reader_confidence": 0.3, "unverified_ocr": True, "frame": 2})
        check("test evidence created for sync", good.get("saved") and low.get("saved"))
        exported = sync.export_all("linux-wimblton", exchange,
                                   evidence_ids=[good["id"], low["id"]])
        check("export writes all six signed package types", exported["exported"] == 6,
              str(exported))
        package_files = sorted(exchange.glob("*.json"))
        check("exchange folder contains only JSON packages, no SQLite database",
              len(package_files) == 6
              and not any(path.suffix in (".db", ".sqlite", ".sqlite3")
                          for path in exchange.iterdir())
              and all(json.loads(path.read_text(encoding="utf-8"))["checksum"]
                      for path in package_files))
        lesson_package = next(json.loads(p.read_text(encoding="utf-8")) for p in package_files
                              if json.loads(p.read_text(encoding="utf-8"))["package_type"]
                              == "validated_lessons")
        check("validated lesson export contains only trusted lessons with source refs",
              lesson_package["payload"]["count"] == 1
              and lesson_package["payload"]["items"][0]["title"] == "Sync lesson"
              and lesson_package["payload"]["items"][0]["source_refs"]
              and all(item["category"] == "validated_strategic_lessons"
                      for item in lesson_package["payload"]["items"]))
        evidence_package = next(json.loads(p.read_text(encoding="utf-8")) for p in package_files
                                if json.loads(p.read_text(encoding="utf-8"))["package_type"]
                                == "gameplay_evidence")
        trust_flags = {item["remote_id"]: item["trusted_as_fact"]
                       for item in evidence_package["payload"]["items"]}
        check("evidence export keeps verified and unverified OCR labels separate",
              trust_flags.get(good["id"]) is True and trust_flags.get(low["id"]) is False)
        # A third machine attempts an unauthorized package to the worker.
        os.environ["LWC_DATA_DIR"] = str(dir_c)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_c / "live_evidence")
        sync.configure_identity("unknown-machine", "training_worker", "OTHER-PAIR-CODE")
        sync.authorize_peer("linux-wimblton", "training_worker", "OTHER-PAIR-CODE")
        sync.export_package("training_progress", "linux-wimblton", exchange)
        os.environ["LWC_DATA_DIR"] = str(dir_b)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_b / "live_evidence")
        sync.configure_identity("linux-wimblton", "training_worker", code)
        sync.authorize_peer("windows-advisor", "campaign_advisor", code)
        pending = sync.pending_imports(exchange)
        check("pending import view shows valid packages and awaiting lessons",
              pending["valid_packages"] == 6 and pending["invalid_packages"] == 1
              and pending["awaiting_lesson_count"] == 1
              and pending["awaiting_lessons"][0]["title"] == "Sync lesson",
              str(pending)[:400])
        imported = sync.import_packages(exchange)
        check("worker imports six valid packages and rejects unauthorized sender",
              imported["imported"] == 6 and imported["unauthorized"] == 1
              and imported["rejected"] == 0, str(imported)[:600])
        trusted = learning.trusted_knowledge()
        check("imported validated lesson enters trusted knowledge with source and sync refs",
              len(trusted) == 1 and trusted[0]["title"] == "Sync lesson"
              and trusted[0]["status"] == "promoted" and trusted[0]["active"] is True
              and any("authorized_sender" in ref for ref in trusted[0]["source_refs"])
              and learning.advisor_context_text().find("Sync lesson") >= 0)
        check("untrusted experimental knowledge was not synchronized",
              not any(item["title"] == "Practice only note" for item in learning.knowledge_items()))
        status = sync.sync_status(exchange)
        check("sync status shows peers, last sync, findings and awaiting lessons",
              status["authorized_peers"] == 1 and status["last_sync_at"] is not None
              and len(status["supervisor_findings"]) == 1
              and status["supervisor_findings"][0]["title"] == "Supply blocked attack"
              and status["awaiting_lesson_count"] == 0)
        check("ruleset update is stored as metadata only",
              status["ruleset_updates"] and status["ruleset_updates"][0]["status"]
              == "accepted_metadata_only")
        check("training progress snapshot is stored",
              status["latest_training_progress"] is not None
              and "curriculum" in status["latest_training_progress"])
        check("selected evidence is imported with OCR trust labels preserved",
              status["evidence_imported"] == 2)
        imported_evidence = [evidence_library.evidence_trust(item)
                             for item in evidence_library.search(limit=10)]
        check("unverified OCR stays unverified after transfer",
              any(item["status"] == "unverified_ocr" and not item["trusted_as_fact"]
                  for item in imported_evidence))
        # Duplicate package import.
        processed = sorted((exchange / "processed").glob("*.json"))
        duplicate_copy = exchange / "duplicate-copy.json"
        duplicate_copy.write_text(processed[0].read_text(encoding="utf-8"), encoding="utf-8")
        duplicate = sync.import_packages(exchange)
        check("duplicate package id is rejected idempotently",
              duplicate["duplicates"] == 1 and duplicate["imported"] == 0)
        # Corrupted JSON and tampered checksum are quarantined.
        (exchange / "broken.json").write_text("{not json", encoding="utf-8")
        tampered = json.loads(processed[1].read_text(encoding="utf-8"))
        tampered["payload"] = {"tampered": True}
        (exchange / "tampered.json").write_text(json.dumps(tampered), encoding="utf-8")
        bad = sync.import_packages(exchange)
        check("corrupted and tampered packages are quarantined without import",
              bad["quarantined"] == 2 and bad["imported"] == 0, str(bad)[:400])
        # Version mismatch package is rejected.
        mismatch = json.loads(processed[2].read_text(encoding="utf-8"))
        mismatch["package_id"] = "version-mismatch-test"
        mismatch["sequence"] = 900
        mismatch["canonical_version"] = "9.9.9"
        (exchange / "mismatch.json").write_text(json.dumps(mismatch), encoding="utf-8")
        ver = sync.import_packages(exchange)
        check("canonical version mismatch is quarantined",
              ver["quarantined"] == 1 and ver["imported"] == 0)
        # Interrupted transfer .part file is ignored.
        (exchange / "sync-interrupted.json.part").write_text("partial", encoding="utf-8")
        part = sync.import_packages(exchange)
        check("interrupted .part transfer is ignored", part["scanned"] == 0)
        # Ruleset mismatch package is rejected for knowledge.
        os.environ["LWC_DATA_DIR"] = str(dir_a)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_a / "live_evidence")
        identity_a = sync.local_identity()
        with training.academy_conn() as conn:
            seq = int(sync._get_setting(conn, "export_sequence", 0) or 0) + 1
            sync._set_setting(conn, "export_sequence", seq)
        body = {
            "kind": sync.PACKAGE_KIND, "format_version": sync.SYNC_FORMAT_VERSION,
            "canonical_app": sync.CANONICAL_NAME, "canonical_version": sync.CANONICAL_VERSION,
            "knowledge_format_version": sync.KNOWLEDGE_FORMAT_VERSION,
            "protocol_version": worker_protocol.PROTOCOL_VERSION,
            "ruleset_id": academy_sim.RULESET_ID, "ruleset_fingerprint": "wrong-fingerprint",
            "package_id": "ruleset-mismatch-test", "sequence": seq,
            "sender": "windows-advisor", "sender_role": "campaign_advisor",
            "recipient": "linux-wimblton", "package_type": "validated_lessons",
            "created_at": sync._now(),
            "payload": {"items": [{"title": "Should not import", "content": "x",
                                   "category": "validated_strategic_lessons",
                                   "status": "promoted", "active": True,
                                   "confidence": 0.9, "evidence_count": 5,
                                   "source_refs": [{"decision_id": 1}], "version": 2}]},
        }
        body["payload_hash"] = sync._sha256(sync._canonical(body["payload"]))
        mismatched = sync._sign_body(body, identity_a["secret"])
        (exchange / "ruleset-mismatch.json").write_text(json.dumps(mismatched), encoding="utf-8")
        os.environ["LWC_DATA_DIR"] = str(dir_b)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_b / "live_evidence")
        ruleset_bad = sync.import_packages(exchange)
        check("ruleset fingerprint mismatch rejects incoming knowledge",
              ruleset_bad["rejected"] == 1 and ruleset_bad["imported"] == 0
              and not any(item["title"] == "Should not import"
                          for item in learning.knowledge_items()),
              str(ruleset_bad)[:600])
        # Stale sequence package.
        os.environ["LWC_DATA_DIR"] = str(dir_a)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_a / "live_evidence")
        stale = sync.make_package("training_progress", "linux-wimblton", {"stale": True})
        with training.academy_conn() as conn:
            stale["package_id"] = "stale-sequence-test"
            stale["sequence"] = 1
            stale.pop("checksum", None)
            stale.pop("signature", None)
            stale = sync._sign_body(stale, identity_a["secret"])
        (exchange / "stale.json").write_text(json.dumps(stale), encoding="utf-8")
        os.environ["LWC_DATA_DIR"] = str(dir_b)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_b / "live_evidence")
        stale_result = sync.import_packages(exchange)
        check("stale package sequence is skipped",
              stale_result["stale"] == 1 and stale_result["imported"] == 0)
        # Update an existing synchronized lesson and test update + rollback.
        os.environ["LWC_DATA_DIR"] = str(dir_a)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_a / "live_evidence")
        with training.academy_conn() as conn:
            conn.execute("UPDATE knowledge_item SET content = ?, version = version + 1, "
                         "updated_at = ? WHERE id = ?",
                         ("Updated validated guidance: keep a reserve before attacking.",
                          sync._now(), lesson["id"]))
        export2 = sync.export_package("validated_lessons", "linux-wimblton", exchange)
        os.environ["LWC_DATA_DIR"] = str(dir_b)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_b / "live_evidence")
        update_import = sync.import_packages(exchange)
        updated_item = learning.trusted_knowledge()[0]
        check("newer lesson version updates trusted knowledge with revision history",
              update_import["imported"] == 1
              and "Updated validated guidance" in updated_item["content"]
              and any(rev["action"] == "sync_update"
                      for rev in learning.knowledge_revisions(updated_item["id"])),
              str(update_import)[:500])
        rolled = sync.rollback_package(export2["package_id"])
        restored = learning.knowledge_item(updated_item["id"])
        check("package rollback restores the previous trusted lesson from before-image",
              rolled["rolled_back"] is True and rolled["count"] >= 1
              and restored["content"] == "In long-term practice, validate supply before attacking."
              and any(rev["action"] == "sync_rollback"
                      for rev in learning.knowledge_revisions(restored["id"])),
              str(rolled))
        # Remote rollback revision propagates and can be rolled back.
        os.environ["LWC_DATA_DIR"] = str(dir_a)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_a / "live_evidence")
        learning.rollback_knowledge(lesson["id"], note="Test remote rollback")
        export_rev = sync.export_package("knowledge_revisions", "linux-wimblton", exchange)
        os.environ["LWC_DATA_DIR"] = str(dir_b)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_b / "live_evidence")
        rev_import = sync.import_packages(exchange)
        remote_rolled = learning.knowledge_item(updated_item["id"])
        check("remote rollback revision removes the lesson from trusted knowledge",
              rev_import["imported"] == 1 and remote_rolled["status"] == "rolled_back"
              and remote_rolled["active"] is False
              and learning.trusted_knowledge() == [], str(rev_import)[:500])
        rev_rollback = sync.rollback_package(export_rev["package_id"])
        restored_again = learning.knowledge_item(updated_item["id"])
        check("rollback of a remote rollback restores the trusted lesson",
              rev_rollback["rolled_back"] is True and restored_again["status"] == "promoted"
              and restored_again["active"] is True)
        # Local rollback is never overwritten by a stale remote package.
        learning.rollback_knowledge(updated_item["id"], note="Local safety rollback")
        os.environ["LWC_DATA_DIR"] = str(dir_a)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_a / "live_evidence")
        with training.academy_conn() as conn:
            conn.execute("UPDATE knowledge_item SET status = 'promoted', active = 1, "
                         "version = version + 1, updated_at = ? WHERE id = ?",
                         (sync._now(), lesson["id"]))
        sync.export_package("validated_lessons", "linux-wimblton", exchange)
        os.environ["LWC_DATA_DIR"] = str(dir_b)
        os.environ["LWC_EVIDENCE_DIR"] = str(dir_b / "live_evidence")
        kept = sync.import_packages(exchange)
        still_rolled = learning.knowledge_item(updated_item["id"])
        conflicts = sync.list_conflicts()
        check("local rollback is preserved and logged as a conflict",
              kept["imported"] == 1 and still_rolled["status"] == "rolled_back"
              and still_rolled["active"] is False
              and any(item["status"] == "open" for item in conflicts)
              and any("rollback" in item["reason"] for item in conflicts),
              str(kept)[:500])
        resolved = sync.resolve_conflict(conflicts[0]["id"], resolution="keep_local")
        check("conflict resolution defaults to keeping local safe knowledge",
              resolved["resolved"] is True and resolved["resolution"] == "keep_local"
              and learning.knowledge_item(updated_item["id"])["status"] == "rolled_back")
        check("sync report mentions local exchange folder and no network service",
              "LOCAL EXCHANGE FOLDER" in sync.sync_text(exchange)
              and "No service" in sync.sync_text(exchange))
        text = (ROOT / "lwc" / "sync.py").read_text(encoding="utf-8")
        check("sync module contains no network client or server imports",
              not any(token in text for token in (
                  "import socket", "import requests", "import urllib", "http.client",
                  "websocket", "import paramiko", "import ftplib")))
    finally:
        if old_data is None:
            os.environ.pop("LWC_DATA_DIR", None)
        else:
            os.environ["LWC_DATA_DIR"] = old_data
        if old_evidence is None:
            os.environ.pop("LWC_EVIDENCE_DIR", None)
        else:
            os.environ["LWC_EVIDENCE_DIR"] = old_evidence
        shutil.rmtree(base, ignore_errors=True)


# ---------------------------------------------------------- 4. retention
def test_retention_and_archival_controls():
    folder = fresh_data("lwc_worker_retention_")
    campaign = autonomous.ensure_long_term_campaign()
    owner = campaign["id"]
    for index in range(12):
        autonomous.run_one_iteration(owner, fast(
            max_iterations_per_run=0, exercise_turns=6, long_term_turns=2,
            eval_turns=6, strategy_compare_turns=4, unseen_evaluations=1))
    with training.academy_conn() as conn:
        live_before = conn.execute("SELECT COUNT(*) AS n FROM cycle_iteration").fetchone()["n"]
    check("retention test produced cycle history", live_before == 12, str(live_before))
    settings = maintenance.set_retention_settings(
        keep_cycle_iterations=5, keep_campaign_files=2, keep_archive_rows=100,
        keep_sync_packages=50)
    check("retention settings persist and clamp values",
          settings["keep_cycle_iterations"] == 5 and settings["keep_campaign_files"] == 2
          and maintenance.retention_settings()["keep_sync_packages"] == 50)
    dry = maintenance.run_retention(dry_run=True)
    with training.academy_conn() as conn:
        live_dry = conn.execute("SELECT COUNT(*) AS n FROM cycle_iteration").fetchone()["n"]
    check("retention dry run reports eligible work without deleting",
          dry["dry_run"] is True and dry["cycle_iterations"]["would_archive"] == 7
          and live_dry == 12)
    # Create extra inactive campaign databases for campaign archival.
    extra_ids = []
    for index in range(4):
        camp = training.create_training_campaign(f"Retention test {index}",
                                                 "economic_development", "easy", seed=100 + index)
        extra_ids.append(int(camp["id"]))
    result = maintenance.run_retention()
    with training.academy_conn() as conn:
        live_after = conn.execute("SELECT COUNT(*) AS n FROM cycle_iteration").fetchone()["n"]
    archive_rows = maintenance.retention_status()["archive_cycle_rows"]
    check("retention archives older cycle iterations and keeps the newest rows",
          result["cycle_iterations"]["archived"] == 7 and live_after == 5
          and archive_rows >= 7,
          f"{result['cycle_iterations']} live={live_after} archive={archive_rows}")
    archived_db = Path(result["archive_db"])
    check("archive database exists with older rows preserved",
          archived_db.is_file() and archived_db.stat().st_size > 0)
    moved = result["campaign_files"]["moved"]
    check("inactive old campaign files move to the archive folder",
          moved >= 1 and Path(result["campaign_archive_folder"]).is_dir(),
          str(result["campaign_files"]))
    moved_item = (result["campaign_files"].get("items") or [{}])[0]
    if moved_item:
        campaign_row = training.get_training_campaign(moved_item["id"])
        archived_path = Path(campaign_row["db_path"])
        state = training.load_state(moved_item["id"])
        check("archived campaign stays readable through its updated registry path",
              archived_path.is_file() and "campaigns" in archived_path.parts
              and "archive" in archived_path.parts and isinstance(state, dict))
    else:
        check("archived campaign stays readable through its updated registry path", False,
              "no campaign file moved")
    check("archive rows can be trimmed by retention limit",
          maintenance.run_retention(keep_archive_rows=3)["archive_rows_trimmed"] >= 1
          and maintenance.retention_status()["archive_cycle_rows"] == 3)
    check("retention text explains live data and archive counters",
          "TRAINING RETENTION AND ARCHIVAL" in maintenance.retention_text()
          and "No main campaign database is touched" in maintenance.retention_text())
    del owner, extra_ids, folder


# ---------------------------------------------------------- 5. management UI
def test_training_worker_ui():
    folder = fresh_data("lwc_worker_ui_")
    db.init_db()
    db.create_campaign("Main", "call_of_war", nation="Rust Belt", doctrine="Allies")
    from lwc.config import Settings
    from lwc.ui.app import CabinetApp
    app = CabinetApp(settings=Settings())
    try:
        app.update()
        tc = app.training_center
        names = [tc.tabs.tab(i, "text").strip() for i in range(tc.tabs.index("end"))]
        check("Training Academy adds the Training Worker management section last",
              names[-2:] == ["Continuous Learning", "Training Worker"], str(names))
        required = ("authorize_worker", "start_worker", "pause_worker", "resume_worker",
                    "stop_worker", "recover_worker", "import_sync_packages",
                    "export_sync_packages", "run_retention", "configure_sync_identity",
                    "authorize_sync_peer", "verify_local_worker", "refresh_remote_worker",
                    "remote_worker_action")
        check("Training Worker management controls exist",
              all(hasattr(tc, name) for name in required)
              and hasattr(tc, "worker_panel_text")
              and hasattr(tc, "worker_summary_label"))
        summary = tc.worker_summary_label.cget("text")
        check("worker summary shows availability, authorization, sync and awaiting lessons",
              "Training Worker:" in summary and "authorized=" in summary
              and "last sync=" in summary and "awaiting lessons=" in summary)
        panel = tc.worker_panel_text.get("1.0", "end")
        check("worker panel shows status, resources, findings and retention",
              "TRAINING WORKER MANAGEMENT" in panel
              and "RESOURCE CONSUMPTION" in panel
              and "SUPERVISOR FINDINGS" in panel
              and "VALIDATED LESSONS AWAITING IMPORT" in panel
              and "CONTROLLED KNOWLEDGE SYNCHRONIZATION" in panel
              and "TRAINING RETENTION AND ARCHIVAL" in panel)
        def widget_labels(widget):
            labels = []
            try:
                label = widget.cget("text")
                if label:
                    labels.append(str(label))
            except Exception:                 # noqa: BLE001
                pass
            for child in widget.winfo_children():
                labels.extend(widget_labels(child))
            return labels

        remote_labels = widget_labels(tc.tabs)
        check("Windows-side Wimblton remote controls exist",
              all(label in remote_labels for label in (
                  "Remote status", "Remote start", "Remote pause", "Remote resume",
                  "Remote stop", "Remote recover", "Sync with Wimblton now"))
              and all(hasattr(tc, name) for name in
                      ("refresh_remote_worker", "remote_worker_action")),
              str([label for label in remote_labels if "Remote" in label]))
        tc._remote_worker_cache = {"ok": True, "action": "status", "host": "Wimblton",
                                   "data": {}}
        tc._refresh_worker()
        remote_panel = tc.worker_panel_text.get("1.0", "end")
        check("worker panel shows the Windows-side remote Wimblton section",
              "WIMBLTON REMOTE TRAINING WORKER (WINDOWS-SIDE CONTROL)" in remote_panel
              and "Host: Wimblton" in remote_panel)
        tc._remote_worker_cache = None
        auth = tc.authorize_worker("ui-worker-token-123")
        check("UI authorizes the worker explicitly", auth.get("authorized") is True)
        started = tc.start_worker(fast(max_iterations_per_run=1))
        check("UI Start worker starts one standalone worker",
              started.get("started") is True
              and wait_until(lambda: worker_runtime._thread_alive(), 3.0))
        app.update()
        check("UI reflects running worker and current state",
              "Training Worker:" in tc.worker_summary_label.cget("text"))
        check("UI worker finishes its one-iteration cycle",
              wait_until(lambda: not worker_runtime._thread_alive(), 45.0))
        paused_start = tc.start_worker(fast(max_iterations_per_run=0,
                                             iteration_sleep_s=0.3))
        check("UI starts a persistent worker for pause/resume controls",
              paused_start.get("started") is True)
        wait_until(lambda: (autonomous.latest_cycle() or {}).get("iterations", 0) >= 2, 25.0)
        paused = tc.pause_worker()
        check("UI pause pauses the worker", paused.get("paused") is True)
        resumed = tc.resume_worker(fast(max_iterations_per_run=0,
                                         iteration_sleep_s=0.3))
        check("UI resume resumes the worker", resumed.get("resumed") is True)
        stopped = tc.stop_worker()
        check("UI stop stops the worker cleanly",
              stopped.get("stopped") is True and not worker_runtime.lock_path().exists()
              and training.get_setting("worker_runtime_active", False) is False)
        identity = tc.configure_sync_identity("windows-ui", "campaign_advisor",
                                              "UI-PAIR-CODE-123")
        peer = tc.authorize_sync_peer("linux-wimblton", "training_worker",
                                      "UI-PAIR-CODE-123")
        check("UI configures sync identity and authorizes a peer",
              identity.get("configured") is True and peer.get("authorized") is True)
        export = tc.export_sync_packages("linux-wimblton")
        check("UI exports signed sync packages", export.get("exported", 0) >= 1,
              str(export)[:300])
        imported = tc.import_sync_packages()
        check("UI import scan runs safely", isinstance(imported, dict)
              and "imported" in imported)
        retained = tc.run_retention()
        check("UI runs retention and archival", retained.get("existing_data_preserved") is True)
        verify = tc.verify_local_worker()
        check("UI verifies the local worker deployment",
              verify.get("passed") is True
              and verify.get("runtime", {}).get("passed") is True
              and "deployed" in verify.get("linux_worker", {}).get("status", ""))
    finally:
        app._on_close()
    check("closing the app stops worker threads and clears locks",
          wait_until(lambda: not worker_runtime._thread_alive(), 4.0)
          and not worker_runtime.lock_path().exists()
          and not any(t.name in (worker_runtime.WORKER_THREAD_NAME,
                                 autonomous.CYCLE_THREAD_NAME) and t.is_alive()
                      for t in threading.enumerate()))
    shutil.rmtree(folder, ignore_errors=True)


# ------------------------------------------- 6. deployment and evaluation features
def test_deployment_cpu_gpu_sync_and_matched_evaluation():
    folder = fresh_data("lwc_worker_deploy_")
    old_gpu = os.environ.get("LWC_DISABLE_GPU")
    os.environ["LWC_DISABLE_GPU"] = "1"
    try:
        gpu = resource_monitor.gpu_availability()
        check("LWC_DISABLE_GPU keeps GPU inference disabled and loads no model",
              gpu.get("available") is False and gpu.get("models_loaded") is False
              and gpu.get("gpu_inference") == "disabled", str(gpu))
    finally:
        if old_gpu is None:
            os.environ.pop("LWC_DISABLE_GPU", None)
        else:
            os.environ["LWC_DISABLE_GPU"] = old_gpu
    total = autonomous.normalize_config({"max_cpu_percent": 25, "cpu_limit_basis": "invalid"})
    single = autonomous.normalize_config({"max_cpu_percent": 25, "cpu_limit_basis": "single_core"})
    check("CPU limit defaults to total system capacity and accepts single-core basis",
          total["cpu_limit_basis"] == "total_system" and single["cpu_limit_basis"] == "single_core")
    check("cycle metrics include CPU percent of total system capacity",
          "avg_cpu_percent_of_total" in autonomous.cycle_metrics())

    training.init_academy()
    code = "DEPLOY-PAIR-CODE-123"
    sync.configure_identity("windows-deploy", "campaign_advisor", code)
    sync.authorize_peer("linux-deploy", "training_worker", code)
    exchange = Path(tempfile.mkdtemp(prefix="lwc_worker_deploy_sync_"))
    outbox = exchange / "outbox"
    inbox = exchange / "inbox"
    inbox.mkdir()
    try:
        first = sync.export_changes("linux-deploy", outbox)
        check("changed-only sync exports all package types on first run",
              first.get("exported") == len(sync.PACKAGE_TYPES) and first.get("unchanged") == 0,
              str(first.get("exported")))
        second = sync.export_changes("linux-deploy", outbox)
        check("changed-only sync skips unchanged package types",
              second.get("exported") == 0
              and second.get("unchanged") == len(sync.PACKAGE_TYPES)
              and all(item.get("unchanged") for item in second.get("packages") or []),
              str(second))
        cycle = sync.sync_cycle(inbox, outbox)
        check("automatic sync cycle imports inbox and exports changed outbox safely",
              cycle.get("ran") is True and cycle.get("imported") == 0
              and cycle.get("unchanged") == len(sync.PACKAGE_TYPES)
              and cycle.get("no_network_service") is True, str(cycle)[:300])
    finally:
        shutil.rmtree(exchange, ignore_errors=True)

    fixed = {action: remote_worker.remote_command(action)
             for action in ("status", "start", "pause", "resume", "stop", "recover", "sync")}
    check("remote worker controls use fixed launcher and service commands only",
          all("$HOME/.local/bin/lwc-worker" in command for command in fixed.values())
          and "systemctl --user start lwc-worker.service" in fixed["start"]
          and "systemctl --user stop lwc-worker.service" in fixed["stop"])
    try:
        remote_worker.remote_command("run_arbitrary_code")
        rejected = False
    except ValueError:
        rejected = True
    check("unknown remote actions are rejected before any SSH call", rejected)

    def fake_runner(host, command, timeout):
        return {"ok": True, "exit_code": 0, "stderr": "", "stdout": json.dumps({
            "availability": "running", "status": "running", "authorized": True,
            "platform": "linux", "host": "Wimblton", "cycle": {"id": 3, "status": "running",
            "iterations": 5, "checkpoints": 5}, "resources": {"ram_mb": 45.0,
            "gpu": {"models_loaded": False}}, "metrics": {"avg_cpu_percent_of_total": 1.2},
            "last_sync_error": ""})}
    remote = remote_worker.remote_worker_status(runner=fake_runner)
    text = remote_worker.remote_worker_text(remote)
    check("remote worker status parses JSON and renders Linux control information",
          remote.get("ok") is True and "Wimblton" in text and "GPU models loaded: False" in text
          and "iterations=5" in text, text)

    spec = importlib.util.spec_from_file_location(
        "worker_endurance_benchmark", ROOT / "scripts" / "worker_endurance_benchmark.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    matched = bench._matched_evaluation([
        {"scenario": "alpha", "difficulty": "normal", "seed": 1, "score": 50,
         "objective_progress": 40},
        {"scenario": "alpha", "difficulty": "normal", "seed": 2, "score": 70,
         "objective_progress": 50},
        {"scenario": "alpha", "difficulty": "hard", "seed": 3, "score": 20,
         "objective_progress": 10},
        {"scenario": "beta", "difficulty": "easy", "seed": 4, "score": 40,
         "objective_progress": 30},
        {"scenario": "beta", "difficulty": "easy", "seed": 5, "score": 52,
         "objective_progress": 36},
    ])
    check("matched evaluation compares same scenario and consistent difficulty only",
          matched["method"] == "matched_scenario_and_consistent_difficulty"
          and matched["consistent_difficulty"] is True and matched["group_count"] == 2
          and matched["average_matched_score_change"] == 16.0
          and matched["matched_groups_improved"] == 2
          and all(item["difficulty"] in ("normal", "easy") for item in matched["groups"]),
          str(matched))

    match_folder = fresh_data("lwc_worker_match_")
    training.init_academy()
    owner = int(autonomous.ensure_long_term_campaign()["id"])
    supervisor.record_observation(owner, "economic_development", 40, 40, difficulty="normal",
                                  seed=11, strategy="balanced", source="unseen_eval")
    supervisor.record_observation(owner, "economic_development", 90, 90, difficulty="hard",
                                  seed=12, strategy="balanced", source="unseen_eval")
    supervisor.record_observation(owner, "economic_development", 50, 45, difficulty="normal",
                                  seed=13, strategy="balanced", source="unseen_eval")
    assessment = supervisor.assess_agent(owner, scenario="economic_development",
                                         difficulty="normal")
    history = assessment["history"]
    check("supervisor keeps matched difficulty observations separate from harder runs",
          history.get("matched_difficulty") == "normal"
          and history.get("consistent_difficulty") is True
          and history.get("scenario_observations") == 2
          and history.get("scenario_observations_all_difficulties") == 3
          and history.get("early_average") == 40.0 and history.get("late_average") == 50.0,
          str(history))
    check("supervisor unseen evaluation records the matched scenario and difficulty",
          assessment["unseen_evaluation"].get("difficulty") == "normal"
          and assessment["unseen_evaluation"].get("scenario") == "economic_development"
          and assessment["baseline"].get("difficulty") == "normal")
    shutil.rmtree(folder, ignore_errors=True)
    shutil.rmtree(match_folder, ignore_errors=True)


# ------------------------------------------------------- 7. deployment package
def test_local_linux_package_build_and_verify():
    spec = importlib.util.spec_from_file_location(
        "build_linux_worker_package", ROOT / "scripts" / "build_linux_worker_package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = Path(tempfile.mkdtemp(prefix="lwc_worker_pkg_"))
    try:
        built = module.build_package(output)
        check("portable Linux package builds with launcher, manifest and checksum",
              built["built"] is True and Path(built["package"]).is_file()
              and built["bytes"] > 100000 and built["remote_deployed"] is False
              and built["no_network"] is True and built["system_changes"] is False)
        sidecar = Path(str(built["package"]) + ".sha256")
        check("package sidecar checksum exists and matches",
              sidecar.is_file() and built["sha256"] in sidecar.read_text(encoding="utf-8"))
        verified = module.verify_package(built["package"], run_smoke=True)
        names = {item["name"]: item["passed"] for item in verified["checks"]}
        check("package manifest and checksums verify after extraction",
              names.get("every manifest file checksum matches") is True
              and names.get("archive has no absolute paths, links or traversal entries") is True
              and names.get("launcher exists and is executable") is True
              and names.get("installation notes exist") is True)
        check("extracted package runs local worker verification in isolation",
              verified.get("passed") is True
              and names.get("extracted package runs local worker verification") is True,
              str([item for item in verified["checks"] if not item["passed"]]))
        check("package verification reports no deployment or system change",
              verified.get("remote_deployed") is False
              and verified.get("system_changes") is False
              and names.get("launcher installs no service and no system changes") is True)
        check("package and verification keep existing services and configuration untouched",
              "systemctl" not in module.LAUNCHER and "sudo" not in module.LAUNCHER
              and "No network service" in module.INSTALL_TEXT)
    finally:
        shutil.rmtree(output, ignore_errors=True)


def main() -> int:
    tests = (test_resource_monitoring_and_linux_idle_helpers,
             test_worker_runtime_controls_and_recovery,
             test_controlled_sync_packages_conflicts_and_rollback,
             test_retention_and_archival_controls,
             test_training_worker_ui,
             test_deployment_cpu_gpu_sync_and_matched_evaluation,
             test_local_linux_package_build_and_verify)
    for test in tests:
        try:
            test()
        except Exception as exc:           # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:50]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
