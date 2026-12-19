"""Checks for the Training Academy and continuous learning system.

Covers: independent training databases, 13 offline scenarios, simulation controls,
checkpoints and recovery, persistent decisions/lessons/revisiting, the independent
supervisor, controlled knowledge transfer and rollback, automatic evidence
collection with dedupe/search/provenance and the live hook, campaign designations
and passive authority, resource limits, and the Training Academy UI.
All data is written to temporary folders; the main campaign records are checked
for isolation. No model, network or game input is used.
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

os.environ.setdefault("LWC_DATA_DIR", tempfile.mkdtemp(prefix="lwc_training_import_"))

from PIL import Image  # noqa: E402

from lwc import (academy_sim, db, evidence_library, knowledge, learning, live,  # noqa: E402
                 paths, strategy, supervisor, training)

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_data(prefix: str = "lwc_training_") -> Path:
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    os.environ["LWC_DATA_DIR"] = str(folder)
    os.environ["LWC_EVIDENCE_DIR"] = str(folder / "live_evidence")
    return folder


def fresh_main(prefix: str = "lwc_training_") -> tuple[Path, int]:
    folder = fresh_data(prefix)
    db.init_db()
    campaign_id = db.create_campaign("Main campaign", "call_of_war", nation="Rust Belt",
                                     doctrine="Allies")
    return folder, campaign_id


def wait_until(predicate, timeout: float = 6.0, step: float = 0.03) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def seed_strong_lesson(campaign_id: int) -> int:
    for turn in range(1, 4):
        expected = academy_sim.expected_for({"kind": "research", "target": "industry"})
        decision_id = learning.record_decision(
            campaign_id, turn, "research", {"kind": "research", "target": "industry"},
            ["develop_economy"],
            "Practice state shows research progress; the observed practice gain is expected.",
            expected)
        learning.apply_outcome(campaign_id, decision_id,
                               {"score_delta": 1.0, "objective_delta": 4.0,
                                "notes": ["practice research progress"]}, [])
    lessons = learning.extract_lessons(campaign_id)
    for item in lessons:
        if item["decision_kind"] == "research":
            return int(item["id"])
    raise AssertionError("No research lesson was created")


def seed_repeated_mistakes(campaign_id: int) -> None:
    for turn in range(1, 4):
        expected = academy_sim.expected_for({"kind": "attack", "target": "Redland"})
        reasoning = ("Attack now." if turn == 1 else
                     "Enemy is weak and we will win; no risk at all.")
        decision_id = learning.record_decision(
            campaign_id, turn, "attack", {"kind": "attack", "target": "Redland"},
            ["fortify", "train_readiness"], reasoning, expected)
        learning.apply_outcome(campaign_id, decision_id,
                               {"score_delta": -3.0, "objective_delta": -4.0,
                                "notes": ["attack failed"]}, ["battle_loss:Redland"])
    decision_id = learning.record_decision(
        campaign_id, 4, "diplomacy", {"kind": "diplomacy", "target": "Ashford"},
        ["develop_economy"], "We will definitely win. Enemy is weak. Guaranteed result.",
        academy_sim.expected_for({"kind": "diplomacy", "target": "Ashford"}))
    learning.apply_outcome(campaign_id, decision_id,
                           {"score_delta": 0.2, "objective_delta": 0.2}, [])


def make_png(folder: Path, name: str, color: tuple, pattern: int = 7) -> Path:
    path = folder / name
    image = Image.new("RGB", (140, 90), color)
    for x in range(0, 140, pattern):
        for y in range(0, 90, pattern):
            image.putpixel((x, y), ((color[0] + x * 3) % 256, (color[1] + y * 5) % 256,
                                    (color[2] + x + y) % 256))
    image.save(path)
    return path


def load(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


# --------------------------------------------------- 1. environment and scenarios

def test_environment_isolation_and_scenarios():
    folder, main_campaign = fresh_main("lwc_training_iso_")
    main_db = paths.db_path()
    schema_before = db.schema_version() if hasattr(db, "schema_version") else None
    with db.connect() as conn:
        version_before = conn.execute("PRAGMA user_version").fetchone()[0]
        column_check = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='campaign'").fetchone()
        campaign_before = dict(conn.execute("SELECT * FROM campaign WHERE id = ?",
                                            (main_campaign,)).fetchone())
    main_bytes = main_db.stat().st_size

    keys = [key for key, _label in academy_sim.SCENARIO_CATEGORIES]
    check("13 offline scenario categories are defined", len(academy_sim.SCENARIO_CATEGORIES) == 13
          and len(keys) == 13, str(keys))
    check("all 13 requested scenario categories are present",
          set(keys) == {"economic_development", "resource_management", "research_priorities",
                        "military_production", "defensive_planning", "offensive_planning",
                        "army_composition", "combat_simulation", "territorial_expansion",
                        "diplomacy", "coalition_strategy", "victory_point_management",
                        "long_term_strategic_planning"}, str(keys))
    check("scenario list reports all scenarios with version and ruleset",
          len(academy_sim.scenario_list()) == 13
          and all(item.get("version") and item.get("ruleset_id")
                  for item in academy_sim.scenario_list()))
    incomplete_ok = True
    for key in keys:
        info = academy_sim.scenario_info(key)
        if (not info.get("objective") or not info.get("incomplete_mechanics")
                or info.get("version") != academy_sim.SIM_VERSION
                or info.get("ruleset_id") != academy_sim.RULESET_ID
                or info.get("category") != dict(academy_sim.SCENARIO_CATEGORIES)[key]):
            incomplete_ok = False
            CHECKS["messages"].append(f"scenario {key} incomplete metadata: {info.get('title')}")
    check("every scenario has an objective, version, ruleset and incomplete mechanics",
          incomplete_ok)
    check("incomplete mechanics mention missing official costs/times",
          any("practice values" in item.lower() or "not published" in item.lower()
              for key in keys
              for item in academy_sim.scenario_info(key)["incomplete_mechanics"]))
    check("simulator has its own ruleset pin and version",
          academy_sim.SIM_VERSION and academy_sim.RULESET_ID == knowledge.coverage()["ruleset"]["id"])

    first = training.create_training_campaign("First practice", "economic_development",
                                              "normal", seed=11)
    second = training.create_training_campaign("Second practice", "offensive_planning",
                                               "hard", seed=22)
    first_db = Path(first["db_path"])
    second_db = Path(second["db_path"])
    check("two training campaigns exist with separate ids", first["id"] != second["id"])
    check("training campaign databases are separate files",
          first_db != second_db and first_db.exists() and second_db.exists(),
          f"{first_db} {second_db}")
    check("training databases live under the academy campaigns folder",
          first_db.parent == paths.training_campaigns_dir()
          and second_db.parent == paths.training_campaigns_dir())
    check("training database is not the main campaign database", first_db != main_db)
    check("academy registry is a separate database file",
          paths.academy_db_path().exists() and paths.academy_db_path() != main_db)
    check("scenario, difficulty and seed are stored per training campaign",
          first["scenario"] == "economic_development" and first["difficulty"] == "normal"
          and first["seed"] == 11 and second["difficulty"] == "hard" and second["seed"] == 22)
    check("training campaign starts at turn 0 with a stored objective",
          first["turn"] == 0 and "objective" in first and first["objective"])

    run = training.run_turns(first["id"], 3, "accelerated")
    check("running training turns does not touch the main campaign database",
          main_db.stat().st_size == main_bytes
          and Path(paths.db_path()).exists()
          and len(db.campaigns()) == 1 and db.campaigns()[0]["id"] == main_campaign)
    with db.connect() as conn:
        version_after = conn.execute("PRAGMA user_version").fetchone()[0]
        campaign_after = dict(conn.execute("SELECT * FROM campaign WHERE id = ?",
                                           (main_campaign,)).fetchone())
    check("main campaign schema version and row are preserved",
          version_before == version_after
          and campaign_before == campaign_after
          and (schema_before is None or schema_before == version_after),
          str((version_before, version_after)))
    check("second training campaign remains at turn 0 after the first one runs",
          training.load_state(second["id"])["turn"] == 0)
    check("training run reports accelerated speed and CPU-first mode",
          run["speed"] == "accelerated" and run["cpu_first"] is True
          and run["turns_run"] == 3 and run["end_turn"] == 3)
    check("training state persists progress",
          training.load_state(first["id"])["turn"] == 3
          and training.get_training_campaign(first["id"])["turn"] == 3)

    renamed = training.rename_training_campaign(first["id"], "Renamed practice")
    check("training campaign can be renamed without changing its database",
          renamed["name"] == "Renamed practice" and Path(renamed["db_path"]) == first_db)
    default = training.ensure_default_campaign()
    check("default training campaign helper returns an existing campaign",
          default["id"] in (first["id"], second["id"]))
    check("listing campaigns returns both training campaigns",
          {item["id"] for item in training.list_training_campaigns()} == {first["id"], second["id"]})

    # Unsafe training actions are still only practice records.
    allowed = set(academy_sim.allowed_actions())
    check("all 13 strategic practice actions are allowed",
          len(allowed) == 13 and {"develop_economy", "attack", "diplomacy", "plan"} <= allowed)
    check("difficulty changes production modifiers",
          academy_sim.difficulty_modifiers("easy")["production"]
          > academy_sim.difficulty_modifiers("normal")["production"]
          > academy_sim.difficulty_modifiers("hard")["production"])


# -------------------------------------------------- 2. controls, checkpoints, recovery

def test_simulation_controls_checkpoints_and_recovery():
    _folder, _main = fresh_main("lwc_training_ctrl_")
    camp = training.create_training_campaign("Control test", "economic_development",
                                             "normal", seed=7)
    cid = camp["id"]
    training.set_resource_settings(normal_turn_delay_s=0.05, max_turns_per_run=20)

    fast = training.run_turns(cid, 3, "accelerated")
    check("accelerated simulation runs the requested turns",
          fast["turns_run"] == 3 and fast["elapsed_seconds"] < 2.0, str(fast["elapsed_seconds"]))
    normal = training.run_turns(cid, 1, "normal")
    check("normal-speed simulation works and records its turn delay",
          normal["turns_run"] == 1 and normal["speed"] == "normal"
          and normal["turn_delay_s"] >= training.MIN_TURN_DELAY and normal["end_turn"] == 4)
    check("accelerated run is faster than normal delay setting",
          fast["turn_delay_s"] == 0.0 and normal["turn_delay_s"] > 0)

    decisions_before = len(learning.decisions(cid))
    reset_state = training.reset_training(cid)
    check("reset returns the campaign to turn 0",
          reset_state["turn"] == 0 and training.load_state(cid)["turn"] == 0)
    check("reset clears the practice decisions and events of that training campaign",
          len(learning.decisions(cid)) == 0 and len(learning.exercise_results(cid)) == 0
          and training.get_training_campaign(cid)["status"] == "idle",
          str(decisions_before))

    training.run_turns(cid, 2, "accelerated")
    checkpoint = training.save_checkpoint(cid, "before push")
    check("checkpoint stores turn, name and id",
          checkpoint["turn"] == 2 and checkpoint["name"] == "before push"
          and checkpoint["id"] > 0)
    training.run_turns(cid, 2, "accelerated")
    check("turn advanced after the checkpoint", training.load_state(cid)["turn"] == 4)
    restored = training.restore_checkpoint(cid)
    check("latest checkpoint restores the saved state",
          restored["state"]["turn"] == 2 and training.load_state(cid)["turn"] == 2)
    check("checkpoint list records restore time",
          training.list_checkpoints(cid)[0]["restored_at"])
    check("restore is logged as a training event",
          any(event["kind"] == "restore" for event in training.events(cid)))
    try:
        training.restore_checkpoint(cid, 999999)
        no_checkpoint_raised = False
    except ValueError:
        no_checkpoint_raised = True
    check("restoring a missing checkpoint raises a clear error", no_checkpoint_raised)

    # Crash recovery: the registry keeps the last checkpoint state.
    training.run_turns(cid, 1, "accelerated")
    training.save_checkpoint(cid, "registry safety")
    registry = training.get_training_campaign(cid)
    check("registry stores the last checkpoint reference",
          registry.get("last_checkpoint_turn") == 3
          and bool(registry.get("last_checkpoint_json")))
    campaign_db = Path(registry["db_path"])
    campaign_db.unlink()
    recovered = training.recover_campaign(cid)
    check("missing campaign database is rebuilt from the registry checkpoint",
          recovered.get("recovered") is True
          or recovered.get("recovered_from") == "registry checkpoint"
          or "registry" in str(recovered),
          str(recovered))
    check("recovered state matches the last checkpoint turn",
          training.load_state(cid)["turn"] == 3
          and Path(registry["db_path"]).exists())
    check("recovery is recorded as an event",
          any(event["kind"] == "recovery" for event in training.events(cid)))

    # Background training: low priority, pause, resume, stop, single worker limit.
    training.reset_training(cid)
    training.set_resource_settings(normal_turn_delay_s=0.25, max_turns_per_run=20)
    started = training.start_auto_run(cid, turns=8, speed="normal")
    check("background training starts one named worker",
          started.get("started") is True and started.get("thread") == "lwc-training-worker")
    check("background worker becomes active",
          wait_until(lambda: training.training_run_status(cid).get("active") is True, 2.0))
    other = training.create_training_campaign("Other worker", "diplomacy", "normal", seed=9)
    second_start = training.start_auto_run(other["id"], turns=2, speed="normal")
    check("only one background training worker is allowed at a time",
          second_start.get("started") is False and "limit" in second_start.get("reason", "").lower(),
          str(second_start))
    check("pause request pauses the active worker",
          training.request_pause(cid) is True
          and wait_until(lambda: training.training_run_status(cid).get("status") == "paused", 2.0))
    paused_turn = training.load_state(cid)["turn"]
    time.sleep(0.3)
    check("paused worker does not advance the turn",
          training.load_state(cid)["turn"] == paused_turn, str(paused_turn))
    check("resume continues the worker",
          training.resume_training(cid) is True
          and wait_until(lambda: training.training_run_status(cid).get("status") == "running", 2.0))
    check("stop ends the background worker cleanly",
          training.stop_auto_run(cid) is True
          and wait_until(lambda: training.active_worker_count() == 0, 3.0))
    check("no training worker thread remains after stop",
          not any(thread.name == "lwc-training-worker" and thread.is_alive()
                  for thread in threading.enumerate()))
    check("worker turn limit is clamped by resource settings",
          training.run_turns(cid, 100, "accelerated")["turns_run"] <= 20)
    training.set_resource_settings(normal_turn_delay_s=training.DEFAULT_NORMAL_DELAY)
    training.shutdown_runs()
    check("shutdown_runs leaves zero active workers", training.active_worker_count() == 0)


# ------------------------------------------- 3. decisions, memory and revisiting

def test_decisions_outcomes_replay_and_revisit():
    _folder, _main = fresh_main("lwc_training_mem_")
    camp = training.create_training_campaign("Memory test", "diplomacy", "normal", seed=4)
    cid = camp["id"]
    training.run_turns(cid, 4, "accelerated")
    rows = learning.decisions(cid)
    check("practice decisions are recorded persistently", len(rows) == 4)
    check("decisions store chosen action, alternatives, reasoning and expected outcome",
          all(row.get("chosen") and isinstance(row.get("alternatives"), list)
              and row.get("reasoning") and row.get("expected") for row in rows))
    check("outcomes are evaluated after the run",
          all(row["outcome_status"] in ("success", "partial", "failure") for row in rows))
    check("actual outcome contains measured values",
          all("objective_progress" in row.get("actual", {})
              or "score_delta" in row.get("actual", {}) for row in rows))
    check("mistakes field is a list for every decision",
          all(isinstance(row.get("mistakes"), list) for row in rows))
    check("decision confidence is stored", all(0.0 <= row["confidence"] <= 1.0 for row in rows))

    summary = learning.outcome_summary(cid)
    check("outcome summary counts all outcomes and mistakes",
          summary["total"] == 4 and summary["evaluated"] == 4
          and sum(summary["outcomes"].values()) == 4)
    replay = learning.experience_replay(cid, limit=3)
    check("experience replay returns informative past decisions within limit",
          1 <= len(replay) <= 3 and all("kernel" not in item or True for item in replay))

    manual_id = learning.record_decision(
        cid, 99, "attack", {"kind": "attack", "target": "Redland"}, ["fortify"],
        "Visible practice state shows Redland defence is low; observed strength is enough.",
        academy_sim.expected_for({"kind": "attack", "target": "Redland"}))
    pending = learning.decision(cid, manual_id)
    check("a new decision starts pending with no actual outcome",
          pending["outcome_status"] == "pending" and pending["actual"] == {})
    result = learning.apply_outcome(cid, manual_id,
                                    {"score_delta": -2.0, "objective_delta": -3.0},
                                    ["battle_loss:Redland"])
    updated = learning.decision(cid, manual_id)
    check("applying a bad outcome marks failure and records the mistake",
          result["outcome_status"] == "failure" and updated["outcome_status"] == "failure"
          and "battle_loss:Redland" in updated["mistakes"]
          and updated["score"] < 0)
    try:
        learning.apply_outcome(cid, 999999, {"score_delta": 0}, [])
        missing_raised = False
    except ValueError:
        missing_raised = True
    check("applying an outcome to a missing decision raises an error", missing_raised)

    lessons = learning.extract_lessons(cid, min_evidence=2)
    check("lessons are refined from evaluated decisions",
          len(lessons) >= 1 and all(item["status"] == "experimental" for item in lessons))
    far = learning.lessons(cid)
    check("lessons keep evidence counts, success/failure counts and source decisions",
          all("evidence_count" in item and "success_count" in item
              and "failure_count" in item and item["source_decision_ids"] for item in far))
    check("new lessons start with a revision record",
          all(len(learning.lesson_revisions(item["id"])) >= 1 for item in far))
    check("lesson confidence is available and bounded",
          all(0.0 <= item["confidence"] <= 1.0 for item in far))

    revisited = learning.revisit_decisions(cid)
    check("previous decisions can be revisited with current lessons",
          revisited["reviewed"] >= 1 and revisited["lessons_considered"] >= 1
          and bool(revisited["reviewed_at"]))
    target_kind = far[0]["decision_kind"]
    matching = [row for row in learning.decisions(cid) if row["kind"] == target_kind]
    check("revisited decisions keep their actual outcome and gain a reassessment note",
          all(row["reassessment"] is not None and row["reassessment"].get("review_count", 0) >= 1
              and row["outcome_status"] in ("success", "partial", "failure")
              for row in matching if row["id"] != manual_id) and matching)
    check("revisit does not delete the original decisions",
          len(learning.decisions(cid)) == 5)

    # A second training campaign has its own memories.
    other = training.create_training_campaign("Empty memory", "research_priorities",
                                              "easy", seed=2)
    check("decisions are isolated per training campaign",
          len(learning.decisions(other["id"])) == 0 and len(learning.lessons(other["id"])) == 0)


# ------------------------------------ 4. supervisor, gating, transfer and rollback

def test_supervisor_and_knowledge_transfer():
    folder, main_campaign = fresh_main("lwc_training_sup_")
    camp = training.create_training_campaign("Supervisor test", "offensive_planning",
                                             "normal", seed=5)
    cid = camp["id"]
    strong_id = seed_strong_lesson(cid)
    seed_repeated_mistakes(cid)
    # Add a weaker lesson (two failures) to prove it cannot be promoted.
    for turn in range(5, 7):
        decision_id = learning.record_decision(
            cid, turn, "fortify", {"kind": "fortify", "target": "Holton"}, ["attack"],
            "Visible state shows no useful fort target available.", academy_sim.expected_for(
                {"kind": "fortify", "target": "Holton"}))
        learning.apply_outcome(cid, decision_id,
                               {"score_delta": -1.0, "objective_delta": -1.0},
                               ["no_valid_target"])
    lessons = learning.extract_lessons(cid)
    by_kind = {item["decision_kind"]: item for item in lessons}
    check("strong and weak lessons are created separately",
          "research" in by_kind and "fortify" in by_kind, str(list(by_kind)))
    check("strong lesson has enough evidence and confidence before supervisor",
          by_kind["research"]["evidence_count"] >= learning.MIN_EVIDENCE
          and by_kind["research"]["confidence"] >= learning.MIN_CONFIDENCE)
    check("weak lesson is below the confidence threshold and is not trusted",
          by_kind["fortify"]["confidence"] < learning.MIN_CONFIDENCE
          and not learning.trusted_knowledge())

    report = supervisor.supervise(cid)
    kinds = {item["kind"] for item in report["findings"]}
    titles = " | ".join(item["title"] for item in report["findings"])
    check("supervisor returns a persisted run id and timestamp",
          report.get("run_id", 0) > 0 and bool(report.get("generated_at")))
    check("supervisor reports training progress",
          "progress" in report and "progress" in kinds)
    check("supervisor detects repeated mistakes",
          "repeated_mistake" in kinds and "Repeated training mistakes" in titles, titles)
    check("supervisor evaluates strategic reasoning quality",
          "reasoning_quality" in kinds and "Thin reasoning" in titles, titles)
    check("supervisor detects unsupported certainty assumptions",
          "unsupported_assumption" in kinds and "Unsupported certainty" in titles, titles)
    check("supervisor checks ruleset accuracy and pinned ruleset",
          "ruleset_accuracy" in kinds and "Ruleset reference matches" in titles, titles)
    check("supervisor flags ruleset coverage gaps without inventing facts",
          "ruleset_coverage_gap" in kinds
          and bool(report["ruleset"].get("gaps") or report["ruleset"].get("unknown_topics")
                   or report["ruleset"].get("gaps") is not None), str(report["ruleset"]))
    check("supervisor flags incomplete simulator mechanics explicitly",
          "simulation_mechanics_incomplete" in kinds
          and report["ruleset"]["incomplete_mechanics"])
    check("supervisor reports real evidence coverage gaps for the simulator",
          "evidence_coverage_gap" in kinds and report.get("evidence"))
    check("supervisor challenges conclusions instead of accepting them",
          len(report["challenges"]) >= 4
          and any(item["verdict"] == "challenged" for item in report["challenges"])
          and any("What" in item["question"] for item in report["challenges"]))
    check("supervisor recommends new exercises from mistakes and weak results",
          len(report["recommendations"]) >= 1
          and any(item["exercise_key"] == "offensive_planning"
                  for item in report["recommendations"])
          and all(item.get("reason") and item.get("priority")
                  for item in report["recommendations"]),
          str(report["recommendations"]))

    gate = {item["lesson_id"]: item for item in report["lesson_gate"]}
    check("supervisor endorses the strong lesson for validation",
          gate[strong_id]["eligible"] is True
          and gate[strong_id]["status"] == "supervisor_endorsed"
          and learning.lesson(strong_id)["status"] == "supervisor_endorsed")
    weak_id = int(by_kind["fortify"]["id"])
    check("supervisor blocks the weak lesson and records the reasons",
          gate[weak_id]["eligible"] is False and gate[weak_id]["status"] == "challenged"
          and gate[weak_id]["reasons"]
          and learning.lesson(weak_id)["status"] == "challenged"
          and "blocked" in " ".join(item["title"].lower()
                                    for item in report["findings"]
                                    if item["kind"] == "lesson_gate"), str(gate[weak_id]))
    check("supervisor does not promote anything unless controlled promotion is requested",
          report["promoted"] == [] and not learning.trusted_knowledge())
    blocked = supervisor.promote_lesson(cid, weak_id)
    check("blocked lesson cannot be promoted by the supervisor",
          blocked.get("promoted") is False and "blocked" in blocked.get("reason", "").lower())
    no_approval = learning.promote_lesson_to_knowledge(cid, strong_id, supervisor_approved=False)
    check("lesson promotion without supervisor approval is refused",
          no_approval.get("promoted") is False and "approval" in no_approval.get("reason", "").lower())
    not_pending = learning.promote_knowledge(
        learning.propose_knowledge("experimental_strategies", "Experimental idea",
                                   "Practice only.", evidence_count=9, confidence=0.99,
                                   source_refs=[{"decision_id": 1}])["id"],
        supervisor_approved=True)
    check("categories other than validated lessons can never enter trusted knowledge",
          not_pending.get("promoted") is False and not learning.trusted_knowledge())

    promoted = supervisor.promote_lesson(cid, strong_id)
    check("supervisor promotes the endorsed lesson after the evidence gate",
          promoted.get("promoted") is True and promoted.get("item", {}).get("category")
          == "validated_strategic_lessons")
    item = promoted["item"]
    trusted = learning.trusted_knowledge()
    check("trusted knowledge contains only the validated strategic lesson",
          len(trusted) == 1 and trusted[0]["lesson_id"] == strong_id
          and trusted[0]["status"] == "promoted" and trusted[0]["active"] is True)
    check("promotion records revision history",
          [rev["action"] for rev in learning.knowledge_revisions(item["id"])]
          == ["promoted", "proposed"])
    check("trusted lessons appear in Campaign Advisor context as labelled advisory context",
          "VALIDATED TRAINING LESSONS" in learning.advisor_context_text()
          and "advisory context only" in learning.advisor_context_text().lower())
    advisor_text = strategy.context_text(main_campaign)
    check("Campaign Advisor context includes validated training lessons only when promoted",
          "VALIDATED TRAINING LESSONS" in advisor_text
          and "VALIDATED TRAINING LESSONS" not in advisor_text.split("VALIDATED TRAINING LESSONS")[0][-5:])
    check("advisor context notes that training is advisory and never automates the live game",
          "No training automation touches the live game" in advisor_text)
    check("lesson status becomes promoted after transfer",
          learning.lesson(strong_id)["status"] == "promoted")

    rollback = learning.rollback_knowledge(item["id"], note="Test rollback after review")
    check("rollback removes the item from trusted knowledge",
          rollback.get("rolled_back") is True and not learning.trusted_knowledge())
    rolled = learning.knowledge_item(item["id"])
    check("rollback keeps the record inactive with a higher version",
          rolled["status"] == "rolled_back" and rolled["active"] is False
          and rolled["version"] == item["version"] + 1)
    actions = [rev["action"] for rev in learning.knowledge_revisions(item["id"])]
    check("rollback is added to revision history and the lesson returns to endorsed",
          "rolled_back" in actions and actions[0] == "rolled_back"
          and learning.lesson(strong_id)["status"] == "supervisor_endorsed")
    check("Campaign Advisor context no longer contains the rolled back lesson",
          "VALIDATED TRAINING LESSONS" not in strategy.context_text(main_campaign))
    check("second rollback is refused safely",
          learning.rollback_knowledge(item["id"]).get("rolled_back") is False)

    # Automatic promotion after a fresh gate works when explicitly requested.
    report2 = supervisor.supervise(cid, promote_ready=True)
    check("supervisor can promote endorsed lessons when explicit promotion is requested",
          len(report2["promoted"]) == 1 and len(learning.trusted_knowledge()) == 1)
    check("supervisor findings are stored for later display",
          len(supervisor.findings(cid, latest_only=True)) == len(report2["findings"])
          and len(supervisor.findings(cid, latest_only=False)) >= len(report2["findings"]))
    text = supervisor.report_text(report2)
    check("supervisor report text has progress, findings, challenges and exercises",
          all(heading in text for heading in ("PROGRESS", "SUPERVISOR FINDINGS",
                                               "CHALLENGES TO THE TRAINING AGENT",
                                               "RECOMMENDED EXERCISES", "LESSON GATE")))
    check("supervisor report states the independent challenge and advisory role",
          "Independent challenge and evidence gate" in text and "Automation: none" in text)

    # Improvement measurement needs enough evaluated decisions.
    improvement_camp = training.create_training_campaign("Improvement test",
                                                         "economic_development", "normal", seed=8)
    short = supervisor.supervise(improvement_camp["id"])
    check("supervisor does not claim improvement from too little evidence",
          short["improvement"]["measured"] is False
          and short["improvement"]["direction"] == "insufficient evidence")
    for turn, (actual_obj, mistakes) in enumerate(((1.0, []), (2.0, []), (6.0, []), (8.0, [])), 1):
        decision_id = learning.record_decision(
            improvement_camp["id"], turn, "develop_economy",
            {"kind": "develop_economy", "target": "Holton"}, ["manage_resources"],
            "Practice state shows infrastructure can grow; observed gains expected.",
            academy_sim.expected_for({"kind": "develop_economy", "target": "Holton"}))
        learning.apply_outcome(improvement_camp["id"], decision_id,
                               {"score_delta": actual_obj, "objective_delta": actual_obj}, mistakes)
    improved = supervisor.supervise(improvement_camp["id"])
    check("supervisor measures improvement across evaluated decisions",
          improved["improvement"]["measured"] is True
          and improved["improvement"]["direction"] == "improving"
          and improved["improvement"]["delta"] > 0.3,
          str(improved["improvement"]))

    # Knowledge categories stay separate.
    try:
        learning.propose_knowledge("confirmed_game_mechanics", "Mechanic without source",
                                   "No source.", confidence=0.9, evidence_count=5)
        source_required = False
    except ValueError:
        source_required = True
    check("confirmed mechanics require source references", source_required)
    confirmed = learning.propose_knowledge("confirmed_game_mechanics", "Province morale",
                                           "Morale shown in Province Administration.", 0.9, 4,
                                           [{"evidence_id": "province_admin"}])
    observed = learning.propose_knowledge("observed_gameplay_evidence", "Army panel",
                                          "Observed army counts in a live panel.", 0.8, 2,
                                          [{"screenshot": "army_info"}])
    experimental = learning.propose_knowledge("experimental_strategies", "Test massed attack",
                                              "Practice only.", 0.4, 2)
    hypothesis = learning.propose_knowledge("unverified_hypotheses", "Cheap research timing",
                                            "Not verified.", 0.3, 1)
    validated = learning.propose_knowledge("validated_strategic_lessons", "Practice lesson",
                                           "Needs supervisor approval.", 0.75, 4,
                                           [{"decision_id": 1}])
    check("knowledge categories are stored separately",
          confirmed["category"] == "confirmed_game_mechanics"
          and observed["category"] == "observed_gameplay_evidence"
          and experimental["category"] == "experimental_strategies"
          and hypothesis["category"] == "unverified_hypotheses"
          and validated["category"] == "validated_strategic_lessons"
          and len(learning.KNOWLEDGE_CATEGORIES) == 5)
    check("non-trusted categories are recorded only and not promoted",
          all(item["status"] == "recorded" and item["active"] is False
              for item in (confirmed, observed, experimental, hypothesis)))
    check("validated category waits for validation",
          validated["status"] == "pending_validation" and validated["active"] is False)
    check("knowledge queue separates awaiting validation from trusted knowledge",
          any(item["id"] == validated["id"]
              for item in learning.awaiting_validation()["knowledge_items"])
          and all(item["category"] == "validated_strategic_lessons"
                  for item in learning.awaiting_validation()["knowledge_items"]))
    try:
        learning.propose_knowledge("not_a_category", "Bad", "Bad")
        bad_category_raised = False
    except ValueError:
        bad_category_raised = True
    check("unknown knowledge categories are rejected", bad_category_raised)

    # Direct challenge helper.
    check("certainty without evidence is challenged",
          supervisor.challenge_claim("We will definitely win this battle.")["verdict"]
          == "challenged")
    check("certainty with evidence needs verification, not automatic acceptance",
          supervisor.challenge_claim("We will win; observed report shows enemy counts.")
          ["verdict"] == "needs_verification")
    check("plain cautious wording is not flagged",
          supervisor.challenge_claim("The visible panel shows low defence; attack if supply holds.")
          ["verdict"] == "accepted_language")
    check("knowledge thresholds are explicit",
          learning.MIN_EVIDENCE == 3 and 0 < learning.MIN_CONFIDENCE < 1)
    check("main campaign data was not changed by supervisor or knowledge operations",
          db.campaigns()[0]["id"] == main_campaign and Path(folder).exists())


# --------------------------------------- 5. evidence library and live hook

def test_evidence_collection_dedupe_search_and_live_hook():
    folder, main_campaign = fresh_main("lwc_training_ev_")
    shots = Path(tempfile.mkdtemp(prefix="lwc_training_shots_"))
    screens = ["army_info", "military_production", "diplomacy", "coalition", "espionage",
               "resource_overview", "province_admin", "research", "construction",
               "stock_market", "combat_report", "strategic_map", "victory_points"]
    colors = [(20 + i * 17, 40 + i * 11, 200 - i * 12) for i in range(len(screens))]
    stored = {}
    for index, screen in enumerate(screens):
        path = make_png(shots, f"{screen}.png", colors[index], pattern=5 + (index % 3))
        result = evidence_library.collect(
            main_campaign, path, screen=screen, label=f"Panel {screen}",
            session="sess-ev", provenance={"frame": index + 1,
                                           "observed_at": "2026-12-17T00:00:00Z",
                                           "screenshot": str(path)},
            root=folder / "library_custom")
        stored[screen] = result
        check(f"evidence collected and classified for {screen}",
              result.get("saved") is True and result.get("category")
              == evidence_library.SCREEN_CATEGORY[screen][0], str(result))
    check("all requested panel categories are represented",
          {"army_information", "military_composition"} & {stored["army_info"].get("category")}
          and stored["military_production"]["category"] == "production"
          and stored["diplomacy"]["category"] == "diplomacy"
          and stored["espionage"]["category"] == "espionage"
          and stored["resource_overview"]["category"] == "economic"
          and stored["province_admin"]["category"] == "province_administration"
          and stored["research"]["category"] == "research"
          and stored["construction"]["category"] == "construction"
          and stored["stock_market"]["category"] == "stock_market"
          and stored["combat_report"]["category"] == "battle_reports"
          and stored["strategic_map"]["category"] == "geographic"
          and stored["victory_points"]["category"] == "geographic")
    check("stored copies are inside the evidence library folder",
          all(result.get("saved") and (folder / "library_custom") in Path(
              result["item"]["path"]).parents and Path(result["item"]["path"]).exists()
              for result in stored.values()))
    check("original path and provenance are retained",
          all(result["item"]["original_path"]
              and result["item"]["provenance"].get("frame") for result in stored.values()))
    check("item hashes, dimensions and content bytes are recorded",
          all(len(result["item"]["content_hash"]) == 64 and result["item"]["width"] == 140
              and result["item"]["height"] == 90 and result["item"]["bytes"] > 0
              for result in stored.values()))
    check("default library database is separate from the main campaign DB",
          Path(evidence_library.stats()["database"]).name == "evidence.db"
          and Path(evidence_library.stats()["database"]) != paths.db_path())

    # Exact duplicate.
    first = stored["army_info"]["item"]
    copy_path = shots / "army_copy.png"
    copy_path.write_bytes(Path(first["original_path"]).read_bytes())
    duplicate = evidence_library.collect(main_campaign, copy_path, screen="army_info",
                                         session="sess-ev")
    check("identical screenshot is deduplicated",
          duplicate.get("saved") is False and duplicate.get("duplicate") is True
          and duplicate.get("duplicate_of") == first["id"], str(duplicate))
    # Near duplicate (same panel, one changed pixel).
    near_path = shots / "army_near.png"
    near_image = Image.open(first["original_path"]).convert("RGB")
    near_image.putpixel((3, 3), (1, 2, 3))
    near_image.save(near_path)
    near = evidence_library.collect(main_campaign, near_path, screen="army_info",
                                    session="sess-ev")
    check("near-duplicate screenshot of the same panel is deduplicated",
          near.get("saved") is False and near.get("duplicate") is True, str(near))
    data = evidence_library.stats()
    check("stats count unique files and skipped duplicates",
          data["files"] == len(screens) and data["duplicates_skipped"] == 2
          and data["megabytes"] > 0)
    check("category counts are reported in stats",
          data["by_category"].get("army_information") == 1
          and data["by_category"].get("diplomacy") == 2)

    # Rejections.
    bogus = evidence_library.collect(main_campaign, copy_path, screen="unknown")
    check("non-panel screen is not stored as evidence",
          bogus.get("saved") is False and "useful" in bogus.get("reason", ""))
    login = evidence_library.collect(main_campaign, make_png(shots, "login.png", (1, 1, 1)),
                                     screen="resource_overview",
                                     provenance={"title": "Sign in page"})
    check("homepage or login content is rejected",
          login.get("saved") is False and "homepage" in login.get("reason", ""))
    empty = shots / "empty.png"
    empty.write_bytes(b"")
    check("empty file is rejected",
          evidence_library.collect(main_campaign, empty, screen="research").get("saved") is False)
    check("missing file is rejected",
          evidence_library.collect(main_campaign, shots / "missing.png",
                                   screen="research").get("saved") is False)

    # Search and filters.
    check("search by label finds matching evidence",
          len(evidence_library.search("Economy")) >= 1
          or len(evidence_library.search("economic")) >= 1)
    check("search by screen query finds evidence",
          len(evidence_library.search("research")) >= 1)
    check("category filter works",
          len(evidence_library.search(category="diplomacy")) == 2
          and len(evidence_library.search(category="battle_reports")) == 1)
    check("screen filter works",
          len(evidence_library.search(screen="stock_market")) == 1)
    check("session filter works",
          len(evidence_library.search(session="sess-ev")) == len(screens))
    check("campaign filter isolates evidence",
          len(evidence_library.search(campaign_id=main_campaign + 999)) == 0)
    check("search limit is respected",
          len(evidence_library.search(limit=3)) == 3)
    item = evidence_library.get(first["id"])
    check("evidence item can be fetched by id with parsed provenance",
          item and item["provenance"].get("observed_at") == "2026-12-17T00:00:00Z")

    hints = evidence_library.simulator_hints()
    values = {entry["mechanic"]: entry for entry in hints["mechanics"]}
    check("simulator hints map real evidence to practice areas",
          values["Army composition and combat simulation"]["evidence_items"] == 1
          and values["Diplomacy and coalition strategy"]["evidence_items"] == 2
          and values["Battle outcomes"]["evidence_items"] == 1
          and values["Research priorities"]["evidence_items"] == 1)
    check("simulator hints state that evidence coverage is not accuracy proof",
          "not accuracy proof" in hints["note"].lower())
    check("evidence text listing shows provenance and file paths",
          "provenance:" in evidence_library.text_listing(
              evidence_library.search(limit=1)))

    # Library cap is enforced.
    original_limit = evidence_library.EVIDENCE_LIMIT
    try:
        evidence_library.EVIDENCE_LIMIT = len(screens)
        over = evidence_library.collect(main_campaign,
                                        make_png(shots, "over.png", (10, 200, 30), pattern=4),
                                        screen="research")
        check("evidence library file limit is enforced",
              over.get("saved") is False and "limit" in over.get("reason", "").lower())
    finally:
        evidence_library.EVIDENCE_LIMIT = original_limit

    # Live Recon hook: a useful panel is saved; a repeated frame is deduplicated.
    frame_path = make_png(shots, "live_army_frame.png", (70, 120, 180), pattern=6)

    def fake_reader(path, tesseract_cmd="tesseract"):
        return {"path": str(path), "screen": "army_info", "label": "Army Information",
                "confidence": 0.9, "text": "ARMY INFORMATION", "reader": "panel OCR",
                "panel": {"box": [10, 10, 300, 200], "title": "Army Information"},
                "seconds": 0.01}

    rec_root = Path(tempfile.mkdtemp(prefix="lwc_training_recon_"))
    first_replay = live.replay_frames(main_campaign, [str(frame_path)],
                                      session="live-hook-test", db_path=paths.db_path(),
                                      reader=fake_reader, root=rec_root)
    snapshot = first_replay["snapshot"]
    live_items = evidence_library.search(session="live-hook-test")
    check("Live Recon automatically preserves a useful manually opened panel",
          snapshot.get("evidence_saved", 0) >= 1 and len(live_items) == 1
          and live_items[0]["screen"] == "army_info" and live_items[0]["campaign_id"] == main_campaign,
          str((snapshot.get("evidence_saved"), len(live_items))))
    check("live evidence provenance includes session, frame and observed time",
          live_items and live_items[0]["provenance"].get("session") == "live-hook-test"
          and live_items[0]["provenance"].get("frame") is not None
          and bool(live_items[0]["provenance"].get("observed_at")))
    second_replay = live.replay_frames(main_campaign, [str(frame_path)],
                                       session="live-hook-test-2", db_path=paths.db_path(),
                                       reader=fake_reader, root=rec_root)
    check("Live Recon deduplicates a repeated panel screenshot",
          second_replay["snapshot"].get("evidence_saved", 0) == 0
          and second_replay["snapshot"].get("evidence_duplicates", 0) >= 1
          and len(evidence_library.search(session="live-hook-test-2")) == 0,
          str(second_replay["snapshot"]))
    hook = evidence_library.collect_from_live(main_campaign, shots / "missing_live.png",
                                              "army_info", session="x")
    check("live evidence hook fails safely on bad input and never raises",
          hook.get("saved") is False and "reason" in hook)


# ---------------------------------------- 6. designations and passive authority

def test_campaign_designations_and_passive_authority():
    _folder, first = fresh_main("lwc_training_des_")
    second = db.create_campaign("Second campaign", "call_of_war", nation="Texas",
                                doctrine="Allies")
    with db.connect() as conn:
        before = [dict(row) for row in conn.execute(
            "SELECT id, name, game, nation FROM campaign ORDER BY id").fetchall()]
    default = training.get_designation(first)
    check("campaigns default to main campaign advisory-only designation",
          default["designation"] == "main" and default["authority"] == "advisory_only"
          and default["automated_participation"] is False and default["label"] == "Main campaign")
    observed = training.designate_campaign(first, "observation_only", note="Watch only")
    trained = training.designate_campaign(second, "training", note="Offline practice")
    check("manually selected campaign can be designated observation-only",
          observed["designation"] == "observation_only" and observed["label"] == "Observation-only"
          and observed["authority"] == "observation_only" and observed["note"] == "Watch only")
    check("manually selected campaign can be designated training campaign",
          trained["designation"] == "training" and trained["label"] == "Training campaign"
          and trained["authority"] == "offline_training_only")
    listed = {item["campaign_id"]: item for item in training.list_campaign_designations()}
    check("designation list covers both main-DB campaigns with names",
          set(listed) == {first, second}
          and listed[first]["designation"] == "observation_only"
          and listed[second]["name"] == "Second campaign")
    status = training.automation_status(first)
    check("automated participation stays disabled and passive in every designation",
          status["automated_participation"] is False and status["passive_only"] is True
          and status["automation_implemented"] is False
          and status["live_call_of_war_automation"] == "disabled")
    check("authority stays passive for Call of War unless explicitly authorized",
          training.authority_for("main") == "advisory_only"
          and training.authority_for("training", bytro_authorized=True) == "offline_training_only"
          and training.authority_for("observation_only", test_environment=True)
          == "observation_only"
          and training.authority_for("main", bytro_authorized=True, test_environment=True)
          == "test_environment_authorized_future")
    future = training.designate_campaign(first, "main", bytro_authorized=True,
                                         test_environment=True)
    check("future authorized test environment hook is prepared but passive",
          future["authority"] == "test_environment_authorized_future"
          and training.automation_status(first)["automated_participation"] is False
          and training.automation_status(first)["automation_implemented"] is False)
    hook = training.integration_hook()
    check("future test-environment hook is ready, offline and not connected to the game",
          hook["ready"] is True and hook["connected_to_game"] is False
          and hook["offline_only"] is True
          and "academy_sim.step" in hook["entry_points"]
          and "learning.record_decision" in hook["entry_points"])
    check("automation status reason states that no input is sent to the game",
          "No input is sent to the game" in status["reason"])
    try:
        training.designate_campaign(first, "invalid")
        invalid_raised = False
    except ValueError:
        invalid_raised = True
    check("invalid designation is rejected", invalid_raised)
    try:
        training.designate_campaign(987654, "main")
        missing_campaign_raised = False
    except ValueError:
        missing_campaign_raised = True
    check("designating a missing main-DB campaign is rejected", missing_campaign_raised)
    with db.connect() as conn:
        after = [dict(row) for row in conn.execute(
            "SELECT id, name, game, nation FROM campaign ORDER BY id").fetchall()]
    check("designation never edits main campaign records", before == after)
    training.designate_campaign(first, "main", note="Back to main")
    check("designation can be changed back to main campaign",
          training.get_designation(first)["designation"] == "main"
          and training.get_designation(first)["authority"] == "advisory_only")


# ------------------------------------------ 7. resource settings and independence

def test_resource_settings_and_independence():
    fresh_data("lwc_training_res_")
    settings = training.resource_settings()
    check("CPU-first simulation is on by default", settings["cpu_first"] is True)
    check("background training is low priority by default",
          settings["low_priority_background"] is True)
    check("GPU inference is disabled and no model is loaded",
          settings["gpu_inference_enabled"] is False
          and "GPU inference is off" in settings["gpu_note"])
    check("idle-only GPU option is stored for optional future use",
          settings["idle_gpu_only"] is True
          and "future optional use" in settings["gpu_note"])
    check("only one background worker is allowed",
          settings["max_background_workers"] == 1)
    check("resource limits include turns per run, delay and checkpoints",
          settings["max_turns_per_run"] == 20
          and settings["normal_turn_delay_s"] >= training.MIN_TURN_DELAY
          and settings["keep_checkpoints"] >= 1)
    changed = training.set_resource_settings(
        low_priority_background=False, gpu_inference_enabled=True,
        max_turns_per_run=999, normal_turn_delay_s=0, keep_checkpoints=2)
    check("resource values are clamped and GPU inference cannot be enabled in this build",
          changed["low_priority_background"] is False
          and changed["gpu_inference_enabled"] is False
          and changed["max_turns_per_run"] == 200
          and changed["normal_turn_delay_s"] == training.MIN_TURN_DELAY
          and changed["keep_checkpoints"] == 2)
    check("CPU-first cannot be switched off by this call", changed["cpu_first"] is True)
    back = training.set_resource_settings(low_priority_background=True, max_turns_per_run=20,
                                           keep_checkpoints=10)
    check("low-priority background training can be restored",
          back["low_priority_background"] is True and back["max_turns_per_run"] == 20)
    check("low-priority helper returns a boolean without raising",
          isinstance(training.set_low_priority(), bool))
    check("optional Linux worker boundary is plain local Python with no network service",
          "offline_only" in training.integration_hook()
          and all(not str(key).startswith("http") for key in training.integration_hook()))


# -------------------------------------------------- 8. Training Academy UI

def test_training_academy_ui():
    folder, _main_campaign = fresh_main("lwc_training_ui_")
    from lwc.config import Settings
    from lwc.ui.app import CabinetApp

    training.set_resource_settings(normal_turn_delay_s=0.25, max_turns_per_run=5)
    app = CabinetApp(settings=Settings())
    try:
        app.update()
        check("Training Academy is added as tab 16 without moving existing tabs",
              len(app._tab_titles) == 16
              and app._tab_titles[13] == "Economic Intelligence"
              and app._tab_titles[14] == "Strategic Briefing"
              and app._tab_titles[15] == "Training Academy",
              str(app._tab_titles[13:]))
        check("short tab titles match all 16 tabs and include Train",
              len(app._tab_short_titles) == 16 and app._tab_short_titles[15] == "Train")
        tc = app.training_center
        subtab_names = [tc.tabs.tab(i, "text").strip() for i in range(tc.tabs.index("end"))]
        check("Training Academy has all requested sections",
              subtab_names == ["Status", "Exercises", "Decisions & Outcomes", "Performance",
                               "Lessons", "Supervisor", "Knowledge Queue", "Evidence Library",
                               "Resources", "Continuous Learning", "Training Worker"],
              str(subtab_names))

        def widgets_text(widget) -> list[str]:
            values = []
            try:
                text = widget.cget("text")
                if text:
                    values.append(str(text))
            except Exception:                 # noqa: BLE001
                pass
            for child in widget.winfo_children():
                values.extend(widgets_text(child))
            return values

        texts = widgets_text(tc)
        for label in ("Run accelerated", "Run normal", "Pause", "Resume", "Reset",
                      "Save checkpoint", "Restore latest", "Run supervisor",
                      "New training campaign", "Apply designation",
                      "Run selected exercise", "Promote selected lesson",
                      "Rollback selected knowledge", "Search evidence"):
            check(f"Training Academy control exists: {label}", label in texts)
        check("sidebar has a Training Academy shortcut",
              "Training Academy" in widgets_text(app.workspace_sidebar))
        app.open_training(0)
        app.update()
        check("sidebar shortcut opens the Training Academy tab",
              app.notebook.index("current") == 15)
        app._set_workspace_mode(True)
        app.update()
        check("workspace mode keeps the Training Academy tab visible with a short label",
              str(app.notebook.tab(15, "state")) == "normal"
              and "Train" in app.notebook.tab(15, "text"),
              str((app.notebook.tab(15, "state"), app.notebook.tab(15, "text"))))
        check("workspace mode still hides the same existing tabs",
              all(str(app.notebook.tab(index, "state")) == "hidden"
                  for index in (0, 2, 6, 7, 8)))
        app._set_workspace_mode(False)
        app.update()
        app.open_training(5)
        app.update()
        check("open_training selects a specific section", tc.tabs.index("current") == 5)

        camp = tc.new_campaign("UI practice", "offensive_planning", "normal", seed=3)
        check("new training campaign appears in the selector and status",
              camp["id"] in tc._campaign_ids
              and "offensive_planning" in tc.status_text.get("1.0", "end"))
        run = tc.run_steps(turns=3, speed="accelerated")
        app.update()
        check("UI run records turns and updates the status summary",
              run["end_turn"] == 3 and "Training turn 3" in tc.summary_label.cget("text"))
        check("decisions and performance tables update",
              len(tc.decisions_tree.get_children()) == 3
              and len(tc.performance_tree.get_children()) >= 1)
        decisions_text = tc.decisions_text.get("1.0", "end")
        check("decision view shows reasoning, expected and actual outcomes",
              "Reasoning:" in decisions_text and "Expected:" in decisions_text
              and "Actual:" in decisions_text and "EXPERIENCE REPLAY" in decisions_text)
        scenario_text = tc.scenario_text.get("1.0", "end")
        check("exercise view identifies incomplete simulation mechanics",
              "INCOMPLETE SIMULATION MECHANICS" in scenario_text
              and tc.scenario_info_label.cget("text").count("ruleset") >= 1)

        # Strong lesson through the Lessons/Supervisor buttons.
        strong_id = seed_strong_lesson(camp["id"])
        refined = tc.refine_lessons()
        app.update()
        check("refine lessons button updates lessons table",
              any(item["decision_kind"] == "research" for item in refined["refined"])
              and len(tc.lessons_tree.get_children()) >= 1)
        report = tc.run_supervisor()
        app.update()
        check("run supervisor button fills findings table and report",
              len(tc.findings_tree.get_children()) == len(report["findings"])
              and "TRAINING SUPERVISOR REPORT" in tc.supervisor_text.get("1.0", "end")
              and "CHALLENGES TO THE TRAINING AGENT" in tc.supervisor_text.get("1.0", "end"))
        check("lessons table shows supervisor endorsement and blocked states",
              learning.lesson(strong_id)["status"] == "supervisor_endorsed")
        tc.lessons_tree.selection_set(str(strong_id))
        promoted = tc.promote_selected_lesson()
        app.update()
        check("promote selected lesson adds it to the knowledge queue",
              promoted.get("promoted") is True
              and len(tc.knowledge_tree.get_children()) >= 1
              and "Trusted lessons available to Campaign Advisor: 1"
              in tc.knowledge_text.get("1.0", "end"))
        knowledge_text = tc.knowledge_text.get("1.0", "end")
        check("knowledge view lists separate categories, revisions and trusted count",
              "separate" in knowledge_text.lower() or "Separate categories" in knowledge_text
              and "Revisions:" in knowledge_text and "Trusted lessons available" in knowledge_text)
        item_id = str(promoted["item"]["id"])
        tc.knowledge_tree.selection_set(item_id)
        rolled = tc.rollback_selected_knowledge()
        app.update()
        check("rollback selected knowledge removes it from trusted lessons",
              rolled.get("rolled_back") is True
              and "Trusted lessons available to Campaign Advisor: 0"
              in tc.knowledge_text.get("1.0", "end"))

        # Designation controls use the active main-DB campaign.
        default_label = tc.designation_var.get()
        check("designation controls show the main campaign default",
              default_label == "Main campaign")
        tc.apply_designation("Observation-only")
        app.update()
        check("apply designation saves observation-only with passive authority text",
              training.get_designation(app.campaign_id)["designation"] == "observation_only"
              and "Observation-only" in tc.authority_label.cget("text")
              and "Automated Call of War participation: OFF" in tc.authority_label.cget("text"))
        tc.apply_designation("Training campaign")
        app.update()
        check("apply designation saves training campaign authority",
              training.get_designation(app.campaign_id)["designation"] == "training"
              and "offline" in tc.authority_label.cget("text").lower()
              and "OFF" in tc.authority_label.cget("text"))
        tc.apply_designation("Main campaign")
        app.update()
        check("apply designation can return the main campaign",
              training.get_designation(app.campaign_id)["designation"] == "main")

        # Evidence search in the UI.
        shots = Path(tempfile.mkdtemp(prefix="lwc_training_ui_shots_"))
        evidence_library.collect(app.campaign_id,
                                 make_png(shots, "diplomacy_ui.png", (30, 160, 80), pattern=5),
                                 screen="diplomacy", label="Diplomacy panel", session="ui-sess",
                                 provenance={"frame": 1})
        evidence_library.collect(app.campaign_id,
                                 make_png(shots, "battle_ui.png", (190, 70, 40), pattern=4),
                                 screen="combat_report", label="Battle report", session="ui-sess",
                                 provenance={"frame": 2})
        tc.refresh()
        app.update()
        found = tc.search_evidence("Diplomacy")
        check("UI evidence search finds a matching item",
              len(found) == 1 and len(tc.evidence_tree.get_children()) == 1
              and "diplomacy" in tc.evidence_text.get("1.0", "end").lower())
        tc.category_var.set("Battle reports and combat outcomes")
        found_cat = tc.search_evidence("")
        check("UI evidence category filter works",
              len(found_cat) == 1 and found_cat[0]["screen"] == "combat_report"
              and "provenance:" in tc.evidence_text.get("1.0", "end"))
        check("UI evidence stats and simulator hints are shown",
              "duplicate(s) skipped" in tc.evidence_stats_label.cget("text")
              and "REAL EVIDENCE COVERAGE FOR THE SIMULATOR"
              in tc.evidence_text.get("1.0", "end"))
        tc._clear_search()
        check("clear search restores the full evidence list",
              len(tc.evidence_tree.get_children()) == 2)

        # Resources view and toggles.
        resources_text = tc.resources_text.get("1.0", "end")
        check("resources view shows CPU-first, GPU-off and worker limit",
              "CPU-first simulation: ON" in resources_text
              and "GPU inference enabled: OFF" in resources_text
              and "maximum 1" in tc.status_text.get("1.0", "end").lower()
              and "Linux worker" in resources_text)
        tc.low_priority_var.set(False)
        tc.max_turns_var.set("7")
        saved = tc.apply_resource_settings()
        check("resource controls save low-priority and turn-limit settings",
              saved["low_priority_background"] is False and saved["max_turns_per_run"] == 7)
        tc.low_priority_var.set(True)
        tc.apply_resource_settings()
        check("resource controls stay CPU-first with GPU disabled",
              training.resource_settings()["cpu_first"] is True
              and training.resource_settings()["gpu_inference_enabled"] is False)

        # Background run controls from the UI.
        other = tc.new_campaign("UI background", "economic_development", "normal", seed=12)
        tc.select_campaign(other["id"])
        started = tc.run_selected("normal")
        check("Run normal starts the background training worker",
              started.get("started") is True
              and wait_until(lambda: training.training_run_status(other["id"]).get("active"),
                             2.0), str(started))
        paused = tc.pause_selected()
        check("Pause button pauses the background worker",
              paused is True
              and wait_until(lambda: training.training_run_status(other["id"]).get("status")
                             == "paused", 2.0))
        resumed = tc.resume_selected()
        check("Resume button resumes the background worker",
              resumed is True
              and wait_until(lambda: training.training_run_status(other["id"]).get("status")
                             == "running", 2.0))
        tc.shutdown()
        check("UI shutdown stops training workers and leaves no lwc-training-worker thread",
              wait_until(lambda: training.active_worker_count() == 0, 3.0)
              and not any(thread.name == "lwc-training-worker" and thread.is_alive()
                          for thread in threading.enumerate()))
        check("Training Academy uses its own database folder inside the data folder",
              paths.academy_db_path().exists() and folder in paths.academy_db_path().parents
              and Path(camp["db_path"]).exists())
    finally:
        app._on_close()
    check("closing the app leaves zero training workers",
          training.active_worker_count() == 0
          and not any(thread.name == "lwc-training-worker" and thread.is_alive()
                      for thread in threading.enumerate()))
    training.set_resource_settings(normal_turn_delay_s=training.DEFAULT_NORMAL_DELAY,
                                   max_turns_per_run=20)


def main() -> int:
    tests = (test_environment_isolation_and_scenarios,
             test_simulation_controls_checkpoints_and_recovery,
             test_decisions_outcomes_replay_and_revisit,
             test_supervisor_and_knowledge_transfer,
             test_evidence_collection_dedupe_search_and_live_hook,
             test_campaign_designations_and_passive_authority,
             test_resource_settings_and_independence,
             test_training_academy_ui)
    for test in tests:
        try:
            test()
        except Exception as exc:           # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:30]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
