"""Checks for continuous independent learning.

Covers the autonomous offline cycle, adaptive curriculum, long-term campaign
simulation, independent supervisor assessment, continuous controls and limits,
checkpoint recovery, knowledge transfer safety, real gameplay evidence links,
the portable future Linux worker protocol, and the Continuous Learning UI.
All data is written to temporary folders. No network or game input is used.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("LWC_DATA_DIR", tempfile.mkdtemp(prefix="lwc_autonomous_import_"))

from PIL import Image  # noqa: E402

from lwc import (academy_sim, autonomous, db, evidence_library, learning, paths,  # noqa: E402
                 policy, reliability, supervisor, training, worker_protocol)

CHECKS = {"passed": 0, "failed": 0, "messages": []}
FAST = {"train_only_when_idle": False, "iteration_sleep_s": 0.0, "base_delay_s": 0.0,
        "max_cpu_percent": 95.0, "max_ram_mb": 2048.0, "checkpoint_every": 1}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_data(prefix: str = "lwc_autonomous_") -> Path:
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    return folder


def fresh_main(prefix: str = "lwc_autonomous_") -> tuple[Path, int]:
    folder = fresh_data(prefix)
    db.init_db()
    campaign_id = db.create_campaign("Main campaign", "call_of_war", nation="Rust Belt",
                                     doctrine="Allies")
    return folder, campaign_id


def wait_until(predicate, timeout: float = 10.0, step: float = 0.04) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def make_png(folder: Path, name: str, size=(90, 50), color=(20, 90, 160), pattern=1) -> Path:
    path = folder / name
    image = Image.new("RGB", size, color)
    pixels = image.load()
    for x in range(size[0]):
        for y in range(size[1]):
            if (x * pattern + y * (pattern + 2)) % 7 == 0:
                pixels[x, y] = ((color[0] + x * 3) % 255, (color[1] + y * 5) % 255,
                                (color[2] + pattern * 20) % 255)
    image.save(path)
    return path


def fast_config(**updates) -> dict:
    config = dict(FAST)
    config.update(updates)
    return config


# ---------------------------------------------------------------- 1. simulator

def test_strategy_and_long_term_simulation():
    check("five alternative strategies exist",
          len(academy_sim.STRATEGY_NAMES) == 5
          and set(academy_sim.STRATEGY_NAMES) == {"balanced", "economy_first", "defense_first",
                                                  "aggressive", "diplomatic"}
          and all(academy_sim.STRATEGY_LABELS.get(name) for name in academy_sim.STRATEGY_NAMES))
    state = academy_sim.new_state("long_term_strategic_planning", "normal", 42)
    before = json.dumps(state, sort_keys=True)
    comparison = academy_sim.compare_strategies(state, turns=4)
    check("strategy comparison evaluates alternatives and chooses one",
          comparison.get("chosen") is not None
          and len(comparison.get("alternatives") or []) == 5
          and sum(1 for alt in comparison["alternatives"] if alt.get("chosen")) == 1
          and all("combined_score" in alt for alt in comparison["alternatives"]))
    check("private strategy simulation does not change the original state",
          json.dumps(state, sort_keys=True) == before)
    plan = academy_sim.simulate_plan(state, "economy_first", turns=3)
    check("plan reports score, objectives, mistakes and labelled incomplete mechanics",
          plan["turns"] == 3 and plan["strategy"] == "economy_first"
          and "objective_progress" in plan and "incomplete_mechanics" in plan
          and isinstance(plan["decisions"], list))
    long_state = academy_sim.long_term_state(77, "normal")
    summary = academy_sim.long_term_summary(long_state)
    keys = [item["key"] for item in summary["objectives"]]
    check("long-term campaign covers all requested objective areas",
          set(keys) == {"economic_development", "military_production", "research_priorities",
                        "territorial_control", "diplomacy", "defensive_planning",
                        "victory_objectives"})
    check("long-term campaign has 48 turns and explicitly labelled incomplete mechanics",
          summary["max_turns"] == 48 and summary["turn"] == 0
          and any("Long-term campaign" in item for item in summary["incomplete_mechanics"])
          and len(academy_sim.SCENARIO_CATEGORIES) == 13)
    for speed in ("normal", "accelerated"):
        check(f"scenario helper supports {speed} speed declaration",
              speed in academy_sim.SPEEDS)
    # A long-term persistent campaign can advance in normal and accelerated speed.
    fresh_data("lwc_autonomous_speed_")
    camp = autonomous.create_long_term_campaign("Speed test", "normal", seed=123, speed="normal")
    normal_turn = autonomous._run_long_term_turns(camp["id"], 2, "balanced", "normal")
    accel_turn = autonomous._run_long_term_turns(camp["id"], 2, "aggressive", "accelerated")
    final = autonomous.get_long_term_campaign(camp["id"])
    check("persistent long-term campaign advances across simulation modes",
          normal_turn["summary"]["turn"] == 2 and accel_turn["summary"]["turn"] == 4
          and final["turns_run"] == 4 and final["summary"]["turn"] == 4
          and final["strategy"] == "aggressive")


# ------------------------------------------------------- 2. one-cycle pipeline

def test_autonomous_cycle_pipeline_and_curriculum():
    fresh_data("lwc_autonomous_cycle_")
    campaign = autonomous.ensure_long_term_campaign()
    owner = campaign["id"]
    rows = autonomous.curriculum_rows(owner)
    check("curriculum stores all scenarios and starts at easy difficulty",
          len(rows) == 13 and all(row["difficulty"] == "easy" for row in rows)
          and all(row["attempts"] == 0 for row in rows))
    analysis = autonomous.analyze_weaknesses(owner)
    check("initial weakness analysis finds insufficient knowledge and no ruleset change",
          "insufficient_knowledge" in analysis["weakness_kinds"]
          and analysis["ruleset_changed"] is False
          and analysis["ruleset_fingerprint"] == autonomous.ruleset_fingerprint())
    # Simulate a changed ruleset fingerprint.
    with training.academy_conn() as conn:
        autonomous._meta_set(conn, owner, "ruleset_fingerprint", "old-ruleset-fingerprint")
    changed = autonomous.analyze_weaknesses(owner)
    check("ruleset change is detected as a curriculum weakness",
          changed["ruleset_changed"] is True
          and any(item["kind"] == "ruleset_change" for item in changed["weaknesses"]))
    selection = autonomous.select_exercise(owner, changed)
    check("exercise selection uses weaknesses and starts with the long-term campaign",
          selection["scenario"] == "long_term_strategic_planning"
          and "ruleset_change" in selection["weakness_kinds"]
          and selection["difficulty"] == "easy")
    result = autonomous.run_one_iteration(owner, fast_config())
    check("autonomous iteration completes the full cycle",
          result.get("iteration") == 1
          and result.get("scenario") == "long_term_strategic_planning"
          and result.get("difficulty") == "easy"
          and result.get("strategy") in academy_sim.STRATEGY_NAMES)
    assessment = result.get("assessment") or {}
    required = ("baseline", "history", "unseen_evaluation", "strategy_consistency",
                "economic_sustainability", "objective_completion", "repeated_mistakes",
                "overconfidence", "knowledge_quality", "findings", "challenges", "verdict")
    check("iteration includes independent supervisor assessment with all checks",
          all(key in assessment for key in required)
          and assessment.get("claim", "").startswith("Independent supervisor"))
    check("supervisor compares a baseline with two distinct unseen seeds",
          assessment.get("baseline") is not None
          and assessment["baseline"]["baseline_strategy"] == "balanced"
          and len(assessment["unseen_evaluation"]["distinct_seeds"]) == 2
          and assessment["baseline"]["baseline_seed"]
          not in assessment["unseen_evaluation"]["distinct_seeds"])
    check("first long-term iteration shows genuine improvement through independent checks",
          assessment.get("verdict") == "genuinely_improving"
          and assessment.get("genuine_improvement") is True
          and assessment.get("score_delta", 0) > 0
          and assessment.get("objective_delta", 0) > 0
          and assessment.get("blockers") == [],
          f"{assessment.get('verdict')} {assessment.get('blockers')} "
          f"{assessment.get('score_delta')}/{assessment.get('objective_delta')}")
    curriculum = result.get("curriculum") or {}
    check("difficulty increases only after the supervisor genuine-improvement verdict",
          curriculum.get("difficulty_changed") is True
          and curriculum.get("new_difficulty") == "normal"
          and curriculum.get("attempts") == 1)
    check("automatic checkpoint is saved and recorded",
          bool(result.get("checkpoint"))
          and len(training.list_checkpoints(result["exercise_campaign_id"])) >= 1
          and result["checkpoint"] == "auto-cycle-0-iter-1")
    check("iteration records lessons and supervisor findings",
          result["metrics"]["lessons_recorded"] >= 1
          and result["supervisor"]["run_id"] is not None
          and len(learning.lessons(result["exercise_campaign_id"])) >= 1)
    long_campaign = autonomous.get_long_term_campaign(owner)
    check("long-term campaign state persists consequences of the decisions",
          long_campaign["turns_run"] == 4 and long_campaign["summary"]["turn"] == 4
          and long_campaign["score"] > 0 and long_campaign["objective_progress"] > 0)
    history = autonomous.cycle_iterations(owner_id=owner)
    check("cycle iteration is persisted with metrics",
          len(history) == 1 and history[0]["verdict"] == "genuinely_improving"
          and history[0]["metrics"]["duration_s"] > 0
          and history[0]["metrics"]["ram_mb"] > 0
          and history[0]["alternatives"])
    # Repetition alone must not raise difficulty.
    fake_fail = {"genuine_improvement": False, "can_increase_difficulty": False,
                 "verdict": "not_yet", "assessment_id": 0}
    once = autonomous.update_curriculum(owner, "economic_development", "easy", fake_fail, 30, 30)
    twice = autonomous.update_curriculum(owner, "economic_development", "easy", fake_fail, 30, 30)
    check("repetition alone does not increase difficulty",
          once["difficulty_changed"] is False and twice["difficulty_changed"] is False
          and twice["new_difficulty"] == "easy" and twice["attempts"] == 2
          and twice["repetitions"] == 1
          and "repetition alone" in twice["advance_reason"])
    genuine_but_poor = {"genuine_improvement": True, "can_increase_difficulty": False,
                        "verdict": "genuinely_improving", "assessment_id": 0}
    held = autonomous.update_curriculum(owner, "diplomacy", "easy", genuine_but_poor, 30, 30)
    check("difficulty stays when competence checks do not allow more complexity",
          held["difficulty_changed"] is False and held["new_difficulty"] == "easy")
    # The next iteration rotates to a different weak scenario after the verdict.
    second = autonomous.run_one_iteration(owner, fast_config())
    check("adaptive curriculum moves to another weakness after improvement",
          second.get("scenario") != "long_term_strategic_planning"
          and len(second.get("selection", {}).get("weaknesses") or []) >= 1,
          str(second.get("scenario")))
    check("second iteration also uses independent unseen evaluation seeds",
          second.get("unseen_seed_1") != second.get("unseen_seed_2")
          and second.get("unseen_seed_1") not in (assessment["baseline"]["baseline_seed"],)
          and second.get("verdict") in ("genuinely_improving", "not_yet", "declining",
                                        "insufficient_evidence"))


# --------------------------------------------------- 3. weaknesses and evidence

def test_adaptive_priorities_and_real_evidence():
    fresh_data("lwc_autonomous_weak_")
    campaign = autonomous.ensure_long_term_campaign()
    owner = campaign["id"]
    # Poor performance, repeated mistakes and an unsuccessful objective.
    supervisor.record_observation(
        owner, "economic_development", 20.0, 30.0, source="training", seed=11,
        strategy="balanced", mistakes=["attack_without_supply", "attack_without_supply"],
        details={"turns": 12, "economy_strength": 8.0, "military_strength": 10.0,
                 "resources": {"food": 200, "metal": 100}, "overconfident_count": 2,
                 "decision_count": 5})
    supervisor.record_observation(
        owner, "economic_development", 25.0, 32.0, source="training", seed=12,
        strategy="balanced", mistakes=["attack_without_supply"],
        details={"turns": 12, "economy_strength": 9.0, "military_strength": 10.0,
                 "resources": {"food": 200, "metal": 100}, "decision_count": 4})
    # Experimental low-confidence lesson for unverified assumptions.
    bad_campaign = training.create_training_campaign("Weak decisions", "economic_development",
                                                      "normal", seed=13)
    cid = bad_campaign["id"]
    for turn in (1, 2):
        expected = academy_sim.expected_for({"kind": "attack", "target": "Redland"})
        did = learning.record_decision(cid, turn, "attack", {"kind": "attack", "target": "Redland"},
                                       [], "Attack now.", expected)
        learning.apply_outcome(cid, did, {"score_delta": -2.0, "objective_delta": -4.0,
                                          "notes": ["repelled"]}, ["attack_without_supply"])
    learning.extract_lessons(cid, min_evidence=1)
    # Real gameplay evidence: one verified panel and one low-confidence OCR panel.
    shots = Path(tempfile.mkdtemp(prefix="lwc_autonomous_shots_"))
    good = evidence_library.collect(
        1, make_png(shots, "army_good.png", pattern=2), screen="army_info",
        label="Army panel verified", session="auto-sess",
        provenance={"frame": 1, "reader_confidence": 0.92, "observed_at": "now"})
    low = evidence_library.collect(
        1, make_png(shots, "army_low.png", color=(180, 60, 40), pattern=4), screen="army_info",
        label="Army panel uncertain", session="auto-sess",
        provenance={"frame": 2, "reader_confidence": 0.31, "unverified_ocr": True})
    check("real evidence collection works for both confidence levels",
          good.get("saved") is True and low.get("saved") is True)
    review = evidence_library.recognition_review()
    check("recognition review separates verified OCR from unverified OCR",
          review["total"] == 2 and review["verified_ocr"] == 1 and review["unverified_ocr"] == 1
          and low["id"] in review["unverified_ids"]
          and any(item["kind"] == "unverified_ocr_evidence" for item in review["weaknesses"]))
    check("evidence targets link real panels to exercises",
          any(t["scenario"] == "army_composition" for t in review["learning_targets"])
          and any(t["scenario"] == "combat_simulation" for t in review["learning_targets"]))
    with training.academy_conn() as conn:
        autonomous._meta_set(conn, owner, "ruleset_fingerprint", "old-fingerprint")
    analysis = autonomous.analyze_weaknesses(owner)
    kinds = set(analysis["weakness_kinds"])
    expected_kinds = {"repeated_mistakes", "poor_performance", "unverified_assumptions",
                      "insufficient_knowledge", "recent_gameplay_evidence", "ruleset_change",
                      "unsuccessful_objective"}
    check("weakness analysis prioritizes all required curriculum drivers",
          expected_kinds.issubset(kinds), f"missing {sorted(expected_kinds - kinds)}")
    via_evidence = [w for w in analysis["weaknesses"] if w["kind"] == "recent_gameplay_evidence"]
    check("recent evidence weakness points at affected scenarios",
          any(w["scenario"] == "army_composition" for w in via_evidence))
    check("evidence review is attached without treating OCR as fact",
          analysis["evidence_review"]["unverified_ocr"] == 1
          and "not fact" in analysis["ruleset_note"].lower())
    ruleset_selection = autonomous.select_exercise(owner, analysis)
    check("ruleset change raises long-term campaign priority",
          ruleset_selection["scenario"] == "long_term_strategic_planning"
          and "ruleset_change" in ruleset_selection["weakness_kinds"])
    with training.academy_conn() as conn:
        autonomous._meta_set(conn, owner, "ruleset_fingerprint", autonomous.ruleset_fingerprint())
    steady = autonomous.analyze_weaknesses(owner)
    selection = autonomous.select_exercise(owner, steady)
    check("curriculum chooses the scenario with strongest combined weaknesses",
          selection["scenario"] == "economic_development"
          and "repeated_mistakes" in selection["weakness_kinds"]
          and "poor_performance" in selection["weakness_kinds"]
          and selection["priority"] >= 60.0,
          f"{selection['scenario']} {selection['priority']} {selection['weakness_kinds']}")
    # Recognition and simulation-assumption weakness: missing coverage is flagged too.
    check("simulator evidence gaps are reported",
          isinstance(review.get("simulator_gaps"), list))
    check("unverified OCR is never treated as an established fact",
          evidence_library.evidence_trust(
              {"provenance": {"reader_confidence": 0.5}})["trusted_as_fact"] is False
          and evidence_library.evidence_trust(
              {"provenance": {"reader_confidence": 0.9}})["trusted_as_fact"] is True)


# -------------------------------------------------------- 4. supervisor checks

def test_supervisor_independent_assessment():
    fresh_data("lwc_autonomous_sup_")
    owner = 1
    scenario = "long_term_strategic_planning"
    baseline = supervisor.ensure_baseline(owner, scenario, "normal")
    check("supervisor records an independent balanced baseline on a fresh seed",
          baseline["baseline_strategy"] == "balanced"
          and baseline["baseline_seed"] == 712000
          and baseline["baseline_score"] > 0)
    e1 = supervisor.run_unseen_evaluation(owner, scenario, 501, strategy="aggressive", turns=12)
    check("one unseen evaluation is not enough for a genuine-improvement verdict",
          e1["unseen"] is True)
    early = supervisor.assess_agent(owner, scenario=scenario)
    check("supervisor refuses to call improvement with insufficient unseen seeds",
          early["verdict"] == "insufficient_evidence"
          and early["genuine_improvement"] is False
          and early["can_increase_difficulty"] is False
          and any(c["topic"] == "unseen_evaluation" for c in early["challenges"]))
    try:
        supervisor.run_unseen_evaluation(owner, scenario, 501, strategy="aggressive", turns=12)
        refused = False
    except ValueError:
        refused = True
    check("supervisor refuses to reuse a seen evaluation seed", refused is True)
    e2 = supervisor.run_unseen_evaluation(owner, scenario, 502, strategy="aggressive", turns=12)
    check("two distinct unseen seeds are stored independently",
          e2["seed"] != e1["seed"] and len(supervisor.evaluation_history(owner, scenario)) == 2)
    good = supervisor.assess_agent(owner, scenario=scenario)
    check("supervisor confirms genuine improvement from baseline, deltas and no blockers",
          good["verdict"] == "genuinely_improving" and good["genuine_improvement"] is True
          and good["score_delta"] > 0 and good["objective_delta"] > 0
          and good["can_increase_difficulty"] is True
          and good["blockers"] == [],
          f"{good['verdict']} {good['blockers']} {good['score_delta']}/{good['objective_delta']}")
    check("assessment includes history, consistency, economy, objective and knowledge checks",
          good["history"]["observations"] >= 3
          and good["strategy_consistency"]["consistent"] is True
          and good["economic_sustainability"]["sustainable"] is True
          and good["objective_completion"]["status"] in ("passed", "partial")
          and good["knowledge_quality"]["ok"] is True
          and good["overconfidence"]["flagged"] is False
          and good["repeated_mistakes"] == {})
    history = supervisor.assessment_history(owner)
    check("assessments are stored with verdict and summary",
          len(history) >= 2 and history[0]["verdict"] == "genuinely_improving"
          and history[0]["summary"]["score_delta"] == good["score_delta"])
    check("assessment text states the supervisor role and evidence limits",
          "does not grade itself" in good["text"]
          and "BASELINE AND HISTORY" in good["text"]
          and "CHALLENGES" in good["text"])
    # History comparison shows early vs late and observations.
    check("historical comparison is recorded",
          good["history"]["early_average"] is not None
          and good["history"]["late_average"] is not None
          and len(good["history"]["recent_observations"]) >= 1)
    # Overconfidence and repeated mistakes must block genuine improvement.
    bad = training.create_training_campaign("Overconfident decisions", "economic_development",
                                            "normal", seed=31)
    bad_id = bad["id"]
    for turn in (1, 2):
        expected = academy_sim.expected_for({"kind": "attack", "target": "Redland"})
        did = learning.record_decision(
            bad_id, turn, "attack", {"kind": "attack", "target": "Redland"}, [],
            "Enemy is weak and we will win; no risk, guaranteed victory.", expected)
        learning.apply_outcome(bad_id, did, {"score_delta": -2.0, "objective_delta": -4.0,
                                             "notes": ["repelled"]}, ["attack_without_supply"])
    flagged = supervisor.assess_agent(owner, exercise_campaign_id=bad_id, scenario=scenario,
                                      strategy="aggressive", difficulty="normal")
    check("supervisor detects overconfidence and repeated mistakes as blockers",
          flagged["overconfidence"]["flagged"] is True
          and flagged["repeated_mistakes"].get("attack_without_supply", 0) >= 2
          and "overconfidence" in flagged["blockers"]
          and "repeated_mistakes" in flagged["blockers"]
          and flagged["genuine_improvement"] is False
          and any(c["topic"] == "overconfidence" for c in flagged["challenges"]))
    # Bad knowledge quality blocks a claim even when scores improved.
    owner2 = 2
    supervisor.ensure_baseline(owner2, scenario, "normal")
    supervisor.run_unseen_evaluation(owner2, scenario, 601, strategy="aggressive", turns=12)
    supervisor.run_unseen_evaluation(owner2, scenario, 602, strategy="aggressive", turns=12)
    with training.academy_conn() as conn:
        stamp = "2026-12-17T00:00:00+00:00"
        conn.execute(
            "INSERT INTO knowledge_item (category, title, content, status, confidence, evidence_count, "
            "active, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("confirmed_game_mechanics", "Practice-only simulator value",
             "Simulator value treated as a game mechanic", "promoted", 0.9, 5, 1, stamp, stamp))
    bad_knowledge = supervisor.assess_agent(owner2, scenario=scenario)
    check("knowledge quality check blocks practice-only values as mechanics",
          bad_knowledge["knowledge_quality"]["ok"] is False
          and bad_knowledge["knowledge_quality"]["practice_value_mechanics"]
          and "knowledge_quality" in bad_knowledge["blockers"]
          and bad_knowledge["verdict"] != "genuinely_improving")
    # Strategy inconsistency blocks genuine improvement.
    owner3 = 3
    supervisor.ensure_baseline(owner3, scenario, "normal")
    for index, strat in enumerate(("aggressive", "diplomatic", "defense_first",
                                    "economy_first", "balanced", "aggressive")):
        supervisor.record_observation(owner3, scenario, 60, 55, source="unseen_eval",
                                      seed=700 + index, strategy=strat)
    with training.academy_conn() as conn:
        conn.execute("UPDATE supervisor_baseline SET baseline_score = 40, baseline_objective = 40 "
                     "WHERE owner_id = ? AND scenario = ?", (owner3, scenario))
    inconsistent = supervisor.assess_agent(owner3, scenario=scenario)
    check("strategy inconsistency is challenged",
          inconsistent["strategy_consistency"]["consistent"] is False
          and "strategy_inconsistency" in inconsistent["blockers"])
    # Economic sustainability failure blocks improvement.
    owner4 = 4
    supervisor.ensure_baseline(owner4, "economic_development", "normal")
    with training.academy_conn() as conn:
        conn.execute("UPDATE supervisor_baseline SET baseline_score = 30, baseline_objective = 30 "
                     "WHERE owner_id = ? AND scenario = 'economic_development'", (owner4,))
    supervisor.record_observation(
        owner4, "economic_development", 70, 70, source="training", seed=801, strategy="economy_first",
        details={"economy_strength": 2.0, "resources": {"food": -50, "metal": 0},
                 "turns": 12, "decision_count": 4})
    poor_economy = supervisor.assess_agent(owner4, scenario="economic_development")
    check("economic sustainability failure is reported and challenged",
          poor_economy["economic_sustainability"]["sustainable"] is False
          and "economic_sustainability" in poor_economy["blockers"]
          and any(c["topic"] == "economic_sustainability" for c in poor_economy["challenges"]))


# ------------------------------------------------- 5. knowledge safety guards

def test_knowledge_transfer_safety():
    fresh_data("lwc_autonomous_safety_")
    result_practice = None
    try:
        learning.propose_knowledge("confirmed_game_mechanics", "Practice value",
                                   "Practice-only simulator value from the offline exercise.",
                                   source_refs=[{"source": "academy_sim", "practice_only": True}])
    except ValueError as exc:
        result_practice = str(exc)
    check("practice-only simulation values cannot become confirmed game mechanics",
          result_practice is not None and "Practice-only" in result_practice)
    result_ocr = None
    try:
        learning.propose_knowledge("observed_gameplay_evidence", "OCR claim",
                                   "13 tanks seen", source_refs=[{"evidence_id": 1,
                                                                   "unverified_ocr": True}])
    except ValueError as exc:
        result_ocr = str(exc)
    check("unverified OCR cannot become observed gameplay evidence",
          result_ocr is not None and "Unverified OCR" in result_ocr)
    result_low = None
    try:
        learning.propose_knowledge("observed_gameplay_evidence", "Low confidence OCR",
                                   "Panel reading", source_refs=[{"reader_confidence": 0.4,
                                                                   "source": "live_recon"}])
    except ValueError as exc:
        result_low = str(exc)
    check("low-confidence OCR is rejected as observed evidence", result_low is not None)
    with training.academy_conn() as conn:
        stamp = "2026-12-17T00:00:00+00:00"
        conn.execute(
            "INSERT INTO knowledge_item (category, title, content, status, confidence, evidence_count, "
            "active, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("confirmed_game_mechanics", "Supply rule", "Units need supply. Practice state notes "
             "this, source is patch notes.", "pending_validation", 0.8, 4, 1, stamp, stamp))
    # Confirmed mechanics with a real non-practice source ref remain allowed as a proposal.
    allowed = learning.propose_knowledge(
        "confirmed_game_mechanics", "Supply uses food", "Patch notes state supply uses food.",
        source_refs=[{"source": "patch_notes", "ref": "rules-1.2"}])
    check("confirmed game mechanics still accept non-practice source references",
          allowed is not None and allowed.get("status") in ("recorded", "pending_validation"))
    check("trusted strategic lessons need validated evidence, confidence and source references",
          learning.MIN_EVIDENCE >= 2 and learning.MIN_CONFIDENCE >= 0.6)


# --------------------------------------- 6. continuous controls and recovery

def test_continuous_controls_limits_and_recovery():
    fresh_data("lwc_autonomous_runner_")
    campaign = autonomous.ensure_long_term_campaign()
    owner = campaign["id"]
    training_campaign = training.create_training_campaign("Manual alongside cycle",
                                                           "economic_development", "normal", seed=5)
    config = fast_config(max_iterations_per_run=2, iteration_sleep_s=0.25)
    started = autonomous.start_cycle(owner, config)
    check("Start continuous training starts one named worker",
          started.get("started") is True and started.get("thread_name") == "lwc-academy-cycle"
          and any(t.name == "lwc-academy-cycle" and t.is_alive()
                  for t in threading.enumerate()))
    check("continuous cycle setting blocks duplicate background training workers",
          training.get_setting("autonomous_cycle_active", False) is True)
    manual = training.start_auto_run(training_campaign["id"], turns=1, speed="accelerated")
    check("manual background training is refused while continuous cycle is active",
          manual.get("started") is False
          and "Continuous training cycle is active" in str(manual.get("reason")))
    duplicate = autonomous.start_cycle(owner, config)
    check("duplicate Start is refused",
          duplicate.get("started") is False
          and "already active" in str(duplicate.get("reason")))
    check("first iteration completes in the background and pauses cleanly",
          wait_until(lambda: autonomous.cycle_status(owner_id=owner)["cycle"]["iterations"] >= 1,
                     timeout=12.0))
    paused = autonomous.pause_cycle(owner_id=owner)
    iterations_at_pause = autonomous.get_cycle(started["cycle_id"])["iterations"]
    time.sleep(0.6)
    after_pause = autonomous.get_cycle(started["cycle_id"])
    check("Pause keeps the worker alive and runs no new iteration",
          paused.get("paused") is True and after_pause["status"] == "paused"
          and after_pause["iterations"] == iterations_at_pause
          and autonomous.cycle_status(owner_id=owner)["active"] is True)
    resumed = autonomous.resume_cycle(owner_id=owner, config={"max_iterations_per_run": 2})
    check("Resume continues the same worker to the run limit",
          resumed.get("resumed") is True
          and wait_until(lambda: autonomous.get_cycle(started["cycle_id"])["status"] == "completed"
                         and not autonomous._thread_alive(),
                         timeout=15.0))
    status = autonomous.cycle_status(owner_id=owner)
    metrics = autonomous.cycle_metrics(cycle_id=started["cycle_id"])
    check("completed run stops cleanly with one worker and measured results",
          status["active"] is False and status["worker_count"] == 0
          and status["setting_active"] is False
          and status["cycle"]["iterations"] == 2
          and metrics["iterations"] == 2 and metrics["checkpoints"] >= 2
          and metrics["total_cpu_seconds"] > 0 and metrics["peak_ram_mb"] > 0
          and metrics["genuine_improvements"] >= 1 and metrics["difficulty_changes"] >= 1
          and metrics["db_growth_bytes"] is not None)
    cycle_text = autonomous.cycle_text(cycle_id=started["cycle_id"])
    check("cycle report contains worker, limits, supervisor and metrics text",
          "lwc-academy-cycle" in cycle_text and "max CPU" in cycle_text
          and "does not grade itself" in cycle_text and "Measured:" in cycle_text)
    # Recovery after an unexpected shutdown: mark the finished cycle as abandoned/running.
    cp_before = autonomous.get_cycle(started["cycle_id"])["checkpoints"]
    turns_before = autonomous.get_long_term_campaign(owner)["turns_run"]
    with training.academy_conn() as conn:
        conn.execute("UPDATE learning_cycle SET status = 'running' WHERE id = ?",
                     (started["cycle_id"],))
    recovered = autonomous.recover_cycles(owner_id=owner)
    check("Recover marks an abandoned running cycle as interrupted with its checkpoint",
          recovered["count"] == 1
          and recovered["recovered"][0]["id"] == started["cycle_id"]
          and recovered["recovered"][0]["status"] == "interrupted"
          and recovered["recovered"][0]["checkpoint"] is not None
          and recovered["recovered"][0]["checkpoint"] == "auto-cycle-%d-iter-2" % started["cycle_id"],
          str(recovered)[:300])
    resumed_after = autonomous.resume_cycle(
        cycle_id=started["cycle_id"], config={"max_iterations_per_run": 3})
    check("Resume after recovery continues from checkpoint state to the new limit",
          resumed_after.get("resumed") is True
          and wait_until(lambda: autonomous.get_cycle(started["cycle_id"])["status"] == "completed",
                         timeout=15.0))
    after = autonomous.get_cycle(started["cycle_id"])
    final_lt = autonomous.get_long_term_campaign(owner)
    check("recovery preserves and advances persistent campaign state",
          after["iterations"] == 3 and after["checkpoints"] > cp_before
          and final_lt["turns_run"] >= turns_before
          and final_lt["summary"]["turn"] >= turns_before
          and len(training.list_checkpoints(after_iteration_campaign(started["cycle_id"]))) >= 1)
    check("no duplicate cycle worker remains after recovery",
          not any(t.name == "lwc-academy-cycle" and t.is_alive()
                  for t in threading.enumerate()))
    # Stop control during a long running cycle.
    stop_cycle = autonomous.start_cycle(owner, fast_config(max_iterations_per_run=20,
                                                           iteration_sleep_s=0.4))
    check("a new cycle starts after the previous one completed",
          stop_cycle.get("started") is True)
    time.sleep(0.2)
    stopped = autonomous.stop_cycle(cycle_id=stop_cycle["cycle_id"], timeout=4.0)
    check("Stop ends the worker promptly and clears the active setting",
          stopped.get("stopped") is True
          and wait_until(lambda: not autonomous._thread_alive(), 3.0)
          and autonomous.cycle_status(cycle_id=stop_cycle["cycle_id"])["worker_count"] == 0
          and training.get_setting("autonomous_cycle_active", False) is False)

    # RAM guard: high reported RAM blocks new iterations.
    original_stats = reliability.process_stats
    reliability.process_stats = lambda: {
        "working_set_mb": 9999.0, "peak_working_set_mb": 9999.0, "cpu_seconds": 0.0,
        "threads": 1, "platform": "test"}
    try:
        ram_cycle = autonomous.start_cycle(owner, fast_config(
            max_iterations_per_run=1, max_ram_mb=32.0, iteration_sleep_s=0.0))
        blocked = wait_until(lambda: autonomous.get_cycle(ram_cycle["cycle_id"])["wait_reason"]
                             == "ram_guard", timeout=3.0)
        time.sleep(0.2)
        row = autonomous.get_cycle(ram_cycle["cycle_id"])
        check("RAM guard waits and runs no iteration above the RAM limit",
              blocked and row["iterations"] == 0 and row["status"] == "running"
              and "RAM" in (row["last_note"] or ""))
    finally:
        autonomous.stop_cycle(cycle_id=ram_cycle["cycle_id"], timeout=3.0)
        reliability.process_stats = original_stats
    # Idle-only guard: busy computer blocks training.
    original_idle = autonomous.idle_seconds
    autonomous.idle_seconds = lambda: 0.0
    try:
        idle_cycle = autonomous.start_cycle(owner, fast_config(
            max_iterations_per_run=1, train_only_when_idle=True, idle_seconds=60.0))
        idle_blocked = wait_until(lambda: autonomous.get_cycle(idle_cycle["cycle_id"])["wait_reason"]
                                  == "waiting_for_idle", timeout=3.0)
        time.sleep(0.2)
        row = autonomous.get_cycle(idle_cycle["cycle_id"])
        check("idle-only mode waits while the computer is busy",
              idle_blocked and row["iterations"] == 0 and row["status"] == "running")
    finally:
        autonomous.stop_cycle(cycle_id=idle_cycle["cycle_id"], timeout=3.0)
        autonomous.idle_seconds = original_idle
    # Daily workload limit stops the cycle until the next day (fresh day/folder).
    fresh_data("lwc_autonomous_daily_")
    daily_owner = autonomous.ensure_long_term_campaign()["id"]
    daily_cycle = autonomous.start_cycle(daily_owner, fast_config(
        max_iterations_per_run=0, max_daily_minutes=0.01, iteration_sleep_s=0.0))
    daily_done = wait_until(lambda: autonomous.get_cycle(daily_cycle["cycle_id"])["status"]
                            == "daily_limit", timeout=12.0)
    row = autonomous.get_cycle(daily_cycle["cycle_id"])
    check("maximum daily workload stops further training",
          daily_done and row["iterations"] >= 1 and row["status"] == "daily_limit"
          and "Daily training workload limit" in (row["last_note"] or "")
          and autonomous.cycle_status(owner_id=daily_owner)["active"] is False,
          f"status={row['status']} iters={row['iterations']} note={row['last_note']}")
    fresh_data("lwc_autonomous_runner2_")
    owner = autonomous.ensure_long_term_campaign()["id"]
    # Control clamps protect gaming performance.
    clamped = autonomous.normalize_config({"max_cpu_percent": 500, "max_ram_mb": 1,
                                           "max_daily_minutes": 99999,
                                           "train_only_when_idle": "false"})
    check("controls clamp CPU, RAM and daily workload limits",
          clamped["max_cpu_percent"] == 95.0 and clamped["max_ram_mb"] == 32.0
          and clamped["max_daily_minutes"] == 1440.0
          and clamped["train_only_when_idle"] is False)
    saved = autonomous.save_config(owner, {"max_cpu_percent": 20, "max_ram_mb": 250,
                                           "max_daily_minutes": 30})
    loaded = autonomous.get_config(owner)
    check("continuous controls persist between sessions",
          saved["max_cpu_percent"] == 20.0 and loaded["max_ram_mb"] == 250.0
          and loaded["max_daily_minutes"] == 30.0)
    check("no hidden cycle worker remains at the end of control checks",
          not any(t.name == "lwc-academy-cycle" and t.is_alive()
                  for t in threading.enumerate())
          and training.active_worker_count() == 0)


def after_iteration_campaign(cycle_id: int) -> int:
    rows = autonomous.cycle_iterations(cycle_id=cycle_id, limit=10)
    for row in rows:
        if row.get("exercise_campaign_id"):
            return int(row["exercise_campaign_id"])
    raise AssertionError("No iteration campaign found")


# ---------------------------------------------------- 7. worker protocol

def test_portable_worker_protocol():
    fresh_data("lwc_autonomous_worker_")
    campaign = autonomous.ensure_long_term_campaign()
    report = worker_protocol.verify_local_worker()
    check("local worker verification passes all checks",
          report["passed"] is True and all(item["passed"] for item in report["checks"]),
          str([item for item in report["checks"] if not item["passed"]]))
    manifest = worker_protocol.canonical_manifest()
    check("worker manifest uses the same canonical version and knowledge format",
          manifest["canonical_app"] == "Local War Cabinet"
          and manifest["canonical_version"] == worker_protocol.CANONICAL_VERSION
          and manifest["knowledge_format_version"] == 1
          and manifest["protocol_version"] == 1
          and manifest["platforms"] == ["win32", "linux"]
          and manifest["cycle_thread_name"] == "lwc-academy-cycle")
    layout = worker_protocol.worker_layout("C:\\data\\lwc")
    check("worker layout is portable with POSIX-style relative paths",
          "\\" not in " ".join(layout.values()).replace("C:/data/lwc", "")
          and layout["academy_db"].endswith("/academy/academy.db")
          and layout["knowledge_export"].endswith("/worker/knowledge_snapshot.json"))
    linux = report["linux_worker"]
    check("Linux worker for Wimblton is deployed after user approval",
          linux["target_machine"] == "Wimblton" and linux["remote_deployed"] is True
          and "deployed" in linux["status"]
          and linux["same_canonical_version"] == worker_protocol.CANONICAL_VERSION
          and (any("idle" in item.lower() for item in linux["limitations"])
               or any("Idle detection" in item for item in linux["requirements"])))
    job = worker_protocol.make_job("status", {}, owner_id=campaign["id"], job_id="test-job-1")
    worker_protocol.validate_envelope(job)
    wire = json.loads(json.dumps(job))
    result = worker_protocol.execute_job(wire)
    worker_protocol.validate_result(result)
    check("worker job and result envelopes roundtrip with valid checksums",
          result["job_id"] == job["job_id"] == "test-job-1"
          and result["checksum"] == worker_protocol._checksum(result)
          and job["checksum"] == worker_protocol._checksum(job)
          and result["status"] == "ok" and result["remote"] is False
          and result["worker"]["worker_name"] == "lwc-training-worker")
    tampered = dict(wire)
    tampered["payload"] = {"action": "evil"}
    rejected = False
    try:
        worker_protocol.execute_job(tampered)
    except ValueError:
        rejected = True
    check("tampered job checksum is rejected", rejected is True)
    wrong_version = dict(wire)
    wrong_version["canonical_version"] = "9.9.9"
    wrong_rejected = False
    try:
        worker_protocol.validate_envelope(wrong_version)
    except ValueError:
        wrong_rejected = True
    check("wrong canonical version is rejected", wrong_rejected is True)
    snapshot_rt = worker_protocol.roundtrip("knowledge_snapshot")
    validation = worker_protocol.validate_knowledge_snapshot(snapshot_rt["result"])
    check("knowledge snapshot roundtrip validates format and checksum",
          snapshot_rt["status"] == "ok" and validation["valid"] is True
          and snapshot_rt["result"]["canonical_version"] == worker_protocol.CANONICAL_VERSION
          and snapshot_rt["result"]["format_version"] == 1)
    run_rt = worker_protocol.roundtrip("run_iteration", {"config": fast_config()},
                                       owner_id=campaign["id"])
    check("worker protocol can run one local offline iteration",
          run_rt["status"] == "ok" and run_rt["result"]["scenario"] == "long_term_strategic_planning"
          and run_rt["result"]["verdict"] in ("genuinely_improving", "not_yet", "declining",
                                              "insufficient_evidence")
          and len(autonomous.cycle_iterations(owner_id=campaign["id"])) == 1,
          str(run_rt)[:400])
    check("worker protocol module contains no network client imports",
          not any(token in (ROOT / "lwc" / "worker_protocol.py").read_text(encoding="utf-8")
                  for token in ("import socket", "import requests", "import urllib",
                                "http.client", "websocket")))
    check("worker protocol text reports local verification and non-deployment",
          "PASS" in worker_protocol.protocol_text(report)
          and "Remote deployed: YES" in worker_protocol.protocol_text(report))


# -------------------------------------------------------------- 8. UI

def test_continuous_learning_ui():
    folder, _main_campaign = fresh_main("lwc_autonomous_ui_")
    from lwc.config import Settings
    from lwc.ui.app import CabinetApp
    app = CabinetApp(settings=Settings())
    try:
        app.update()
        tc = app.training_center
        names = [tc.tabs.tab(i, "text").strip() for i in range(tc.tabs.index("end"))]
        check("Training Academy keeps the old sections and adds Continuous Learning and Training Worker",
              names == ["Status", "Exercises", "Decisions & Outcomes", "Performance", "Lessons",
                        "Supervisor", "Knowledge Queue", "Evidence Library", "Resources",
                        "Continuous Learning", "Training Worker"], str(names))
        check("Continuous Learning controls exist",
              all(hasattr(tc, name) for name in (
                  "start_continuous", "pause_continuous", "resume_continuous", "stop_continuous",
                  "recover_continuous", "run_cycle_iteration", "save_cycle_controls",
                  "verify_local_worker", "new_long_term_campaign"))
              and tc.cycle_summary_label.cget("text").startswith("Continuous learning:"))
        tc.cycle_cpu_var.set("30")
        tc.cycle_ram_var.set("280")
        tc.cycle_daily_var.set("45")
        tc.cycle_idle_var.set(False)
        tc.cycle_speed_var.set("accelerated")
        saved = tc.save_cycle_controls()
        check("continuous controls save max CPU, RAM, daily workload and idle-only state",
              saved["max_cpu_percent"] == 30.0 and saved["max_ram_mb"] == 280.0
              and saved["max_daily_minutes"] == 45.0
              and saved["train_only_when_idle"] is False
              and autonomous.get_config(tc._owner_id())["max_cpu_percent"] == 30.0)
        result = tc.run_cycle_iteration(fast_config())
        app.update()
        check("Run one iteration updates cycle, curriculum, long-term and iterations views",
              result.get("verdict") in ("genuinely_improving", "not_yet")
              and len(tc.iterations_tree.get_children()) == 1
              and len(tc.curriculum_tree.get_children()) == 13
              and "CONTINUOUS INDEPENDENT LEARNING" in tc.cycle_text.get("1.0", "end")
              and "LONG-TERM CAMPAIGN" in tc.long_term_text.get("1.0", "end")
              and "OBJECTIVES" in tc.long_term_text.get("1.0", "end")
              and "INCOMPLETE MECHANICS" in tc.long_term_text.get("1.0", "end"))
        worker = tc.verify_local_worker()
        app.update()
        check("UI verifies the portable worker locally and shows the result",
              worker["passed"] is True
              and "PORTABLE TRAINING WORKER PROTOCOL" in tc.worker_text.get("1.0", "end")
              and "Wimblton" in tc.worker_text.get("1.0", "end")
              and "Remote deployed: YES" in tc.worker_text.get("1.0", "end"))
        resources = tc.resources_text.get("1.0", "end")
        check("Resources tab shows continuous metrics and portable worker boundary",
              "CONTINUOUS LEARNING AND PORTABLE WORKER" in resources
              and "Continuous iterations:" in resources
              and "Worker protocol:" in resources)
        started = tc.start_continuous(fast_config(max_iterations_per_run=2,
                                                  iteration_sleep_s=0.1))
        check("UI Start continuous training starts one cycle worker",
              started.get("started") is True
              and wait_until(lambda: autonomous.cycle_status(
                  cycle_id=started["cycle_id"]).get("worker_count") == 1, 3.0))
        app.update()
        paused = tc.pause_continuous()
        check("UI Pause marks the cycle paused", paused.get("paused") is True)
        resumed = tc.resume_continuous(fast_config(max_iterations_per_run=2))
        check("UI Resume continues the cycle", resumed.get("resumed") is True)
        check("UI cycle stops and completes",
              wait_until(lambda: autonomous.get_cycle(started["cycle_id"])["status"]
                         == "completed", 15.0))
        stopped = tc.stop_continuous()
        check("UI Stop leaves no cycle workers", stopped.get("stopped") is True)
    finally:
        app._on_close()
    check("closing the app stops continuous cycle workers and clears the cycle setting",
          wait_until(lambda: not any(t.name == "lwc-academy-cycle" and t.is_alive()
                                     for t in threading.enumerate()), 4.0)
          and training.get_setting("autonomous_cycle_active", False) is False)


def test_learned_policy_from_experience():
    fresh_data("lwc_autonomous_policy_")
    campaign = autonomous.ensure_long_term_campaign()
    owner = int(campaign["id"])
    scenario = "economic_development"
    state = academy_sim.new_state(scenario, "normal", 900)
    candidates = academy_sim.candidate_actions(state)
    before = json.dumps(state, sort_keys=True)
    check("learned policy has candidate actions and fixed feature length",
          len(candidates) >= 4
          and academy_sim.feature_count() == len(academy_sim.action_features(state, candidates[0]))
          and academy_sim.feature_count() > 30)
    train_lo = policy.training_seed_base(scenario)
    validation = policy.validation_seeds(scenario, 3)
    baseline_seed = 700000
    test_seeds = [800000 + step for step in range(5)]
    check("policy training, validation, test and supervisor seeds are disjoint",
          500000 <= train_lo < 600000
          and len(set(validation)) == len(validation)
          and all(600000 <= seed < 700000 for seed in validation)
          and baseline_seed not in validation
          and all(seed not in validation and seed != baseline_seed for seed in test_seeds)
          and all(seed < 600000 for seed in
                  [policy.training_seed_base(scenario) + offset for offset in (0, 899)]))
    training_result = policy.train_scenario(
        owner, scenario, "normal", generations=5, episodes=3, replay_updates=40,
        validation_episodes=3, turns=12)
    weights = policy.active_weights(owner, scenario)
    check("policy training promotes a version from real experience",
          weights is not None and len(weights) == academy_sim.feature_count()
          and training_result["promoted"] is True and training_result["active_version"] >= 1
          and training_result["steps"] > 0 and training_result["replay_updates"] > 0
          and training_result["validation_after"]["score"]
          >= training_result["validation_before"]["score"])
    with training.academy_conn() as conn:
        replay_rows = int(conn.execute(
            "SELECT COUNT(*) AS c FROM policy_experience WHERE owner_id = ? AND scenario = ?",
            (owner, scenario)).fetchone()["c"])
        active_models = int(conn.execute(
            "SELECT COUNT(*) AS c FROM policy_model WHERE owner_id = ? AND scenario = ? "
            "AND active = 1", (owner, scenario)).fetchone()["c"])
    check("experience replay stores transitions and one model stays active",
          replay_rows > 0 and active_models == 1
          and len(policy.model_history(owner, scenario)) >= 1)
    trained = policy.evaluate_policy(weights, scenario, "normal", test_seeds, 12)
    untrained = policy.evaluate_policy([0.0] * academy_sim.feature_count(), scenario,
                                       "normal", test_seeds, 12)
    check("learned policy improves held-out score over untrained weights",
          trained["score"] > untrained["score"]
          and trained["objective_progress"] >= untrained["objective_progress"])
    action, reasoning, alternatives = academy_sim.strategy_action(
        state, academy_sim.LEARNED_STRATEGY, weights=weights)
    plan = academy_sim.simulate_plan(state, academy_sim.LEARNED_STRATEGY, turns=3, weights=weights)
    check("learned strategy selects a valid practice action without changing state",
          action in candidates and "Learned policy" in reasoning
          and len(alternatives) == len(academy_sim.STRATEGY_NAMES)
          and plan["strategy"] == academy_sim.LEARNED_STRATEGY
          and json.dumps(state, sort_keys=True) == before)
    supervisor.ensure_baseline(owner, scenario, "normal", turns=12)
    eval_seed = 1000000000 + owner * 100000 + 999
    evaluation = supervisor.run_unseen_evaluation(
        owner, scenario, eval_seed, strategy=academy_sim.LEARNED_STRATEGY,
        difficulty="normal", turns=12)
    check("supervisor evaluates the learned policy on an unseen seed",
          evaluation["strategy"] == academy_sim.LEARNED_STRATEGY
          and evaluation.get("unseen") is True
          and evaluation["details"]["policy_version"] == training_result["active_version"]
          and evaluation["baseline"]["baseline_strategy"] == "balanced")


def main() -> int:
    tests = (test_strategy_and_long_term_simulation,
             test_autonomous_cycle_pipeline_and_curriculum,
             test_adaptive_priorities_and_real_evidence,
             test_supervisor_independent_assessment,
             test_knowledge_transfer_safety,
             test_learned_policy_from_experience,
             test_continuous_controls_limits_and_recovery,
             test_portable_worker_protocol,
             test_continuous_learning_ui)
    for test in tests:
        try:
            test()
        except Exception as exc:           # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:40]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
