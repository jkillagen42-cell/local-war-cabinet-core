"""Open the Training Academy with representative practice data and save screenshots.

Usage: python scripts/training_screenshots.py
Saves docs/training_*.png and docs/workspace_sidebar_training.png.
Uses temporary local databases; no game, network or cloud service is touched.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_training_shots_")
os.environ["LWC_EVIDENCE_DIR"] = tempfile.mkdtemp(prefix="lwc_training_shots_ev_")

from PIL import Image, ImageGrab  # noqa: E402

from lwc import (academy_sim, autonomous, db, evidence_library, learning, supervisor,  # noqa: E402
                 sync, worker_runtime)


def _pump(app, seconds: float = 0.4):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                    # noqa: BLE001
            break
        time.sleep(0.02)


def _shot(app, target: Path) -> bool:
    app.lift()
    app.attributes("-topmost", True)
    app.update_idletasks()
    _pump(app, 0.5)
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    try:
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        image.save(target)
        print(f"saved {target} ({image.size[0]}x{image.size[1]})")
        return True
    except Exception as exc:                 # noqa: BLE001
        print(f"could not capture {target}: {exc}")
        return False
    finally:
        app.attributes("-topmost", False)


def _make_png(folder: Path, name: str, color: tuple, pattern: int) -> Path:
    path = folder / name
    image = Image.new("RGB", (320, 180), color)
    for x in range(0, 320, pattern):
        for y in range(0, 180, pattern):
            image.putpixel((x, y), ((color[0] + x) % 256, (color[1] + y) % 256,
                                    (color[2] + x + y) % 256))
    # Draw a simple panel-like header strip so previews are not flat colour.
    for x in range(20, 300, 8):
        for y in range(14, 28):
            image.putpixel((x, y), (235, 235, 235))
    image.save(path)
    return path


def _seed_evidence(campaign_id: int) -> None:
    folder = Path(tempfile.mkdtemp(prefix="lwc_training_panels_"))
    screens = [
        ("army_info", "Army Information and composition", (38, 70, 105), 9),
        ("military_production", "Military production queues", (70, 82, 60), 11),
        ("diplomacy", "Diplomacy panel", (44, 92, 120), 10),
        ("espionage", "Espionage report", (88, 60, 100), 13),
        ("resource_overview", "Economic information and resources", (50, 105, 70), 12),
        ("province_admin", "Province Administration", (100, 80, 45), 9),
        ("research", "Research priorities", (60, 75, 120), 14),
        ("construction", "Construction queue", (105, 70, 50), 11),
        ("stock_market", "Stock Market", (35, 95, 85), 10),
        ("combat_report", "Battle report", (115, 50, 50), 12),
        ("strategic_map", "Geographic view", (48, 86, 58), 8),
        ("victory_points", "Victory points on map", (96, 96, 45), 13),
    ]
    for index, (screen, label, color, pattern) in enumerate(screens, start=1):
        path = _make_png(folder, f"panel_{index}_{screen}.png", color, pattern)
        evidence_library.collect(
            campaign_id, path, screen=screen, label=label, session="preview-2026-12-17",
            provenance={"frame": index * 3, "observed_at": "2026-12-17T09:15:00+00:00",
                        "screenshot": str(path)},
            root=Path(os.environ["LWC_DATA_DIR"]) / "academy" / "evidence_library")


def _seed_learning(campaign_id: int) -> None:
    # Strong lesson: three evidence-based successful decisions.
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
    # Repeated mistake with unsupported certainty.
    for turn in range(4, 7):
        expected = academy_sim.expected_for({"kind": "attack", "target": "Redland"})
        decision_id = learning.record_decision(
            campaign_id, turn, "attack", {"kind": "attack", "target": "Redland"},
            ["fortify", "train_readiness"],
            "Enemy is weak and we will win; no risk at all.", expected)
        learning.apply_outcome(campaign_id, decision_id,
                               {"score_delta": -3.0, "objective_delta": -4.0,
                                "notes": ["attack failed, agreement guard checked"]},
                               ["battle_loss:Redland"])
    learning.extract_lessons(campaign_id)
    learning.revisit_decisions(campaign_id)
    report = supervisor.supervise(campaign_id)
    strong = next((item for item in report.get("lesson_gate") or []
                   if item.get("eligible")), None)
    if strong:
        supervisor.promote_lesson(campaign_id, strong["lesson_id"])
    # One waiting item for the validation queue.
    learning.propose_knowledge(
        "validated_strategic_lessons", "Practice supply lesson awaiting review",
        "Three practice decisions suggest checking supply before a long attack; "
        "the evidence is not yet enough for trusted knowledge.",
        evidence_count=1, confidence=0.45, source_refs=[{"decision_id": 1}],
        campaign_id=campaign_id)


def main() -> int:
    db.init_db()
    db.create_campaign("Rust Belt Campaign", "call_of_war", nation="Rust Belt",
                       doctrine="Allies")
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.geometry("1320x900+40+20")
    app.deiconify()
    _pump(app, 0.6)
    tc = app.training_center
    docs = ROOT / "docs"
    try:
        camp = tc.new_campaign("Academy practice - offensive", "offensive_planning",
                               "normal", seed=7)
        tc.run_steps(turns=8, speed="accelerated")
        _seed_evidence(app.campaign_id)
        _seed_learning(camp["id"])
        tc.refresh()
        _pump(app, 0.3)
        tc.apply_designation("Main campaign")
        _pump(app, 0.2)
        # One complete continuous-learning cycle with representative views.
        started = autonomous.start_cycle(tc._owner_id(), {
            "train_only_when_idle": False, "iteration_sleep_s": 0.0,
            "base_delay_s": 0.0, "checkpoint_every": 1, "max_cpu_percent": 95.0,
            "max_iterations_per_run": 1, "max_ram_mb": 2048.0})
        deadline = time.time() + 20.0
        while time.time() < deadline:
            cycle = autonomous.get_cycle(started.get("cycle_id") or 0)
            if cycle and cycle.get("status") == "completed":
                break
            _pump(app, 0.1)
        tc.refresh()
        _pump(app, 0.3)

        app.open_training(0)
        _pump(app, 0.4)
        print("campaigns:", len(tc._campaign_ids), "decisions:",
              len(tc.decisions_tree.get_children()), "lessons:",
              len(tc.lessons_tree.get_children()), "knowledge:",
              len(tc.knowledge_tree.get_children()), "evidence:",
              len(tc.evidence_tree.get_children()))
        _shot(app, docs / "training_status.png")
        for index, name in ((1, "training_exercises.png"),
                            (2, "training_decisions.png"),
                            (3, "training_performance.png"),
                            (4, "training_lessons.png"),
                            (5, "training_supervisor.png"),
                            (6, "training_knowledge.png"),
                            (7, "training_evidence.png"),
                            (8, "training_resources.png")):
            app.open_training(index)
            _pump(app, 0.35)
            if index == 4 and tc.lessons_tree.get_children():
                rows = tc.lessons_tree.get_children()
                tc.lessons_tree.selection_set(rows[0])
                _pump(app, 0.15)
            if index == 6 and tc.knowledge_tree.get_children():
                rows = tc.knowledge_tree.get_children()
                tc.knowledge_tree.selection_set(rows[0])
                _pump(app, 0.15)
            if index == 7 and tc.evidence_tree.get_children():
                rows = tc.evidence_tree.get_children()
                tc.evidence_tree.selection_set(rows[0])
                _pump(app, 0.15)
            _shot(app, docs / name)

        # Continuous independent learning views.
        app.open_training(9)
        _pump(app, 0.4)
        for inner_index, name in ((0, "training_continuous.png"),
                                  (1, "training_curriculum.png"),
                                  (2, "training_iterations.png"),
                                  (3, "training_longterm.png"),
                                  (4, "training_worker.png")):
            tc.continuous_inner.select(inner_index)
            tc._refresh_continuous()
            _pump(app, 0.35)
            _shot(app, docs / name)
        tc.continuous_inner.select(0)
        _pump(app, 0.2)

        # Training Worker management section (local authorization and sync peer preview).
        worker_runtime.authorize_worker("preview-worker-token")
        sync.configure_identity("windows-advisor", "campaign_advisor", "PREVIEW-PAIR-CODE")
        sync.authorize_peer("linux-wimblton", "training_worker", "PREVIEW-PAIR-CODE")
        app.open_training(10)
        _pump(app, 0.4)
        tc._refresh_worker()
        _pump(app, 0.3)
        _shot(app, docs / "training_worker_management.png")

        # Workspace sidebar view with the new Training Academy shortcut.
        app._set_workspace_mode(True)
        app.notebook.select(app.workspace_sidebar_tab)
        _pump(app, 0.5)
        _shot(app, docs / "workspace_sidebar_training.png")
        app._set_workspace_mode(False)
        _pump(app, 0.2)
    finally:
        try:
            app._on_close()
        except Exception:                    # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
