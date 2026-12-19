"""Independent Training Supervisor.

The supervisor checks the training agent: progress, repeated mistakes, reasoning
quality, unsupported assumptions, ruleset accuracy, improvement, evidence gaps
and lesson gates. It challenges conclusions and blocks weak lessons from
entering trusted Campaign Advisor knowledge. It is local and deterministic.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from . import academy_sim, knowledge, learning, training

CERTAINTY_RE = re.compile(
    r"\b(definitely|guaranteed|guarantee|no risk|will win|cannot lose|impossible to lose|"
    r"always wins?|enemy is weak|sure victory|100%)\b", re.I)
EVIDENCE_RE = re.compile(
    r"\b(observed|report|visible|scout|scouted|intel|intelligence|confirmed|evidence|"
    r"practice state|state shows|recorded|from the panel)\b", re.I)

MISTAKE_EXERCISES = {
    "resource_shortage": "resource_management",
    "insufficient_resources": "resource_management",
    "agreement_violation": "diplomacy",
    "battle_loss": "offensive_planning",
    "expansion_failed": "territorial_expansion",
    "diplomacy_rejected": "diplomacy",
    "not_an_ally": "coalition_strategy",
    "no_valid_target": "long_term_strategic_planning",
    "expected_outcome_not_met": "combat_simulation",
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (json.JSONDecodeError, TypeError):
        return default


def _finding(kind: str, severity: str, title: str, detail: str, evidence=None) -> dict:
    return {"kind": kind, "severity": severity, "title": title, "detail": detail,
            "evidence": evidence or {}}


def _store_run(campaign_id: int, findings: list[dict], summary: dict) -> int:
    stamp = _now()
    with training.academy_conn() as conn:
        cur = conn.execute(
            "INSERT INTO supervisor_run (campaign_id, created_at, findings_count, summary_json) "
            "VALUES (?,?,?,?)", (int(campaign_id), stamp, len(findings), json.dumps(summary, default=str)))
        run_id = int(cur.lastrowid)
        for item in findings:
            conn.execute(
                "INSERT INTO supervisor_finding (campaign_id, run_id, kind, severity, title, "
                "detail, evidence_json, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (int(campaign_id), run_id, item["kind"], item["severity"], item["title"],
                 item["detail"], json.dumps(item.get("evidence") or {}, default=str), "open",
                 stamp))
    return run_id


def findings(campaign_id: int, latest_only: bool = True, limit: int = 100) -> list[dict]:
    with training.academy_conn() as conn:
        if latest_only:
            row = conn.execute("SELECT MAX(run_id) AS run_id FROM supervisor_finding "
                               "WHERE campaign_id = ?", (int(campaign_id),)).fetchone()
            run_id = row["run_id"] if row else None
            if run_id is None:
                return []
            rows = conn.execute("SELECT * FROM supervisor_finding WHERE campaign_id = ? AND run_id = ? "
                                "ORDER BY CASE severity WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 "
                                "WHEN 'Low' THEN 2 ELSE 3 END, id", (int(campaign_id), run_id)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM supervisor_finding WHERE campaign_id = ? "
                                "ORDER BY id DESC LIMIT ?", (int(campaign_id), int(limit))).fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data["evidence"] = _loads(data.get("evidence_json"), {})
        result.append(data)
    return result


def _lesson_gate(item: dict) -> tuple[bool, list[str]]:
    reasons = []
    if int(item.get("evidence_count") or 0) < learning.MIN_EVIDENCE:
        reasons.append(f"only {item.get('evidence_count', 0)}/{learning.MIN_EVIDENCE} evaluated decisions")
    if float(item.get("confidence") or 0.0) < learning.MIN_CONFIDENCE:
        reasons.append(f"confidence {float(item.get('confidence') or 0.0):.2f} below "
                       f"{learning.MIN_CONFIDENCE:.2f}")
    if int(item.get("success_count") or 0) <= int(item.get("failure_count") or 0):
        reasons.append(f"successes {item.get('success_count', 0)} not greater than failures "
                       f"{item.get('failure_count', 0)}")
    if item.get("decision_kind") in ("unknown_action",):
        reasons.append("unknown action kind")
    return (not reasons), reasons


def _update_lesson_status(item: dict, status: str, note: str) -> None:
    if item.get("status") == status or item.get("status") == "promoted":
        return
    stamp = _now()
    with training.academy_conn() as conn:
        conn.execute("UPDATE lesson SET status = ?, updated_at = ? WHERE id = ?",
                     (status, stamp, int(item["id"])))
        row = conn.execute("SELECT * FROM lesson WHERE id = ?", (int(item["id"]),)).fetchone()
        snapshot = dict(row) if row else {}
        conn.execute(
            "INSERT INTO lesson_revision (lesson_id, version, action, snapshot_json, note, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (int(item["id"]), int(item.get("version") or 1), status, json.dumps(snapshot, default=str),
             note, stamp))


def _improvement(rows: list[dict]) -> dict:
    evaluated = [row for row in sorted(rows, key=lambda r: (r.get("turn") or 0, r["id"]))
                 if row.get("outcome_status") in ("success", "partial", "failure")]
    values = [float(row.get("score") or 0.0) for row in evaluated]
    if len(values) < 4:
        return {"measured": False, "evaluated": len(values), "early_average": None,
                "late_average": None, "delta": None, "direction": "insufficient evidence",
                "note": "At least 4 evaluated decisions are needed before claiming improvement."}
    cut = max(1, len(values) // 2)
    early = round(sum(values[:cut]) / cut, 2)
    late = round(sum(values[cut:]) / (len(values) - cut), 2)
    delta = round(late - early, 2)
    direction = "improving" if delta > 0.3 else "declining" if delta < -0.3 else "stable"
    return {"measured": True, "evaluated": len(values), "early_average": early,
            "late_average": late, "delta": delta, "direction": direction,
            "note": "Comparison of the earlier and later half of evaluated practice decisions."}


def _exercise_recommendations(rows: list[dict], mistake_counts: dict[str, int],
                              results: list[dict]) -> list[dict]:
    picked: dict[str, dict] = {}
    def add(key: str, reason: str, priority: str = "Medium"):
        if key not in academy_sim.SCENARIOS:
            return
        scenario = academy_sim.scenario_info(key)
        if key in picked:
            picked[key]["reason"] += " " + reason
            return
        picked[key] = {"exercise_key": key, "title": scenario["title"],
                       "category": scenario["category"], "priority": priority,
                       "reason": reason, "objective": scenario["objective"]}
    for mistake, count in sorted(mistake_counts.items(), key=lambda pair: -pair[1]):
        base = mistake.split(":")[0]
        key = MISTAKE_EXERCISES.get(base)
        if key:
            add(key, f"Mistake '{base}' appeared {count} time(s).",
                "High" if count >= 2 else "Medium")
    weak: dict[str, list[float]] = {}
    for result in results:
        if result.get("exercise_key"):
            weak.setdefault(result["exercise_key"], []).append(float(result.get("score") or 0))
    for key, scores in sorted(weak.items(), key=lambda pair: sum(pair[1]) / len(pair[1])):
        avg = sum(scores) / len(scores)
        if avg < 55:
            add(key, f"Average exercise score is {avg:.1f}.", "High" if avg < 35 else "Medium")
    failing_kinds: dict[str, int] = {}
    for row in rows:
        if row.get("outcome_status") == "failure":
            failing_kinds[row.get("kind")] = failing_kinds.get(row.get("kind"), 0) + 1
    mapping = {"attack": "offensive_planning", "fortify": "defensive_planning",
               "research": "research_priorities", "produce_unit": "military_production",
               "develop_economy": "economic_development", "diplomacy": "diplomacy",
               "coordinate_coalition": "coalition_strategy", "expand": "territorial_expansion",
               "secure_victory_points": "victory_point_management", "plan": "long_term_strategic_planning"}
    for kind, count in failing_kinds.items():
        if count >= 2 and kind in mapping:
            add(mapping[kind], f"Action '{kind}' failed {count} times.")
    if not picked:
        add("long_term_strategic_planning",
            "Balanced next exercise: combats several strategic areas over many turns.", "Low")
        add("economic_development",
            "Balanced next exercise: keep the economy supporting the army.", "Low")
    return sorted(picked.values(), key=lambda item: {"High": 0, "Medium": 1, "Low": 2}.get(
        item["priority"], 3))[:5]


def _ruleset_check(state: dict) -> tuple[list[dict], dict, list[dict]]:
    findings_list = []
    challenges = []
    cov = knowledge.coverage()
    rules = knowledge.load_ruleset()
    scenario = academy_sim.scenario_info(state.get("scenario", "economic_development"))
    ruleset_id = cov.get("ruleset", {}).get("id")
    info = {
        "scenario_ruleset_id": state.get("ruleset_id"),
        "loaded_ruleset_id": ruleset_id,
        "verified_on": cov.get("verified_on"),
        "offline": cov.get("offline_available"),
        "topics": {item["topic"]: item["status"] for item in cov.get("topics") or []},
        "gaps": [gap.get("topic") for gap in cov.get("gaps") or []],
        "incomplete_mechanics": list((state.get("mechanics") or {}).get("incomplete") or []),
        "sim_version": academy_sim.SIM_VERSION,
        "scenario_version": scenario.get("version"),
    }
    if not cov.get("offline_available") or not ruleset_id:
        findings_list.append(_finding(
            "ruleset_accuracy", "High", "Ruleset is not available offline",
            "The Training Academy cannot verify its ruleset reference.", info))
    elif state.get("ruleset_id") != ruleset_id:
        findings_list.append(_finding(
            "ruleset_accuracy", "High", "Simulator ruleset pin does not match the loaded ruleset",
            f"Scenario uses {state.get('ruleset_id')}; loaded ruleset is {ruleset_id}. "
            "Review the scenario before trusting results.", info))
    else:
        findings_list.append(_finding(
            "ruleset_accuracy", "Info", "Ruleset reference matches the offline ruleset",
            f"Scenario pins {ruleset_id}; verified {cov.get('verified_on')}; "
            f"{len(cov.get('sources') or [])} sources are recorded.", info))
    unknown_topics = [name for name, status in info["topics"].items() if status in ("unknown", "estimated")]
    if unknown_topics:
        findings_list.append(_finding(
            "ruleset_coverage_gap", "Medium", "Ruleset has unknown or estimated topics",
            "These topics are not treated as confirmed facts: " + ", ".join(unknown_topics) + ". "
            "The simulator labels all practice values and does not invent missing statistics.",
            {"topics": unknown_topics}))
        challenges.append({
            "topic": "ruleset_accuracy", "verdict": "challenged",
            "question": ("The ruleset still marks " + ", ".join(unknown_topics) +
                         " as unknown/estimated. Could a simulator result depend on a value we "
                         "do not know?"),
            "evidence": {"unknown_topics": unknown_topics}})
    if info["incomplete_mechanics"]:
        findings_list.append(_finding(
            "simulation_mechanics_incomplete", "Low",
            "Offline simulator has explicitly incomplete mechanics",
            "Practice results are training signals only, not predictions of the real game. "
            + " ".join(info["incomplete_mechanics"]),
            {"incomplete_mechanics": info["incomplete_mechanics"]}))
    # Check that key generic unit names used by the practice model exist in the ruleset.
    units = rules.get("units") or []
    generic = {str(item.get("generic_name") or "").casefold() for item in units}
    expected_units = ["infantry", "artillery"]
    missing_units = [name for name in expected_units if name not in generic]
    info["unit_types_checked"] = expected_units
    info["unit_types_missing"] = missing_units
    if missing_units:
        findings_list.append(_finding(
            "ruleset_accuracy", "Medium", "Practice unit category is missing from the ruleset",
            "Missing generic unit name(s): " + ", ".join(missing_units), info))
    return findings_list, info, challenges


def _evidence_check() -> tuple[list[dict], dict]:
    out = []
    try:
        from . import evidence_library
        hints = evidence_library.simulator_hints()
    except Exception as exc:                 # noqa: BLE001 - keep supervisor usable
        return out, {"error": str(exc)}
    missing = [item for item in hints.get("mechanics") or []
               if not item.get("evidence_items")]
    if missing:
        out.append(_finding(
            "evidence_coverage_gap", "Medium", "Some simulator areas have no real gameplay evidence",
            "Real evidence is still missing for: "
            + ", ".join(item["mechanic"] for item in missing)
            + ". Practice models for these areas stay labelled as unverified.",
            {"missing": missing, "counts": hints.get("counts") or {}}))
    return out, hints


def supervise(campaign_id: int, promote_ready: bool = False,
              owner_id: int | None = None) -> dict:
    """Run all supervisor checks, store findings and challenge training conclusions."""
    campaign = training.get_training_campaign(campaign_id)
    if not campaign:
        raise ValueError(f"Unknown training campaign {campaign_id}")
    try:
        from . import supervisor_assess
        recorded_observation = supervisor_assess.record_campaign_result(
            int(campaign_id), owner_id=owner_id)
    except Exception:                         # noqa: BLE001 - observation is additive
        recorded_observation = None
    state = training.load_state(campaign_id)
    rows = learning.decisions(campaign_id, limit=2000)
    evaluated = [row for row in rows if row.get("outcome_status") != "pending"]
    results = learning.exercise_results(campaign_id, limit=100)
    findings_list: list[dict] = []
    challenges: list[dict] = []

    # 1. Progress.
    progress = {
        "turn": int(state.get("turn", 0)), "max_turns": int(state.get("max_turns", 12)),
        "objective_progress": float(state.get("objective_progress") or 0.0),
        "score": float(state.get("score") or 0.0),
        "decisions_total": len(rows), "decisions_evaluated": len(evaluated),
        "decisions_pending": len(rows) - len(evaluated),
        "exercise_results": len(results),
        "run_status": training.training_run_status(campaign_id),
        "passed_exercises": sum(1 for item in results if item.get("status") == "passed"),
    }
    findings_list.append(_finding(
        "progress", "Info" if evaluated else "Low",
        f"Training progress: turn {progress['turn']}/{progress['max_turns']}",
        f"Objective progress {progress['objective_progress']:.1f}%; score {progress['score']}; "
        f"{progress['decisions_evaluated']} evaluated decision(s), "
        f"{progress['decisions_pending']} pending; {progress['passed_exercises']} passed exercise result(s).",
        progress))
    if progress["decisions_pending"]:
        findings_list.append(_finding(
            "progress", "Low", "Some decisions still have no measured outcome",
            f"{progress['decisions_pending']} decision(s) are pending evaluation.", progress))

    # 2. Repeated mistakes.
    mistake_counts: dict[str, int] = {}
    for row in evaluated:
        for mistake in row.get("mistakes") or []:
            mistake_counts[str(mistake)] = mistake_counts.get(str(mistake), 0) + 1
    repeated = {key: count for key, count in mistake_counts.items() if count >= 2}
    if repeated:
        findings_list.append(_finding(
            "repeated_mistake", "High", "Repeated training mistakes detected",
            "These mistakes appear two or more times: "
            + ", ".join(f"{key} ({count})" for key, count in repeated.items()),
            {"repeated": repeated, "all_mistakes": mistake_counts}))
        challenges.append({
            "topic": "repeated_mistake", "verdict": "challenged",
            "question": ("The same mistake repeats: " + ", ".join(repeated) +
                         ". What rule or check will stop the next repetition?"),
            "evidence": repeated})
    else:
        findings_list.append(_finding(
            "repeated_mistake", "Info", "No repeated training mistake detected",
            "No mistake key appears two or more times so far.", {"mistakes": mistake_counts}))

    # 3. Reasoning quality.
    thin = [row for row in evaluated if len(str(row.get("reasoning") or "").split()) < 4]
    overconfident = []
    for row in evaluated:
        expected = row.get("expected") or {}
        actual = row.get("actual") or {}
        if (float(actual.get("objective_delta") or 0) < -1.0
                and float(expected.get("objective_delta") or 0) > 0):
            overconfident.append(row["id"])
    if thin:
        findings_list.append(_finding(
            "reasoning_quality", "Medium", "Thin reasoning in some decisions",
            f"{len(thin)} evaluated decision(s) have reasoning shorter than four words.",
            {"decision_ids": [row["id"] for row in thin[:20]]}))
        challenges.append({
            "topic": "reasoning_quality", "verdict": "challenged",
            "question": ("Some decisions do not explain why the action was chosen. "
                         "Can they be trusted as lessons?"),
            "evidence": {"decision_ids": [row["id"] for row in thin[:10]]}})
    if len(overconfident) >= 2:
        findings_list.append(_finding(
            "reasoning_quality", "Medium", "Expectations are regularly too optimistic",
            f"{len(overconfident)} decisions lost objective progress after a positive expectation.",
            {"decision_ids": overconfident[:20]}))
        challenges.append({
            "topic": "expectation_calibration", "verdict": "challenged",
            "question": "Expectations missed repeatedly. Should the expected gains be lower?",
            "evidence": {"decision_ids": overconfident[:10]}})
    if not thin and not overconfident:
        findings_list.append(_finding(
            "reasoning_quality", "Info", "Reasoning quality check passed",
            "No thin reasoning or repeated expectation miss was found.", {}))

    # 4. Unsupported assumptions.
    unsupported = []
    unknown_actions = []
    allowed = set(academy_sim.allowed_actions())
    for row in rows:
        reasoning = str(row.get("reasoning") or "")
        kind = row.get("kind")
        if kind not in allowed:
            unknown_actions.append(row["id"])
        if CERTAINTY_RE.search(reasoning) and not EVIDENCE_RE.search(reasoning):
            unsupported.append({"decision_id": row["id"], "claim": reasoning[:220], "kind": kind})
    if unsupported:
        findings_list.append(_finding(
            "unsupported_assumption", "High", "Unsupported certainty found in reasoning",
            f"{len(unsupported)} decision(s) claim certainty without visible evidence.",
            {"decisions": unsupported[:20]}))
        for item in unsupported[:5]:
            challenges.append({
                "topic": "unsupported_assumption", "verdict": "challenged",
                "question": (f"Decision #{item['decision_id']} says: '{item['claim']}'. "
                             "What observed evidence supports this claim?"),
                "evidence": item})
    if unknown_actions:
        findings_list.append(_finding(
            "unsupported_assumption", "High", "Unknown simulator action recorded",
            f"{len(unknown_actions)} decision(s) use an action outside the allowed list.",
            {"decision_ids": unknown_actions[:20]}))
        challenges.append({
            "topic": "unsupported_assumption", "verdict": "challenged",
            "question": "An action outside the simulator rule set appeared. Why was it accepted?",
            "evidence": {"decision_ids": unknown_actions[:10]}})
    if not unsupported and not unknown_actions:
        findings_list.append(_finding(
            "unsupported_assumption", "Info", "No unsupported certainty found",
            "No decision claimed unsupported certainty.", {}))

    # 5. Ruleset accuracy and incomplete mechanics.
    ruleset_findings, ruleset_info, ruleset_challenges = _ruleset_check(state)
    findings_list.extend(ruleset_findings)
    challenges.extend(ruleset_challenges)

    # 6. Real evidence gap check.
    evidence_findings, evidence_hints = _evidence_check()
    findings_list.extend(evidence_findings)

    # 7. Improvement measurement.
    improvement = _improvement(rows)
    if improvement["measured"]:
        findings_list.append(_finding(
            "improvement", "Info" if improvement["direction"] != "declining" else "Medium",
            f"Improvement trend: {improvement['direction']}",
            f"Early average {improvement['early_average']} -> later average "
            f"{improvement['late_average']} (delta {improvement['delta']:+.2f}) over "
            f"{improvement['evaluated']} evaluated decisions.", improvement))
    else:
        findings_list.append(_finding(
            "improvement", "Low", "Improvement cannot be measured yet",
            improvement["note"], improvement))
        challenges.append({
            "topic": "improvement", "verdict": "unproven",
            "question": "There are too few evaluated decisions. Do not claim improvement yet.",
            "evidence": improvement})

    # 8. Lesson gate: endorse or challenge lessons. Never promote weak lessons.
    gate_rows = []
    lessons = learning.lessons(campaign_id)
    for item in lessons:
        if item.get("status") == "promoted":
            gate_rows.append({"lesson_id": item["id"], "eligible": True,
                              "status": "promoted", "reasons": []})
            continue
        eligible, reasons = _lesson_gate(item)
        target = "supervisor_endorsed" if eligible else "challenged"
        _update_lesson_status(item, target,
                              "Supervisor gate passed." if eligible
                              else "Supervisor gate blocked: " + "; ".join(reasons))
        gate_rows.append({"lesson_id": item["id"], "eligible": eligible, "status": target,
                          "reasons": reasons, "confidence": item["confidence"],
                          "evidence_count": item["evidence_count"]})
        if eligible:
            findings_list.append(_finding(
                "lesson_gate", "Info", f"Lesson #{item['id']} is ready for validation",
                f"Evidence {item['evidence_count']} decisions, confidence "
                f"{float(item['confidence']):.2f}. Supervisor endorses it for controlled promotion.",
                {"lesson_id": item["id"], "reasons": []}))
            challenges.append({
                "topic": "lesson_gate", "verdict": "provisionally_accepted",
                "question": (f"Lesson #{item['id']} passed the evidence gate, but does it hold "
                             "on another difficulty or seed?"),
                "evidence": {"lesson_id": item["id"], "evidence_count": item["evidence_count"],
                             "confidence": item["confidence"]}})
        else:
            findings_list.append(_finding(
                "lesson_gate", "Medium", f"Lesson #{item['id']} blocked from trusted knowledge",
                "Not enough reliable evidence: " + "; ".join(reasons) + ".",
                {"lesson_id": item["id"], "reasons": reasons}))
            challenges.append({
                "topic": "lesson_gate", "verdict": "challenged",
                "question": (f"Lesson #{item['id']} cannot enter trusted knowledge: "
                             + "; ".join(reasons) + ". What more evidence is needed?"),
                "evidence": {"lesson_id": item["id"], "reasons": reasons}})
    if not lessons:
        findings_list.append(_finding(
            "lesson_gate", "Low", "No lessons to validate yet",
            "Run training turns and refine lessons before validation can start.", {}))

    # 9. Recommend new exercises.
    recommendations = _exercise_recommendations(rows, mistake_counts, results)
    findings_list.append(_finding(
        "exercise_recommendation", "Info", "Recommended next training exercises",
        " | ".join(f"{item['title']} ({item['priority']}): {item['reason']}"
                   for item in recommendations),
        {"recommendations": recommendations}))

    promoted = []
    if promote_ready:
        for gate in gate_rows:
            if gate.get("eligible") and gate.get("status") == "supervisor_endorsed":
                result = learning.promote_lesson_to_knowledge(
                    campaign_id, gate["lesson_id"], supervisor_approved=True,
                    note="Automatic supervisor promotion after evidence gate.")
                if result.get("promoted"):
                    promoted.append(result.get("item"))

    report = {
        "campaign_id": int(campaign_id),
        "generated_at": _now(),
        "progress": progress,
        "improvement": improvement,
        "findings": findings_list,
        "challenges": challenges,
        "recommendations": recommendations,
        "lesson_gate": gate_rows,
        "ruleset": ruleset_info,
        "evidence": evidence_hints,
        "promoted": promoted,
        "observation": recorded_observation,
        "owner_id": owner_id,
        "supervisor_role": "Independent challenge and evidence gate; advisory only.",
        "automation": "none",
    }
    summary = {"progress": progress, "improvement": improvement,
               "finding_kinds": {item["kind"]: 0 for item in findings_list},
               "promoted": len(promoted)}
    for item in findings_list:
        summary["finding_kinds"][item["kind"]] = summary["finding_kinds"].get(item["kind"], 0) + 1
    report["run_id"] = _store_run(campaign_id, findings_list, summary)
    report["text"] = report_text(report)
    return report


def record_observation(*args, **kwargs):
    """Store one independently measured supervisor observation."""
    from . import supervisor_assess
    return supervisor_assess.record_observation(*args, **kwargs)


def record_campaign_result(campaign_id: int, owner_id: int | None = None):
    from . import supervisor_assess
    return supervisor_assess.record_campaign_result(campaign_id, owner_id=owner_id)


def observations(owner_id: int, scenario: str | None = None, limit: int = 200):
    from . import supervisor_assess
    return supervisor_assess.observations(owner_id, scenario=scenario, limit=limit)


def evaluation_history(owner_id: int, scenario: str | None = None, limit: int = 200):
    from . import supervisor_assess
    return supervisor_assess.evaluation_history(owner_id, scenario=scenario, limit=limit)


def baseline_for(owner_id: int, scenario: str, difficulty: str = "normal"):
    """Return the baseline for one matched scenario and difficulty."""
    from . import supervisor_assess
    return supervisor_assess.baseline_for(owner_id, scenario, difficulty=difficulty)


def ensure_baseline(owner_id: int, scenario: str, difficulty: str = "normal",
                    strategy: str = "balanced", seed: int | None = None,
                    turns: int | None = None):
    """Create the independent baseline on a fresh unseen seed."""
    from . import supervisor_assess
    return supervisor_assess.ensure_baseline(
        owner_id, scenario, difficulty=difficulty, strategy=strategy, seed=seed, turns=turns)


def run_unseen_evaluation(owner_id: int, scenario: str, seed: int,
                          strategy: str = "balanced", difficulty: str = "normal",
                          turns: int | None = None):
    """Run one fresh unseen-seed evaluation; a used seed is refused."""
    from . import supervisor_assess
    return supervisor_assess.run_unseen_evaluation(
        owner_id, scenario, seed, strategy=strategy, difficulty=difficulty, turns=turns)


def assessment_history(owner_id: int | None = None, limit: int = 20):
    from . import supervisor_assess
    return supervisor_assess.assessments(owner_id=owner_id, limit=limit)


def assessments(owner_id: int | None = None, limit: int = 20):
    from . import supervisor_assess
    return supervisor_assess.assessments(owner_id=owner_id, limit=limit)


def assess_agent(owner_id: int, exercise_campaign_id: int | None = None,
                 scenario: str | None = None, state: dict | None = None,
                 strategy: str | None = None, difficulty: str | None = None):
    """Return an independent supervisor judgement of genuine improvement."""
    from . import supervisor_assess
    return supervisor_assess.assess_agent(
        owner_id, exercise_campaign_id=exercise_campaign_id, scenario=scenario, state=state,
        strategy=strategy, difficulty=difficulty)


def assessment_text(assessment: dict | None = None) -> str:
    from . import supervisor_assess
    return supervisor_assess.assessment_text(assessment)


def promote_lesson(campaign_id: int, lesson_id: int) -> dict:
    """Explicit controlled promotion after a fresh supervisor gate."""
    item = learning.lesson(lesson_id)
    if not item or int(item["campaign_id"]) != int(campaign_id):
        return {"promoted": False, "reason": "Lesson not found for this training campaign."}
    eligible, reasons = _lesson_gate(item)
    if not eligible:
        _update_lesson_status(item, "challenged", "Supervisor gate blocked: " + "; ".join(reasons))
        return {"promoted": False, "reason": "Supervisor blocked promotion: " + "; ".join(reasons)}
    if item.get("status") != "supervisor_endorsed":
        _update_lesson_status(item, "supervisor_endorsed", "Supervisor gate passed.")
    return learning.promote_lesson_to_knowledge(
        campaign_id, lesson_id, supervisor_approved=True,
        note="Promoted by supervisor function after evidence gate.")


def challenge_claim(claim: str, evidence: str = "") -> dict:
    """Challenge one statement for unsupported certainty."""
    claim_text = str(claim or "")
    evidence_text = str(evidence or "")
    has_certainty = bool(CERTAINTY_RE.search(claim_text))
    has_evidence = bool(EVIDENCE_RE.search(claim_text + " " + evidence_text))
    if has_certainty and not has_evidence:
        return {"verdict": "challenged", "question":
                "This statement claims certainty without visible evidence. What supports it?",
                "certainty_language": True, "evidence_found": False}
    if has_certainty and has_evidence:
        return {"verdict": "needs_verification",
                "question": "Evidence is named. Is it current and sufficient?",
                "certainty_language": True, "evidence_found": True}
    return {"verdict": "accepted_language",
            "question": "No unsupported certainty found in the wording.",
            "certainty_language": False, "evidence_found": has_evidence}


def report_text(report: dict | None = None) -> str:
    if report is None:
        return "Run supervise(campaign_id) first."
    lines = ["TRAINING SUPERVISOR REPORT",
             f"Generated: {report.get('generated_at')} | Independent challenge and evidence gate",
             f"Campaign: {report.get('campaign_id')} | Automation: none | Advisory only",
             ""]
    prog = report.get("progress") or {}
    lines.append("PROGRESS")
    lines.append(f"- Turn {prog.get('turn')}/{prog.get('max_turns')}; objective progress "
                 f"{float(prog.get('objective_progress') or 0):.1f}%; score {prog.get('score')}")
    lines.append(f"- Decisions: {prog.get('decisions_total')} total, "
                 f"{prog.get('decisions_evaluated')} evaluated, {prog.get('decisions_pending')} pending")
    lines.append(f"- Exercise results: {prog.get('exercise_results')} "
                 f"({prog.get('passed_exercises')} passed)")
    imp = report.get("improvement") or {}
    lines.append("")
    lines.append("IMPROVEMENT")
    lines.append(f"- {imp.get('direction')}: early {imp.get('early_average')} -> later "
                 f"{imp.get('late_average')} (delta {imp.get('delta')}); "
                 f"{imp.get('note')}")
    lines.append("")
    lines.append("SUPERVISOR FINDINGS")
    for item in report.get("findings") or []:
        lines.append(f"[{item['severity']}] {item['title']} ({item['kind']})")
        lines.append(f"    {item['detail']}")
    lines.append("")
    lines.append("CHALLENGES TO THE TRAINING AGENT")
    for item in report.get("challenges") or []:
        lines.append(f"- [{item.get('verdict')}] {item.get('question')}")
    if not report.get("challenges"):
        lines.append("- No open challenge.")
    lines.append("")
    lines.append("RECOMMENDED EXERCISES")
    for item in report.get("recommendations") or []:
        lines.append(f"- [{item.get('priority')}] {item.get('title')} "
                     f"({item.get('exercise_key')}): {item.get('reason')}")
    lines.append("")
    lines.append("LESSON GATE")
    for item in report.get("lesson_gate") or []:
        state = "eligible" if item.get("eligible") else "blocked"
        lines.append(f"- Lesson #{item.get('lesson_id')}: {state} ({item.get('status')}) "
                     + ("; ".join(item.get("reasons") or []) or "evidence gate passed"))
    if not report.get("lesson_gate"):
        lines.append("- No lessons yet.")
    lines.append("")
    lines.append("Rules remain advisory. Unsupported conclusions are challenged, not accepted.")
    return "\n".join(lines)
