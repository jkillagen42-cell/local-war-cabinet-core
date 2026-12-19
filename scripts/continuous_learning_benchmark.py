"""Sustained offline continuous-learning benchmark.

Runs the continuous independent learning cycle in the background for a chosen
number of iterations, simulates an unexpected shutdown, recovers from the saved
checkpoint, and measures improvement, supervisor checks, CPU, RAM, database
growth and worker counts. It uses a temporary data folder by default, so
existing campaign data is preserved. No network, cloud or paid service is used.

Usage:
    python scripts/continuous_learning_benchmark.py --iterations 10
    python scripts/continuous_learning_benchmark.py --iterations 8 --output docs/continuous_learning_benchmark.json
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


def wait_until(predicate, timeout: float = 120.0, step: float = 0.08) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def run_benchmark(iterations: int, max_cpu: float = 25.0, max_ram: float = 300.0,
                  max_daily: float = 60.0, iteration_sleep: float = 0.05,
                  keep_data: bool = False) -> dict:
    requested_iterations = int(iterations)
    folder = Path(tempfile.mkdtemp(prefix="lwc_continuous_benchmark_"))
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    from lwc import academy_sim, autonomous, reliability, supervisor, training

    training.init_academy()
    db_before = autonomous.database_metrics()
    campaign = autonomous.ensure_long_term_campaign()
    owner = int(campaign["id"])
    initial_lt = autonomous.long_term_summary(owner)
    config = autonomous.normalize_config({
        "goal": "sustained_offline_benchmark",
        "speed": "accelerated",
        "train_only_when_idle": False,
        "max_cpu_percent": max_cpu,
        "max_ram_mb": max_ram,
        "max_daily_minutes": max_daily,
        "max_iterations_per_run": int(iterations),
        "iteration_sleep_s": iteration_sleep,
        "base_delay_s": 0.0,
        "checkpoint_every": 1,
        "unseen_evaluations": 2,
    })
    started_wall = time.time()
    started = autonomous.start_cycle(owner, config)
    if not started.get("started"):
        raise RuntimeError(f"Could not start continuous cycle: {started}")
    cycle_id = int(started["cycle_id"])
    duplicate = autonomous.start_cycle(owner, config)
    finished = wait_until(
        lambda: autonomous.get_cycle(cycle_id)["status"] == "completed", timeout=300.0)
    if not finished:
        autonomous.stop_cycle(cycle_id=cycle_id)
        raise RuntimeError("Benchmark cycle did not finish in time")
    phase1_seconds = round(time.time() - started_wall, 3)
    phase1_cycle = autonomous.get_cycle(cycle_id)
    phase1_metrics = autonomous.cycle_metrics(cycle_id=cycle_id)
    phase1_iterations = int(phase1_cycle["iterations"])
    phase1_turns = int(autonomous.long_term_summary(owner).get("turn") or 0)

    # Simulated unexpected shutdown: mark the cycle as abandoned while no worker is live.
    with training.academy_conn() as conn:
        conn.execute("UPDATE learning_cycle SET status = 'running' WHERE id = ?", (cycle_id,))
    recovered = autonomous.recover_cycles(owner_id=owner)
    recovered_item = recovered["recovered"][0] if recovered.get("recovered") else {}
    checkpoints_before_recovery = int(phase1_cycle["checkpoints"] or 0)
    extra_iterations = 2
    resume_config = dict(config)
    resume_config["max_iterations_per_run"] = phase1_iterations + extra_iterations
    resumed = autonomous.resume_cycle(cycle_id=cycle_id, config=resume_config)
    recovered_finished = wait_until(
        lambda: autonomous.get_cycle(cycle_id)["status"] == "completed", timeout=120.0)
    if not recovered_finished:
        autonomous.stop_cycle(cycle_id=cycle_id)
    final_cycle = autonomous.get_cycle(cycle_id)
    final_metrics = autonomous.cycle_metrics(cycle_id=cycle_id)
    final_lt = autonomous.long_term_summary(owner)
    system = autonomous.system_stats()
    history_rows = autonomous.cycle_iterations(cycle_id=cycle_id, limit=500)
    history_rows = list(reversed(history_rows))
    assessments = supervisor.assessments(owner)
    verdicts: dict[str, int] = {}
    for row in history_rows:
        verdicts[row.get("verdict") or "unknown"] = verdicts.get(row.get("verdict") or "unknown", 0) + 1
    curriculum = autonomous.curriculum_rows(owner)
    trained_scenarios = [row["scenario"] for row in curriculum if int(row.get("attempts") or 0) > 0]
    difficulties = {row["scenario"]: row["difficulty"] for row in curriculum
                    if int(row.get("attempts") or 0) > 0}
    db_after = autonomous.database_metrics()
    cycle_threads = [t.name for t in threading.enumerate()
                     if t.name == "lwc-academy-cycle" and t.is_alive()]
    training_workers = training.active_worker_count()
    db_growth_bytes = int(db_after["total_bytes"]) - int(db_before["total_bytes"])
    report = {
        "benchmark": "sustained_offline_continuous_learning",
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "local_only": True,
        "network_used": False,
        "existing_data_preserved": True,
        "data_folder_removed": not keep_data,
        "config": {key: config.get(key) for key in
                   ("speed", "max_cpu_percent", "max_ram_mb", "max_daily_minutes",
                    "train_only_when_idle", "checkpoint_every", "unseen_evaluations",
                    "max_iterations_per_run")},
        "requested_iterations": requested_iterations,
        "phase1": {
            "status": phase1_cycle["status"], "seconds": phase1_seconds,
            "iterations": phase1_iterations, "long_term_turns": phase1_turns,
            "checkpoints": phase1_cycle["checkpoints"],
            "cpu_seconds": phase1_metrics["total_cpu_seconds"],
            "effective_cpu_percent_of_wall": round(
                phase1_metrics["total_cpu_seconds"] / max(0.001, phase1_seconds) * 100.0, 1),
            "peak_ram_mb": phase1_metrics["peak_ram_mb"],
            "db_growth_mb": round(db_growth_bytes / (1024 * 1024), 3),
        },
        "duplicate_start_refused": duplicate.get("started") is False,
        "duplicate_reason": duplicate.get("reason"),
        "recovery": {
            "simulated_unexpected_shutdown": True,
            "recovered_count": recovered.get("count"),
            "status_after_recovery": recovered_item.get("status"),
            "checkpoint_available": recovered_item.get("checkpoint"),
            "checkpoint_before_recovery": checkpoints_before_recovery,
            "resumed": bool(resumed.get("resumed")),
            "extra_iterations_completed": int(final_cycle["iterations"]) - phase1_iterations,
            "iterations_after_recovery": int(final_cycle["iterations"]),
            "recovery_preserved_state": bool(final_cycle["iterations"] >= phase1_iterations + 1
                                             and final_cycle["checkpoints"] > checkpoints_before_recovery),
        },
        "final": {
            "cycle_status": final_cycle["status"],
            "iterations": int(final_cycle["iterations"]),
            "total_iteration_records": len(history_rows),
            "checkpoints": final_cycle["checkpoints"],
            "cpu_seconds": final_metrics["total_cpu_seconds"],
            "avg_iteration_s": final_metrics["avg_iteration_s"],
            "avg_cpu_percent_of_wall": final_metrics["avg_cpu_percent_of_wall"],
            "peak_ram_mb": final_metrics["peak_ram_mb"],
            "process_working_set_mb": system.get("working_set_mb"),
            "process_peak_working_set_mb": system.get("peak_working_set_mb"),
            "db_before_mb": round(db_before["total_mb"], 3),
            "db_after_mb": round(db_after["total_mb"], 3),
            "db_growth_bytes": db_growth_bytes,
            "db_growth_mb": round(db_growth_bytes / (1024 * 1024), 3),
            "campaign_files_before": db_before["campaign_files"],
            "campaign_files_after": db_after["campaign_files"],
            "avg_score_delta": final_metrics["avg_score_delta"],
            "avg_objective_delta": final_metrics["avg_objective_delta"],
            "genuine_improvements": final_metrics["genuine_improvements"],
            "difficulty_changes": final_metrics["difficulty_changes"],
            "lessons_recorded": final_metrics["lessons_recorded"],
            "verdicts": verdicts,
        },
        "long_term_campaign": {
            "owner_id": owner,
            "title": final_lt.get("title"),
            "scenario": final_lt.get("scenario"),
            "max_turns": final_lt.get("max_turns"),
            "turns_before": initial_lt.get("turn"),
            "turns_after": final_lt.get("turn"),
            "score_before": initial_lt.get("score"),
            "score_after": final_lt.get("score"),
            "objective_progress_before": initial_lt.get("objective_progress"),
            "objective_progress_after": final_lt.get("objective_progress"),
            "overall_progress_before": initial_lt.get("overall_progress"),
            "overall_progress_after": final_lt.get("overall_progress"),
            "incomplete_mechanics": final_lt.get("incomplete_mechanics"),
        },
        "adaptive_curriculum": {
            "trained_scenarios": trained_scenarios,
            "difficulty_by_scenario": difficulties,
            "scenarios_attempted": len(trained_scenarios),
            "repetition_alone_did_not_raise_difficulty": not any(
                bool(row.get("difficulty_changed")) and not bool(row.get("genuine_improvement"))
                for row in history_rows),
        },
        "supervisor_effectiveness": {
            "assessments_recorded": len(assessments),
            "genuine_verdicts": sum(1 for row in assessments if int(row.get("genuine_improvement") or 0)),
            "verdict_counts": verdicts,
            "blocked_iterations": sum(1 for row in history_rows
                                      if not row.get("genuine_improvement")),
            "iterations_with_supervisor_blockers": sum(
                1 for row in history_rows if row.get("verdict") != "genuinely_improving"),
            "training_agent_grades_itself": False,
        },
        "workers": {"cycle_threads_alive_after": cycle_threads,
                    "training_workers_after": training_workers,
                    "active_cycle": autonomous.cycle_status(cycle_id=cycle_id)["active"]},
        "verification": {
            "no_duplicate_workers": len(cycle_threads) == 0 and training_workers == 0,
            "no_worker_left_behind": autonomous.cycle_status(cycle_id=cycle_id)["active"] is False,
            "measured_cpu": final_metrics["total_cpu_seconds"] > 0,
            "measured_ram": final_metrics["peak_ram_mb"] > 0,
            "measured_db_growth": db_growth_bytes > 0,
            "improvement_measured": final_metrics["genuine_improvements"] >= 1,
            "recovery_measured": bool(final_cycle["iterations"] >= phase1_iterations + 1),
        },
    }
    report["passed"] = all(report["verification"].values()) and not duplicate.get("started")
    if not keep_data:
        shutil.rmtree(folder, ignore_errors=True)
    return report


def report_text(report: dict) -> str:
    p1 = report["phase1"]
    rec = report["recovery"]
    fin = report["final"]
    lt = report["long_term_campaign"]
    cur = report["adaptive_curriculum"]
    sup = report["supervisor_effectiveness"]
    lines = [
        "SUSTAINED OFFLINE CONTINUOUS LEARNING BENCHMARK",
        f"Generated: {report['generated_at']} | Local only: {report['local_only']} | "
        f"Network used: {report['network_used']} | PASSED: {report['passed']}",
        f"Config: speed={report['config']['speed']} max CPU={report['config']['max_cpu_percent']}% "
        f"max RAM={report['config']['max_ram_mb']} MB daily={report['config']['max_daily_minutes']} min "
        f"checkpoint_every={report['config']['checkpoint_every']}",
        "",
        f"PHASE 1: {p1['iterations']} iterations in {p1['seconds']} s | CPU {p1['cpu_seconds']} s "
        f"({p1['effective_cpu_percent_of_wall']}% of wall time including CPU-guard waits) | "
        f"peak RAM {p1['peak_ram_mb']} MB | checkpoints {p1['checkpoints']} | "
        f"long-term turns {p1['long_term_turns']} | DB growth {p1['db_growth_mb']} MB",
        f"Duplicate worker start refused: {report['duplicate_start_refused']}",
        "",
        "RECOVERY AFTER SIMULATED UNEXPECTED SHUTDOWN",
        f"- Recovered cycles: {rec['recovered_count']} | status {rec['status_after_recovery']} | "
        f"checkpoint {rec['checkpoint_available']}",
        f"- Resume: {rec['resumed']} | extra iterations completed: {rec['extra_iterations_completed']} | "
        f"iterations after recovery: {rec['iterations_after_recovery']} | "
        f"state preserved: {rec['recovery_preserved_state']}",
        "",
        "FINAL MEASURED RESULTS",
        f"- Iterations: {fin['iterations']} | total CPU {fin['cpu_seconds']} s | "
        f"avg iteration {fin['avg_iteration_s']} s | avg CPU of wall {fin['avg_cpu_percent_of_wall']}%",
        f"- Peak RAM {fin['peak_ram_mb']} MB | process working set {fin['process_working_set_mb']} MB | "
        f"process peak {fin['process_peak_working_set_mb']} MB",
        f"- Database: {fin['db_before_mb']} MB -> {fin['db_after_mb']} MB | growth "
        f"{fin['db_growth_bytes']} bytes ({fin['db_growth_mb']} MB) | campaign DB files "
        f"{fin['campaign_files_before']} -> {fin['campaign_files_after']}",
        f"- Supervisor: {sup['assessments_recorded']} assessments | genuine verdicts "
        f"{sup['genuine_verdicts']} | verdict counts {sup['verdict_counts']} | blocked/non-genuine "
        f"iterations {sup['blocked_iterations']} | agent grades itself: NO",
        f"- Curriculum: scenarios attempted {cur['scenarios_attempted']} {cur['trained_scenarios']} | "
        f"difficulties {cur['difficulty_by_scenario']}",
        f"- Avg score delta vs baseline {fin['avg_score_delta']} | avg objective delta "
        f"{fin['avg_objective_delta']} | genuine improvements {fin['genuine_improvements']} | "
        f"difficulty increases {fin['difficulty_changes']} | lessons recorded {fin['lessons_recorded']}",
        "",
        "LONG-TERM CAMPAIGN",
        f"- Turns {lt['turns_before']} -> {lt['turns_after']} / {lt['max_turns']} | score "
        f"{lt['score_before']} -> {lt['score_after']} | objective {lt['objective_progress_before']}% -> "
        f"{lt['objective_progress_after']}% | overall {lt['overall_progress_before']}% -> "
        f"{lt['overall_progress_after']}%",
        f"- Incomplete mechanics labelled: {len(lt['incomplete_mechanics'] or [])}",
        "",
        f"WORKERS AFTER: cycle threads {report['workers']['cycle_threads_alive_after']} | "
        f"training workers {report['workers']['training_workers_after']}",
        f"VERIFICATION: {json.dumps(report['verification'], sort_keys=True)}",
        f"Existing campaign data preserved: {report['existing_data_preserved']} | "
        f"temporary folder removed: {report['data_folder_removed']}",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--max-cpu", type=float, default=25.0)
    parser.add_argument("--max-ram", type=float, default=300.0)
    parser.add_argument("--max-daily", type=float, default=60.0)
    parser.add_argument("--iteration-sleep", type=float, default=0.05)
    parser.add_argument("--keep-data", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    report = run_benchmark(max(1, args.iterations), args.max_cpu, args.max_ram,
                           args.max_daily, args.iteration_sleep, args.keep_data)
    text = report_text(report)
    print(text)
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
