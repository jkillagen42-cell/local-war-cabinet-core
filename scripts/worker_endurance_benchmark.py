"""Longer local Training Worker endurance benchmark.

Runs the standalone worker in the background on a temporary data folder,
measures CPU, RAM, database growth, checkpoints, learning, supervisor results,
repeated failures, unseen-scenario improvement, simulated recovery and
retention/archival. No network, cloud, paid API or game input is used.

Usage:
    python scripts/worker_endurance_benchmark.py --iterations 16 --output docs/worker_endurance_benchmark.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def wait_until(predicate, timeout: float = 300.0, step: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def _consecutive_failures(rows: list[dict]) -> dict:
    max_run = 0
    run = 0
    total = 0
    for row in rows:
        if bool(row.get("genuine_improvement")):
            run = 0
        else:
            run += 1
            total += 1
            max_run = max(max_run, run)
    return {"non_genuine_iterations": total, "longest_repeated_failure_run": max_run}


def _matched_evaluation(eval_rows: list[dict]) -> dict:
    """Compare evaluations only inside the same scenario and difficulty pair."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in eval_rows:
        key = (str(row.get("scenario")), str(row.get("difficulty") or "normal"))
        groups.setdefault(key, []).append(row)
    matched_groups = []
    for (scenario, difficulty), items in sorted(groups.items()):
        if len(items) < 2:
            continue
        half = max(1, len(items) // 2)
        first = items[:half]
        last = items[half:] or items[-1:]
        first_score = sum(float(row.get("score") or 0.0) for row in first) / len(first)
        last_score = sum(float(row.get("score") or 0.0) for row in last) / len(last)
        first_obj = sum(float(row.get("objective_progress") or 0.0) for row in first) / len(first)
        last_obj = sum(float(row.get("objective_progress") or 0.0) for row in last) / len(last)
        matched_groups.append({
            "scenario": scenario, "difficulty": difficulty,
            "evaluation_count": len(items),
            "seeds": [int(row.get("seed") or 0) for row in items],
            "first_half_average_score": round(first_score, 2),
            "second_half_average_score": round(last_score, 2),
            "score_change": round(last_score - first_score, 2),
            "first_half_average_objective": round(first_obj, 2),
            "second_half_average_objective": round(last_obj, 2),
            "objective_change": round(last_obj - first_obj, 2),
            "improved": bool(last_score > first_score and last_obj >= first_obj),
        })
    score_changes = [item["score_change"] for item in matched_groups]
    obj_changes = [item["objective_change"] for item in matched_groups]
    return {
        "method": "matched_scenario_and_consistent_difficulty",
        "consistent_difficulty": True,
        "groups": matched_groups, "group_count": len(matched_groups),
        "evaluation_count": sum(item["evaluation_count"] for item in matched_groups),
        "average_matched_score_change": round(sum(score_changes) / len(score_changes), 2)
        if score_changes else 0.0,
        "average_matched_objective_change": round(sum(obj_changes) / len(obj_changes), 2)
        if obj_changes else 0.0,
        "matched_groups_improved": sum(1 for item in matched_groups if item["improved"]),
    }


def _mistake_summary(rows: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        mistakes = row.get("mistakes") or {}
        if isinstance(mistakes, dict):
            for key, value in mistakes.items():
                counts[str(key)] = counts.get(str(key), 0) + int(value or 0)
        elif isinstance(mistakes, list):
            for key in mistakes:
                counts[str(key)] = counts.get(str(key), 0) + 1
    repeated = {key: value for key, value in counts.items() if value >= 2}
    return {"counts": counts, "repeated": repeated,
            "max_repeated_mistake": max(repeated.values()) if repeated else 0}


def run_benchmark(iterations: int = 16, max_cpu: float = 50.0, max_ram: float = 300.0,
                  max_daily: float = 60.0, keep_data: bool = False) -> dict:
    requested = max(2, int(iterations))
    folder = Path(tempfile.mkdtemp(prefix="lwc_worker_endurance_"))
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    from lwc import autonomous, maintenance, supervisor, training, worker_runtime

    training.init_academy()
    worker_runtime.authorize_worker("endurance-local-token")
    campaign = autonomous.ensure_long_term_campaign()
    owner = int(campaign["id"])
    initial_lt = autonomous.long_term_summary(owner)
    db_before = autonomous.database_metrics()
    config = autonomous.normalize_config({
        "goal": "worker_endurance_benchmark",
        "speed": "accelerated",
        "train_only_when_idle": False,
        "max_cpu_percent": max_cpu,
        "max_ram_mb": max_ram,
        "max_daily_minutes": max_daily,
        "max_iterations_per_run": requested,
        "iteration_sleep_s": 0.02,
        "base_delay_s": 0.0,
        "checkpoint_every": 1,
        "unseen_evaluations": 2,
    })
    wall_started = time.time()
    started = worker_runtime.start_worker(config, max_iterations=requested)
    if not started.get("started"):
        raise RuntimeError(f"Worker did not start: {started}")
    cycle_id = int(started["cycle_id"])
    duplicate = worker_runtime.start_worker(config)
    finished = wait_until(lambda: not worker_runtime._thread_alive(), timeout=300.0)
    if not finished:
        worker_runtime.stop_worker()
        raise RuntimeError("Endurance phase did not finish in time")
    phase1_seconds = round(time.time() - wall_started, 3)
    phase1_cycle = autonomous.get_cycle(cycle_id)
    phase1_metrics = autonomous.cycle_metrics(cycle_id=cycle_id)
    db_phase1 = autonomous.database_metrics()
    phase1_turns = int(autonomous.long_term_summary(owner).get("turn") or 0)
    # Simulated unexpected shutdown after the phase, then explicit recovery.
    with training.academy_conn() as conn:
        conn.execute("UPDATE learning_cycle SET status = 'running' WHERE id = ?", (cycle_id,))
    recovery = worker_runtime.recover_worker(resume=False)
    recovered_status = (autonomous.get_cycle(cycle_id) or {}).get("status")
    extra = 2
    resume_config = dict(config)
    resume_config["max_iterations_per_run"] = requested + extra
    resumed = worker_runtime.recover_worker(resume=True, config=resume_config)
    recovered_finished = wait_until(lambda: not worker_runtime._thread_alive(), timeout=180.0)
    final_cycle = autonomous.get_cycle(cycle_id)
    final_metrics = autonomous.cycle_metrics(cycle_id=cycle_id)
    final_lt = autonomous.long_term_summary(owner)
    db_after_training = autonomous.database_metrics()
    rows = list(reversed(autonomous.cycle_iterations(cycle_id=cycle_id, limit=1000)))
    verdicts: dict[str, int] = {}
    for row in rows:
        verdict = row.get("verdict") or "unknown"
        verdicts[verdict] = verdicts.get(verdict, 0) + 1
    assessments = supervisor.assessments(owner)
    # Unseen evaluations and seed reuse refusal.
    with training.academy_conn() as conn:
        eval_rows = [dict(row) for row in conn.execute(
            "SELECT scenario, difficulty, seed, score, objective_progress, strategy, mistakes_json "
            "FROM supervisor_evaluation WHERE owner_id = ? ORDER BY id", (owner,)).fetchall()]
    distinct_seeds = sorted({int(row["seed"]) for row in eval_rows})
    seen_refusal = False
    if eval_rows:
        last = eval_rows[-1]
        try:
            supervisor.run_unseen_evaluation(owner, last["scenario"], int(last["seed"]),
                                             strategy=last.get("strategy") or "balanced",
                                             difficulty=last.get("difficulty") or "normal")
        except ValueError:
            seen_refusal = True
    unseen_scores = [float(row["score"] or 0.0) for row in eval_rows]
    unseen_objectives = [float(row["objective_progress"] or 0.0) for row in eval_rows]
    half = max(1, len(eval_rows) // 2)
    unseen_first = unseen_scores[:half]
    unseen_last = unseen_scores[half:] or unseen_scores
    unseen_delta = (round(sum(unseen_last) / max(1, len(unseen_last)), 2)
                    - round(sum(unseen_first) / max(1, len(unseen_first)), 2)) if unseen_scores else 0.0
    matched_evaluation = _matched_evaluation(eval_rows)
    for group in matched_evaluation["groups"]:
        baseline = supervisor.baseline_for(owner, group["scenario"], group["difficulty"])
        group["baseline_score"] = baseline.get("baseline_score") if baseline else None
        group["score_change_vs_baseline"] = round(
            group["second_half_average_score"] - float(baseline.get("baseline_score") or 0.0), 2
        ) if baseline else None
    positive_unseen = sum(1 for row in rows
                          if float(row.get("score_delta") or 0.0) > 0
                          and float(row.get("objective_delta") or 0.0) > 0)
    scenario_improvements = {}
    for row in rows:
        scenario = row.get("scenario")
        if row.get("score_delta") is not None and scenario:
            scenario_improvements.setdefault(scenario, []).append(float(row["score_delta"] or 0.0))
    scenario_improvements = {key: round(sum(vals) / len(vals), 2)
                             for key, vals in scenario_improvements.items()}
    curriculum = autonomous.curriculum_rows(owner)
    trained = [row for row in curriculum if int(row.get("attempts") or 0) > 0]
    # Checkpoint reliability on the last exercise campaign.
    checkpoint_campaign = next((row.get("exercise_campaign_id") for row in reversed(rows)
                                if row.get("exercise_campaign_id")), None)
    checkpoint_count = len(training.list_checkpoints(checkpoint_campaign)) if checkpoint_campaign else 0
    restore_ok = False
    if checkpoint_campaign:
        try:
            restore = training.restore_checkpoint(checkpoint_campaign)
            restore_ok = bool(restore.get("restored") and restore.get("state"))
        except Exception:                     # noqa: BLE001
            restore_ok = False
    # Retention and archival.
    maintenance.set_retention_settings(
        keep_cycle_iterations=max(4, requested // 2), keep_campaign_files=50,
        keep_archive_rows=5000, keep_sync_packages=500)
    retention = maintenance.run_retention()
    db_after_retention = autonomous.database_metrics()
    system = autonomous.system_stats()
    leftover_threads = [t.name for t in threading.enumerate()
                        if t.name in (autonomous.CYCLE_THREAD_NAME,
                                      worker_runtime.WORKER_THREAD_NAME) and t.is_alive()]
    phase1_checkpoints = int(phase1_cycle["checkpoints"] or 0)
    final_checkpoints = int(final_cycle["checkpoints"] or 0)
    report = {
        "benchmark": "standalone_worker_endurance",
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "local_only": True, "network_used": False, "existing_data_preserved": True,
        "data_folder_removed": not keep_data,
        "config": {key: config.get(key) for key in
                   ("speed", "max_cpu_percent", "max_ram_mb", "max_daily_minutes",
                    "train_only_when_idle", "checkpoint_every", "unseen_evaluations",
                    "max_iterations_per_run")},
        "requested_iterations": requested,
        "phase1": {
            "seconds": phase1_seconds, "iterations": int(phase1_cycle["iterations"]),
            "long_term_turns": phase1_turns, "checkpoints": phase1_checkpoints,
            "cpu_seconds": phase1_metrics["total_cpu_seconds"],
            "effective_cpu_percent_of_wall": round(
                phase1_metrics["total_cpu_seconds"] / max(0.001, phase1_seconds) * 100.0, 1),
            "avg_cpu_percent_of_wall": phase1_metrics["avg_cpu_percent_of_wall"],
            "peak_ram_mb": phase1_metrics["peak_ram_mb"],
            "db_before_mb": round(db_before["total_mb"], 3),
            "db_after_mb": round(db_phase1["total_mb"], 3),
            "db_growth_bytes": int(db_phase1["total_bytes"]) - int(db_before["total_bytes"]),
            "db_growth_mb": round((int(db_phase1["total_bytes"])
                                   - int(db_before["total_bytes"])) / 1048576, 3),
        },
        "duplicate_start_refused": duplicate.get("started") is False,
        "duplicate_reason": duplicate.get("reason"),
        "recovery": {
            "simulated_unexpected_shutdown": True,
            "recovered_count": recovery.get("recovered"),
            "status_after_recovery": recovered_status,
            "resumed": bool(resumed.get("resumed")),
            "extra_iterations_completed": int(final_cycle["iterations"]) - int(phase1_cycle["iterations"]),
            "iterations_after_recovery": int(final_cycle["iterations"]),
            "checkpoints_before_recovery": phase1_checkpoints,
            "checkpoints_after_recovery": final_checkpoints,
            "recovery_preserved_state": bool(
                final_cycle["iterations"] >= int(phase1_cycle["iterations"]) + 1
                and final_checkpoints > phase1_checkpoints),
        },
        "final": {
            "worker_status": worker_runtime.worker_status()["status"],
            "cycle_status": final_cycle["status"],
            "iterations": int(final_cycle["iterations"]),
            "checkpoints": final_checkpoints,
            "total_cpu_seconds": final_metrics["total_cpu_seconds"],
            "avg_iteration_s": final_metrics["avg_iteration_s"],
            "avg_cpu_percent_of_wall": final_metrics["avg_cpu_percent_of_wall"],
            "peak_ram_mb": final_metrics["peak_ram_mb"],
            "process_working_set_mb": system.get("working_set_mb"),
            "process_peak_working_set_mb": system.get("peak_working_set_mb"),
            "db_growth_mb": round((int(db_after_training["total_bytes"])
                                   - int(db_before["total_bytes"])) / 1048576, 3),
            "campaign_files_after": db_after_training["campaign_files"],
            "avg_score_delta": final_metrics["avg_score_delta"],
            "avg_objective_delta": final_metrics["avg_objective_delta"],
            "genuine_improvements": final_metrics["genuine_improvements"],
            "difficulty_changes": final_metrics["difficulty_changes"],
            "lessons_recorded": final_metrics["lessons_recorded"],
            "verdicts": verdicts,
        },
        "learning_performance": {
            "scenarios_attempted": len(trained),
            "curriculum_attempt_total": sum(int(row.get("attempts") or 0) for row in trained),
            "difficulty_by_scenario": {row["scenario"]: row["difficulty"] for row in trained},
            "long_term": {
                "score_before": initial_lt.get("score"), "score_after": final_lt.get("score"),
                "objective_before": initial_lt.get("objective_progress"),
                "objective_after": final_lt.get("objective_progress"),
                "overall_before": initial_lt.get("overall_progress"),
                "overall_after": final_lt.get("overall_progress"),
                "turns_before": initial_lt.get("turn"), "turns_after": final_lt.get("turn"),
                "max_turns": final_lt.get("max_turns"),
                "incomplete_mechanics": len(final_lt.get("incomplete_mechanics") or []),
            },
            "repetition_alone_never_raised_difficulty": not any(
                bool(row.get("difficulty_changed")) and not bool(row.get("genuine_improvement"))
                for row in rows),
        },
        "supervisor_effectiveness": {
            "assessments_recorded": len(assessments),
            "genuine_verdicts": sum(1 for row in assessments if int(row.get("genuine_improvement") or 0)),
            "verdict_counts": verdicts,
            "blocked_or_non_genuine_iterations": sum(1 for row in rows if not row.get("genuine_improvement")),
            "unseen_evaluations": len(eval_rows),
            "distinct_unseen_seeds": len(distinct_seeds),
            "seen_seed_reuse_refused": seen_refusal,
            "training_agent_grades_itself": False,
        },
        "repeated_failures": _consecutive_failures(rows),
        "repeated_mistakes": _mistake_summary(rows),
        "unseen_scenario_improvement": {
            "iterations_with_positive_score_and_objective_delta": positive_unseen,
            "average_unseen_score_first_half": round(sum(unseen_first) / max(1, len(unseen_first)), 2)
            if unseen_scores else 0.0,
            "average_unseen_score_second_half": round(sum(unseen_last) / max(1, len(unseen_last)), 2)
            if unseen_scores else 0.0,
            "unseen_score_change": unseen_delta,
            "average_unseen_objective": round(sum(unseen_objectives) / max(1, len(unseen_objectives)), 2)
            if unseen_objectives else 0.0,
            "mean_score_delta_by_scenario": scenario_improvements,
            "matched_evaluation": matched_evaluation,
            "evaluation_method": matched_evaluation["method"],
            "matched_score_change": matched_evaluation["average_matched_score_change"],
            "matched_objective_change": matched_evaluation["average_matched_objective_change"],
            "matched_group_count": matched_evaluation["group_count"],
            "matched_groups_improved": matched_evaluation["matched_groups_improved"],
            "consistent_difficulty": True,
            "supervisor_confirmed": any(bool(row.get("genuine_improvement")) for row in rows),
        },
        "checkpoint_reliability": {
            "iterations": len(rows),
            "iterations_with_checkpoint": sum(1 for row in rows if row.get("checkpoint")),
            "all_iterations_checkpointed": all(bool(row.get("checkpoint")) for row in rows),
            "latest_exercise_campaign_checkpoints": checkpoint_count,
            "latest_checkpoint_restore_ok": restore_ok,
        },
        "retention": {
            "settings": retention["settings"],
            "cycle_rows_archived": retention["cycle_iterations"].get("archived"),
            "live_cycle_rows_after": len(autonomous.cycle_iterations(limit=1000)),
            "archive_rows_present": maintenance.retention_status()["archive_cycle_rows"],
            "campaign_files_moved": retention["campaign_files"].get("moved"),
            "live_mb_before_retention": round(db_after_training["total_mb"], 3),
            "live_mb_after_retention": round(db_after_retention["total_mb"], 3),
            "live_reduction_bytes": retention.get("live_reduction_bytes"),
            "archive_mb": retention.get("archive_mb"),
            "history_preserved": maintenance.retention_status()["archive_cycle_rows"] >= 1,
        },
        "workers": {
            "leftover_threads": leftover_threads,
            "worker_thread_alive": worker_runtime._thread_alive(),
            "lock_present": worker_runtime.lock_path().exists(),
            "training_workers": training.active_worker_count(),
        },
    }
    report["verification"] = {
        "no_duplicate_workers": not leftover_threads and not worker_runtime._thread_alive(),
        "lock_released": not worker_runtime.lock_path().exists(),
        "measured_cpu": final_metrics["total_cpu_seconds"] > 0,
        "measured_ram": final_metrics["peak_ram_mb"] > 0,
        "measured_db_growth": report["phase1"]["db_growth_bytes"] > 0,
        "checkpoints_reliable": report["checkpoint_reliability"]["all_iterations_checkpointed"]
        and restore_ok,
        "recovery_measured": report["recovery"]["recovery_preserved_state"],
        "learning_measured": final_metrics["lessons_recorded"] >= 1
        and report["learning_performance"]["long_term"]["turns_after"] > 0,
        "supervisor_measured": len(assessments) >= 1 and seen_refusal,
        "unseen_improvement_measured": len(distinct_seeds) >= 2,
        "matched_scenario_evaluation_measured": matched_evaluation["group_count"] >= 1,
        "retention_measured": (retention["cycle_iterations"].get("archived") or 0) >= 1
        and report["retention"]["history_preserved"],
    }
    report["passed"] = (all(report["verification"].values())
                        and report["duplicate_start_refused"])
    if not keep_data:
        shutil.rmtree(folder, ignore_errors=True)
    return report


def report_text(report: dict) -> str:
    p1 = report["phase1"]
    fin = report["final"]
    rec = report["recovery"]
    sup = report["supervisor_effectiveness"]
    fail = report["repeated_failures"]
    unseen = report["unseen_scenario_improvement"]
    lt = report["learning_performance"]["long_term"]
    lines = [
        "STANDALONE TRAINING WORKER ENDURANCE BENCHMARK",
        f"Generated: {report['generated_at']} | Local only: {report['local_only']} | "
        f"Network used: {report['network_used']} | PASSED: {report['passed']}",
        f"Config: max CPU={report['config']['max_cpu_percent']}% max RAM="
        f"{report['config']['max_ram_mb']} MB daily={report['config']['max_daily_minutes']} min "
        f"checkpoints every {report['config']['checkpoint_every']}",
        "",
        f"PHASE 1: {p1['iterations']} iterations in {p1['seconds']} s | CPU {p1['cpu_seconds']} s "
        f"({p1['effective_cpu_percent_of_wall']}% of wall) | peak RAM {p1['peak_ram_mb']} MB | "
        f"checkpoints {p1['checkpoints']} | DB growth {p1['db_growth_mb']} MB | "
        f"long-term turns {p1['long_term_turns']}",
        f"Duplicate worker start refused: {report['duplicate_start_refused']}",
        "",
        "RECOVERY AFTER SIMULATED SHUTDOWN",
        f"- Recovered cycles: {rec['recovered_count']} | status {rec['status_after_recovery']} | "
        f"resumed: {rec['resumed']} | extra iterations: {rec['extra_iterations_completed']} | "
        f"iterations after recovery: {rec['iterations_after_recovery']} | checkpoints "
        f"{rec['checkpoints_before_recovery']} -> {rec['checkpoints_after_recovery']}",
        "",
        "MEASURED FINAL RESULTS",
        f"- Total CPU {fin['total_cpu_seconds']} s | avg iteration {fin['avg_iteration_s']} s | "
        f"avg CPU of wall {fin['avg_cpu_percent_of_wall']}% | peak RAM {fin['peak_ram_mb']} MB | "
        f"process working set {fin['process_working_set_mb']} MB",
        f"- Live DB growth {fin['db_growth_mb']} MB | campaign DB files {fin['campaign_files_after']} | "
        f"checkpoints {fin['checkpoints']}",
        f"- Learning: scenarios attempted {report['learning_performance']['scenarios_attempted']} | "
        f"lessons recorded {fin['lessons_recorded']} | genuine improvements {fin['genuine_improvements']} | "
        f"difficulty increases {fin['difficulty_changes']}",
        f"- Long-term: score {lt['score_before']} -> {lt['score_after']} | objective "
        f"{lt['objective_before']}% -> {lt['objective_after']}% | turns {lt['turns_before']} -> "
        f"{lt['turns_after']}/{lt['max_turns']}",
        f"- Supervisor: {sup['assessments_recorded']} assessments | verdicts {sup['verdict_counts']} | "
        f"blocked/non-genuine iterations {sup['blocked_or_non_genuine_iterations']} | unseen "
        f"evaluations {sup['unseen_evaluations']} across {sup['distinct_unseen_seeds']} unique seeds | "
        f"seen seed reuse refused: {sup['seen_seed_reuse_refused']}",
        f"- Repeated failures: non-genuine iterations {fail['non_genuine_iterations']} | longest "
        f"non-genuine run {fail['longest_repeated_failure_run']} | repeated mistakes "
        f"{report['repeated_mistakes']['repeated'] or 'none'}",
        f"- Unseen scenarios: positive score+objective iterations {unseen['iterations_with_positive_score_and_objective_delta']} | "
        f"mixed-scenario average score change {unseen['unseen_score_change']} | "
        f"unseen average objective {unseen['average_unseen_objective']}%",
        f"- Matched evaluation (same scenario, consistent difficulty): "
        f"{unseen['matched_group_count']} group(s), "
        f"{unseen['matched_evaluation']['evaluation_count']} evaluation(s) | score change "
        f"{unseen['matched_score_change']} | objective change {unseen['matched_objective_change']} | "
        f"groups improved {unseen['matched_groups_improved']}/{unseen['matched_group_count']} | "
        f"method {unseen['evaluation_method']}",
        f"- Checkpoints: {report['checkpoint_reliability']['iterations_with_checkpoint']}/"
        f"{report['checkpoint_reliability']['iterations']} iterations checkpointed | latest "
        f"checkpoint restored: {report['checkpoint_reliability']['latest_checkpoint_restore_ok']}",
        f"- Retention: archived {report['retention']['cycle_rows_archived']} cycle rows | live "
        f"{report['retention']['live_mb_before_retention']} MB -> "
        f"{report['retention']['live_mb_after_retention']} MB | archive "
        f"{report['retention']['archive_mb']} MB | history preserved: "
        f"{report['retention']['history_preserved']}",
        f"- Workers left: {report['workers']}",
        f"Verification: {json.dumps(report['verification'], sort_keys=True)}",
        f"Existing campaign data preserved: {report['existing_data_preserved']} | temporary "
        f"folder removed: {report['data_folder_removed']}",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=16)
    parser.add_argument("--max-cpu", type=float, default=50.0)
    parser.add_argument("--max-ram", type=float, default=300.0)
    parser.add_argument("--max-daily", type=float, default=60.0)
    parser.add_argument("--keep-data", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    report = run_benchmark(args.iterations, args.max_cpu, args.max_ram, args.max_daily,
                           args.keep_data)
    print(report_text(report))
    if args.output:
        target = Path(args.output)
        if not target.is_absolute():
            target = ROOT / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"\nSaved JSON report: {target}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
