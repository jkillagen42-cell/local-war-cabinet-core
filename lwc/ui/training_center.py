"""Training Academy UI.

A complete local control panel for offline strategic practice:
training campaigns, exercises, decisions and outcomes, performance, lessons,
supervisor findings, knowledge validation queue, evidence library and resources.
Nothing here sends input to Call of War. All training uses separate databases.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import simpledialog, ttk

from .. import (academy_sim, autonomous, db, evidence_library, learning, maintenance,
               remote_worker, resource_monitor, supervisor, sync, training, worker_protocol,
               worker_runtime)
from . import widgets

DESIGNATION_LABELS = {
    "main": "Main campaign",
    "training": "Training campaign",
    "observation_only": "Observation-only",
}
DESIGNATION_KEYS = {label: key for key, label in DESIGNATION_LABELS.items()}


class TrainingCenter(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._campaign_ids: list[int] = []
        self._scenario_keys: list[str] = []
        self._category_labels: list[str] = []
        self._last_report: dict | None = None
        self._last_report_campaign: int | None = None
        self._poll_job = None
        self._closed = False
        self.campaign_var = tk.StringVar(value="")
        self.scenario_var = tk.StringVar(value="")
        self.difficulty_var = tk.StringVar(value="normal")
        self.speed_var = tk.StringVar(value="accelerated")
        self.designation_var = tk.StringVar(value="Main campaign")
        self.search_var = tk.StringVar(value="")
        self.category_var = tk.StringVar(value="All categories")
        self.low_priority_var = tk.BooleanVar(value=True)
        self.max_turns_var = tk.StringVar(value="20")
        self.cycle_idle_var = tk.BooleanVar(value=True)
        self.cycle_speed_var = tk.StringVar(value="accelerated")
        self.cycle_cpu_var = tk.StringVar(value="25")
        self.cycle_ram_var = tk.StringVar(value="300")
        self.cycle_daily_var = tk.StringVar(value="60")
        self.cycle_owner_id: int | None = None
        self._cycle_controls_loaded = False
        self._worker_report: dict | None = None
        self._worker_status_cache: dict | None = None
        self._worker_notice = ""
        self._remote_worker_cache: dict | None = None
        self._remote_worker_notice = ""
        self._build()
        self.refresh()

    # ------------------------------------------------------------------ build

    def _cid(self) -> int | None:
        label = self.campaign_var.get()
        try:
            index = list(self.campaign_combo.cget("values")).index(label)
            return self._campaign_ids[index]
        except Exception:                         # noqa: BLE001
            return self._campaign_ids[0] if self._campaign_ids else None

    def _select_campaign(self, campaign_id: int) -> None:
        try:
            index = self._campaign_ids.index(int(campaign_id))
            self.campaign_combo.current(index)
            self.campaign_var.set(self.campaign_combo.cget("values")[index])
        except Exception:                         # noqa: BLE001
            pass

    def _tree(self, parent, columns: list[tuple[str, str, int]],
              height: int = 7) -> ttk.Treeview:
        frame = tk.Frame(parent, bg=widgets.BG)
        frame.pack(fill="both", expand=True, padx=4, pady=(2, 2))
        tree = ttk.Treeview(frame, columns=[key for key, _label, _width in columns],
                            show="headings", height=height)
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=40, anchor="w", stretch=True)
        bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        return tree

    def _new_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _write(self, widget: tk.Text, text: str):
        widgets.set_text(widget, text)
        widget.configure(state="disabled")

    def _build(self):
        top = tk.Frame(self, bg=widgets.BG)
        top.pack(fill="x", pady=(4, 2))
        tk.Label(top, text="TRAINING ACADEMY", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(top, text="  Offline practice only. Separate databases. Nothing is sent to the game.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=4)

        self.summary_label = tk.Label(
            self, text="", bg=widgets.BG, fg=widgets.FG, anchor="w", justify="left",
            wraplength=1250, font=("Segoe UI Semibold", 10))
        self.summary_label.pack(fill="x", pady=(0, 4))

        controls = tk.Frame(self, bg=widgets.BG)
        controls.pack(fill="x", pady=(0, 2))
        tk.Label(controls, text="Training campaign:", bg=widgets.BG, fg=widgets.FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self.campaign_combo = ttk.Combobox(controls, textvariable=self.campaign_var,
                                           state="readonly", width=38, values=[])
        self.campaign_combo.pack(side="left", padx=(0, 4))
        self.campaign_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        ttk.Button(controls, text="New training campaign", style="Accent.TButton",
                   command=self._ask_new_campaign).pack(side="left", padx=3)
        tk.Label(controls, text="Difficulty:", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(8, 2))
        ttk.Combobox(controls, textvariable=self.difficulty_var, state="readonly", width=8,
                     values=list(academy_sim.DIFFICULTIES)).pack(side="left")
        tk.Label(controls, text="Speed:", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(8, 2))
        ttk.Combobox(controls, textvariable=self.speed_var, state="readonly", width=11,
                     values=list(academy_sim.SPEEDS)).pack(side="left")

        run_bar = tk.Frame(self, bg=widgets.BG)
        run_bar.pack(fill="x", pady=(2, 2))
        ttk.Button(run_bar, text="Run accelerated", style="Accent.TButton",
                   command=lambda: self.run_selected("accelerated")).pack(side="left", padx=(0, 3))
        ttk.Button(run_bar, text="Run normal",
                   command=lambda: self.run_selected("normal")).pack(side="left", padx=3)
        ttk.Button(run_bar, text="Pause", command=self.pause_selected).pack(side="left", padx=3)
        ttk.Button(run_bar, text="Resume", command=self.resume_selected).pack(side="left", padx=3)
        ttk.Button(run_bar, text="Reset", command=self.reset_selected).pack(side="left", padx=3)
        ttk.Button(run_bar, text="Save checkpoint",
                   command=self.save_checkpoint_selected).pack(side="left", padx=3)
        ttk.Button(run_bar, text="Restore latest",
                   command=self.restore_latest_selected).pack(side="left", padx=3)
        ttk.Button(run_bar, text="Run supervisor", style="Accent.TButton",
                   command=self.run_supervisor).pack(side="left", padx=3)

        designate = tk.Frame(self, bg=widgets.BG)
        designate.pack(fill="x", pady=(0, 4))
        self.designation_target_label = tk.Label(
            designate, text="Current campaign designation:", bg=widgets.BG, fg=widgets.FG,
            font=("Segoe UI", 9))
        self.designation_target_label.pack(side="left", padx=(0, 4))
        self.designation_combo = ttk.Combobox(
            designate, textvariable=self.designation_var, state="readonly", width=18,
            values=list(DESIGNATION_LABELS.values()))
        self.designation_combo.pack(side="left", padx=(0, 4))
        ttk.Button(designate, text="Apply designation",
                   command=self.apply_designation).pack(side="left", padx=3)
        self.authority_label = tk.Label(
            designate, text="", bg=widgets.BG, fg=widgets.FG_DIM, anchor="w",
            justify="left", wraplength=760, font=("Segoe UI", 9))
        self.authority_label.pack(side="left", padx=6)

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_status(self._new_tab("Status"))
        self._build_exercises(self._new_tab("Exercises"))
        self._build_decisions(self._new_tab("Decisions & Outcomes"))
        self._build_performance(self._new_tab("Performance"))
        self._build_lessons(self._new_tab("Lessons"))
        self._build_supervisor(self._new_tab("Supervisor"))
        self._build_knowledge(self._new_tab("Knowledge Queue"))
        self._build_evidence(self._new_tab("Evidence Library"))
        self._build_resources(self._new_tab("Resources"))
        self._build_continuous(self._new_tab("Continuous Learning"))
        self._build_worker(self._new_tab("Training Worker"))
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self.refresh())

    def _build_status(self, parent):
        self.status_text = widgets.text_block(parent, height=16)
        self.status_text.configure(state="disabled")
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(2, 4))
        for label, action in (
            ("Open exercises", lambda: self.tabs.select(1)),
            ("Open decisions", lambda: self.tabs.select(2)),
            ("Open supervisor", lambda: self.tabs.select(5)),
            ("Open knowledge queue", lambda: self.tabs.select(6)),
            ("Open evidence library", lambda: self.tabs.select(7)),
            ("Open resources", lambda: self.tabs.select(8)),
            ("Open Training Worker", lambda: self.tabs.select(10)),
        ):
            ttk.Button(bar, text=label, command=action).pack(side="left", padx=3)

    def _build_exercises(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        tk.Label(bar, text="Scenario:", bg=widgets.BG, fg=widgets.FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self.scenario_combo = ttk.Combobox(
            bar, textvariable=self.scenario_var, state="readonly", width=44, values=[])
        self.scenario_combo.pack(side="left", padx=(0, 4))
        self.scenario_combo.bind("<<ComboboxSelected>>", lambda _e: self._show_scenario_info())
        ttk.Button(bar, text="Run selected exercise", style="Accent.TButton",
                   command=self.run_exercise).pack(side="left", padx=3)
        tk.Label(parent, text=("Each exercise creates its own training campaign and database. "
                               "Practice results are training signals, not game facts."),
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.scenario_info_label = tk.Label(
            parent, text="", bg=widgets.BG, fg=widgets.FG, anchor="w", justify="left",
            wraplength=1200, font=("Segoe UI", 9))
        self.scenario_info_label.pack(fill="x", padx=4, pady=(0, 2))
        self.scenario_text = widgets.text_block(parent, height=14)
        self.scenario_text.configure(state="disabled")

    def _build_decisions(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Button(bar, text="Revisit decisions with current lessons", style="Accent.TButton",
                   command=self.revisit_selected).pack(side="left", padx=3)
        ttk.Button(bar, text="Extract / refine lessons",
                   command=self.refine_lessons).pack(side="left", padx=3)
        self.decisions_tree = self._tree(parent, [
            ("id", "#", 45), ("turn", "Turn", 50), ("action", "Action", 150),
            ("status", "Outcome", 80), ("score", "Score", 70), ("mistakes", "Mistakes", 220)])
        self.decisions_text = widgets.text_block(parent, height=10)
        self.decisions_text.configure(state="disabled")

    def _build_performance(self, parent):
        self.performance_text = widgets.text_block(parent, height=10)
        self.performance_text.configure(state="disabled")
        self.performance_tree = self._tree(parent, [
            ("exercise", "Exercise", 190), ("campaign", "Campaign", 70),
            ("status", "Result", 80), ("score", "Score", 70), ("turns", "Turns", 55),
            ("target", "Target turns", 85), ("created", "Recorded", 160)], height=7)

    def _build_lessons(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Button(bar, text="Run supervisor gate", style="Accent.TButton",
                   command=self.run_supervisor).pack(side="left", padx=3)
        ttk.Button(bar, text="Promote selected lesson",
                   command=self.promote_selected_lesson).pack(side="left", padx=3)
        ttk.Button(bar, text="Revisit decisions",
                   command=self.revisit_selected).pack(side="left", padx=3)
        tk.Label(parent, text=("Promotion requires supervisor endorsement, at least "
                               f"{learning.MIN_EVIDENCE} decisions, confidence >= "
                               f"{learning.MIN_CONFIDENCE:.2f}, and more successes than failures."),
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.lessons_tree = self._tree(parent, [
            ("id", "#", 45), ("kind", "Decision kind", 150), ("title", "Lesson", 360),
            ("evidence", "Evidence", 70), ("confidence", "Confidence", 80),
            ("status", "Status", 150)])
        self.lessons_text = widgets.text_block(parent, height=9)
        self.lessons_text.configure(state="disabled")

    def _build_supervisor(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Button(bar, text="Run supervisor (challenging review)", style="Accent.TButton",
                   command=self.run_supervisor).pack(side="left", padx=3)
        tk.Label(parent, text=("Independent supervisor. It challenges conclusions, blocks weak "
                               "lessons and recommends exercises. Advisory only."),
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.findings_tree = self._tree(parent, [
            ("severity", "Severity", 80), ("kind", "Area", 180), ("title", "Finding", 520),
            ("created", "Created", 155)], height=5)
        self.supervisor_text = widgets.text_block(parent, height=13)
        self.supervisor_text.configure(state="disabled")

    def _build_knowledge(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Button(bar, text="Rollback selected knowledge", style="Accent.TButton",
                   command=self.rollback_selected_knowledge).pack(side="left", padx=3)
        ttk.Button(bar, text="Refresh", command=self.refresh).pack(side="left", padx=3)
        tk.Label(parent, text=("Knowledge categories stay separate. Only promoted, active, "
                               "supervisor-approved validated strategic lessons reach the "
                               "Campaign Advisor as advisory context. Rollback is reversible."),
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.knowledge_tree = self._tree(parent, [
            ("id", "#", 45), ("category", "Category", 200), ("title", "Title", 330),
            ("status", "Status", 125), ("confidence", "Conf.", 65), ("evidence", "Evidence", 70),
            ("version", "Ver.", 40), ("active", "Active", 55)])
        self.knowledge_text = widgets.text_block(parent, height=10)
        self.knowledge_text.configure(state="disabled")

    def _build_evidence(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        tk.Label(bar, text="Search:", bg=widgets.BG, fg=widgets.FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        ttk.Entry(bar, textvariable=self.search_var, width=26).pack(side="left", padx=(0, 4))
        ttk.Combobox(bar, textvariable=self.category_var, state="readonly", width=34,
                     values=["All categories"]).pack(side="left", padx=(0, 4))
        self.category_combo = bar.winfo_children()[-1]
        ttk.Button(bar, text="Search evidence", style="Accent.TButton",
                   command=lambda: self.search_evidence()).pack(side="left", padx=3)
        ttk.Button(bar, text="Show all", command=self._clear_search).pack(side="left", padx=3)
        tk.Label(parent, text=("Live Recon saves useful manually opened panels with classify, "
                               "dedupe and provenance. No game input is sent."),
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.evidence_stats_label = tk.Label(
            parent, text="", bg=widgets.BG, fg=widgets.FG, anchor="w", justify="left",
            wraplength=1200, font=("Segoe UI Semibold", 9))
        self.evidence_stats_label.pack(fill="x", padx=4, pady=(0, 2))
        self.evidence_tree = self._tree(parent, [
            ("id", "#", 45), ("category", "Category", 170), ("screen", "Screen", 140),
            ("label", "Panel label", 290), ("session", "Session", 120),
            ("created", "Saved", 155)], height=5)
        self.evidence_text = widgets.text_block(parent, height=12)
        self.evidence_text.configure(state="disabled")

    def _build_resources(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Checkbutton(bar, text="Low-priority background training",
                        variable=self.low_priority_var,
                        command=self.apply_resource_settings).pack(side="left", padx=(0, 8))
        tk.Label(bar, text="Max turns per run:", bg=widgets.BG, fg=widgets.FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 3))
        ttk.Entry(bar, textvariable=self.max_turns_var, width=5).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Save resource settings",
                   command=self.apply_resource_settings).pack(side="left", padx=3)
        self.resources_text = widgets.text_block(parent, height=18)
        self.resources_text.configure(state="disabled")

    def _build_continuous(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Button(bar, text="Start continuous training", style="Accent.TButton",
                   command=self.start_continuous).pack(side="left", padx=(0, 3))
        ttk.Button(bar, text="Pause", command=self.pause_continuous).pack(side="left", padx=3)
        ttk.Button(bar, text="Resume", command=self.resume_continuous).pack(side="left", padx=3)
        ttk.Button(bar, text="Stop", command=self.stop_continuous).pack(side="left", padx=3)
        ttk.Button(bar, text="Recover", command=self.recover_continuous).pack(side="left", padx=3)
        ttk.Button(bar, text="Run one iteration",
                   command=self.run_cycle_iteration).pack(side="left", padx=3)
        ttk.Button(bar, text="New long-term campaign",
                   command=self.new_long_term_campaign).pack(side="left", padx=3)
        bar2 = tk.Frame(parent, bg=widgets.BG)
        bar2.pack(fill="x", padx=4, pady=(0, 2))
        ttk.Checkbutton(bar2, text="Train only while idle", variable=self.cycle_idle_var).pack(
            side="left", padx=(0, 8))
        tk.Label(bar2, text="Speed:", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 2))
        ttk.Combobox(bar2, textvariable=self.cycle_speed_var, state="readonly", width=11,
                     values=list(academy_sim.SPEEDS)).pack(side="left", padx=(0, 8))
        for label, var, width in (("Max CPU %:", self.cycle_cpu_var, 5),
                                  ("Max RAM MB:", self.cycle_ram_var, 6),
                                  ("Max daily min:", self.cycle_daily_var, 6)):
            tk.Label(bar2, text=label, bg=widgets.BG, fg=widgets.FG_DIM,
                     font=("Segoe UI", 9)).pack(side="left", padx=(0, 2))
            ttk.Entry(bar2, textvariable=var, width=width).pack(side="left", padx=(0, 6))
        ttk.Button(bar2, text="Save controls", command=self.save_cycle_controls).pack(
            side="left", padx=3)
        ttk.Button(bar2, text="Refresh", command=self.refresh).pack(side="left", padx=3)
        self.cycle_summary_label = tk.Label(
            parent, text="", bg=widgets.BG, fg=widgets.FG, anchor="w", justify="left",
            wraplength=1250, font=("Segoe UI Semibold", 9))
        self.cycle_summary_label.pack(fill="x", padx=4, pady=(0, 2))
        inner = ttk.Notebook(parent)
        inner.pack(fill="both", expand=True, padx=4, pady=(2, 4))
        self.continuous_inner = inner
        frame = tk.Frame(inner, bg=widgets.BG)
        inner.add(frame, text="  Cycle & Metrics  ")
        self.cycle_text = widgets.text_block(frame, height=13)
        self.cycle_text.configure(state="disabled")
        frame = tk.Frame(inner, bg=widgets.BG)
        inner.add(frame, text="  Adaptive Curriculum  ")
        self.curriculum_tree = self._tree(frame, [
            ("scenario", "Scenario", 230), ("difficulty", "Difficulty", 70),
            ("priority", "Priority", 65), ("attempts", "Attempts", 65),
            ("repetitions", "Repetitions", 80), ("best", "Best score", 80),
            ("verdict", "Last verdict", 130), ("failures", "Fails", 50)], height=10)
        self.curriculum_text = widgets.text_block(frame, height=5)
        self.curriculum_text.configure(state="disabled")
        frame = tk.Frame(inner, bg=widgets.BG)
        inner.add(frame, text="  Iterations  ")
        self.iterations_tree = self._tree(frame, [
            ("iteration", "#", 40), ("scenario", "Scenario", 180),
            ("difficulty", "Diff", 55), ("strategy", "Strategy", 90),
            ("verdict", "Supervisor verdict", 130), ("genuine", "Genuine", 60),
            ("changed", "Diff up", 55), ("delta", "Score/Obj delta", 105),
            ("checkpoint", "Checkpoint", 140)], height=11)
        frame = tk.Frame(inner, bg=widgets.BG)
        inner.add(frame, text="  Long-term Campaign  ")
        self.long_term_text = widgets.text_block(frame, height=13)
        self.long_term_text.configure(state="disabled")
        frame = tk.Frame(inner, bg=widgets.BG)
        inner.add(frame, text="  Portable Worker  ")
        wbar = tk.Frame(frame, bg=widgets.BG)
        wbar.pack(fill="x", padx=4, pady=(2, 0))
        ttk.Button(wbar, text="Verify local worker",
                   command=self.verify_local_worker).pack(side="left")
        self.worker_text = widgets.text_block(frame, height=12)
        self.worker_text.configure(state="disabled")

    def _build_worker(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        ttk.Button(bar, text="Authorize worker", style="Accent.TButton",
                   command=self._ask_authorize_worker).pack(side="left", padx=(0, 3))
        ttk.Button(bar, text="Start worker", style="Accent.TButton",
                   command=self.start_worker).pack(side="left", padx=3)
        ttk.Button(bar, text="Pause worker", command=self.pause_worker).pack(side="left", padx=3)
        ttk.Button(bar, text="Resume worker", command=self.resume_worker).pack(side="left", padx=3)
        ttk.Button(bar, text="Stop worker", command=self.stop_worker).pack(side="left", padx=3)
        ttk.Button(bar, text="Recover worker", command=self.recover_worker).pack(side="left", padx=3)
        ttk.Button(bar, text="Verify local worker",
                   command=self.verify_local_worker).pack(side="left", padx=3)
        ttk.Button(bar, text="Refresh", command=self.refresh).pack(side="left", padx=3)
        bar2 = tk.Frame(parent, bg=widgets.BG)
        bar2.pack(fill="x", padx=4, pady=(0, 2))
        ttk.Button(bar2, text="Authorize sync peer",
                   command=self._ask_authorize_peer).pack(side="left", padx=(0, 3))
        ttk.Button(bar2, text="Import sync packages", style="Accent.TButton",
                   command=self.import_sync_packages).pack(side="left", padx=3)
        ttk.Button(bar2, text="Export sync packages",
                   command=self.export_sync_packages).pack(side="left", padx=3)
        ttk.Button(bar2, text="Run retention",
                   command=self.run_retention).pack(side="left", padx=3)
        ttk.Button(bar2, text="Verify worker deployment",
                   command=self.verify_local_worker).pack(side="left", padx=3)
        bar3 = tk.Frame(parent, bg=widgets.BG)
        bar3.pack(fill="x", padx=4, pady=(0, 2))
        tk.Label(bar3, text="Wimblton remote:", bg=widgets.BG, fg=widgets.FG_DIM).pack(
            side="left", padx=(0, 4))
        ttk.Button(bar3, text="Remote status",
                   command=self.refresh_remote_worker).pack(side="left", padx=2)
        ttk.Button(bar3, text="Remote start",
                   command=lambda: self.remote_worker_action("start")).pack(side="left", padx=2)
        ttk.Button(bar3, text="Remote pause",
                   command=lambda: self.remote_worker_action("pause")).pack(side="left", padx=2)
        ttk.Button(bar3, text="Remote resume",
                   command=lambda: self.remote_worker_action("resume")).pack(side="left", padx=2)
        ttk.Button(bar3, text="Remote stop",
                   command=lambda: self.remote_worker_action("stop")).pack(side="left", padx=2)
        ttk.Button(bar3, text="Remote recover",
                   command=lambda: self.remote_worker_action("recover")).pack(side="left", padx=2)
        ttk.Button(bar3, text="Sync with Wimblton now", style="Accent.TButton",
                   command=lambda: self.remote_worker_action("sync")).pack(
            side="left", padx=2)
        tk.Label(parent, text=("Standalone offline worker. Explicit authorization is required. "
                               "No network service is opened; sync uses signed packages in a "
                               "local exchange folder."),
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.worker_summary_label = tk.Label(
            parent, text="", bg=widgets.BG, fg=widgets.FG, anchor="w", justify="left",
            wraplength=1250, font=("Segoe UI Semibold", 9))
        self.worker_summary_label.pack(fill="x", padx=4, pady=(0, 2))
        self.worker_panel_text = widgets.text_block(parent, height=21)
        self.worker_panel_text.configure(state="disabled")

    # ------------------------------------------------------- continuous learning

    def _owner_id(self) -> int:
        if self.cycle_owner_id is not None:
            return int(self.cycle_owner_id)
        campaign = autonomous.ensure_long_term_campaign()
        self.cycle_owner_id = int(campaign["id"])
        return self.cycle_owner_id

    def _cycle_config_from_ui(self, extra: dict | None = None) -> dict:
        def number(var, fallback):
            try:
                return float(var.get())
            except (TypeError, ValueError):
                return fallback
        config = {
            "train_only_when_idle": bool(self.cycle_idle_var.get()),
            "speed": self.cycle_speed_var.get() or "accelerated",
            "max_cpu_percent": number(self.cycle_cpu_var, 25.0),
            "max_ram_mb": number(self.cycle_ram_var, 300.0),
            "max_daily_minutes": number(self.cycle_daily_var, 60.0),
        }
        config.update(extra or {})
        return autonomous.normalize_config(config)

    def _load_cycle_controls(self, force: bool = False) -> None:
        if self._cycle_controls_loaded and not force:
            return
        try:
            cfg = autonomous.get_config(self._owner_id())
        except Exception:                         # noqa: BLE001
            cfg = autonomous.DEFAULT_CONFIG
        self.cycle_idle_var.set(bool(cfg.get("train_only_when_idle")))
        self.cycle_speed_var.set(str(cfg.get("speed") or "accelerated"))
        self.cycle_cpu_var.set(str(cfg.get("max_cpu_percent")))
        self.cycle_ram_var.set(str(cfg.get("max_ram_mb")))
        self.cycle_daily_var.set(str(cfg.get("max_daily_minutes")))
        self._cycle_controls_loaded = True

    def save_cycle_controls(self) -> dict:
        cfg = autonomous.save_config(self._owner_id(), self._cycle_config_from_ui())
        self._refresh_continuous()
        return cfg

    def start_continuous(self, config: dict | None = None) -> dict:
        merged = self._cycle_config_from_ui(config)
        autonomous.save_config(self._owner_id(), merged)
        result = autonomous.start_cycle(self._owner_id(), merged)
        self._refresh_continuous()
        self._schedule_poll()
        return result

    def pause_continuous(self) -> dict:
        result = autonomous.pause_cycle(owner_id=self._owner_id())
        self._refresh_continuous()
        return result

    def resume_continuous(self, config: dict | None = None) -> dict:
        extra = config or self._cycle_config_from_ui()
        result = autonomous.resume_cycle(owner_id=self._owner_id(), config=extra)
        self._refresh_continuous()
        self._schedule_poll()
        return result

    def stop_continuous(self) -> dict:
        result = autonomous.stop_cycle(owner_id=self._owner_id())
        self._refresh_continuous()
        self._schedule_poll()
        return result

    def recover_continuous(self) -> dict:
        result = autonomous.recover_cycles(owner_id=self._owner_id())
        self._refresh_continuous()
        return result

    def run_cycle_iteration(self, config: dict | None = None) -> dict:
        merged = self._cycle_config_from_ui(config)
        merged["train_only_when_idle"] = False
        merged["iteration_sleep_s"] = 0.0
        result = autonomous.run_one_iteration(self._owner_id(), merged)
        self._load_cycle_controls(force=True)
        self.refresh()
        return result

    def new_long_term_campaign(self) -> dict:
        try:
            name = simpledialog.askstring("New long-term campaign",
                                          "Long-term campaign name:", parent=self,
                                          initialvalue="Long-term Campaign")
        except tk.TclError:
            return {}
        if not name:
            return {}
        campaign = autonomous.create_long_term_campaign(name)
        self.cycle_owner_id = int(campaign["id"])
        self._load_cycle_controls(force=True)
        self.refresh()
        return campaign

    def verify_local_worker(self) -> dict:
        report = worker_protocol.verify_local_worker()
        self._worker_report = report
        self._refresh_continuous()
        self._refresh_worker()
        return report

    # ------------------------------------------------------ worker management

    def _ask_authorize_worker(self):
        try:
            value = simpledialog.askstring(
                "Authorize Training Worker",
                "Local worker authorization token (leave empty to generate one):",
                parent=self, show="*")
        except tk.TclError:
            value = ""
        if value is None:
            return
        result = self.authorize_worker(value or None)
        self._worker_notice = ("Worker authorized." if result.get("authorized")
                               else "Worker authorization failed.")
        self._refresh_worker()

    def authorize_worker(self, token: str | None = None, note: str = "") -> dict:
        try:
            result = worker_runtime.authorize_worker(token, note=note)
        except Exception as exc:                  # noqa: BLE001
            result = {"authorized": False, "reason": str(exc)}
        self._worker_notice = ("Worker authorized." if result.get("authorized")
                               else f"Authorization failed: {result.get('reason')}")
        self._refresh_worker()
        return result

    def start_worker(self, config: dict | None = None) -> dict:
        merged = self._cycle_config_from_ui(config)
        if config is None:
            merged["train_only_when_idle"] = False
        result = worker_runtime.start_worker(config=merged)
        if not result.get("started"):
            self._worker_notice = f"Worker did not start: {result.get('reason')}"
        else:
            self._worker_notice = "Training Worker started."
        self._refresh_worker()
        self._schedule_poll()
        return result

    def pause_worker(self) -> dict:
        result = worker_runtime.pause_worker()
        self._worker_notice = "Worker paused." if result.get("paused") else "Worker pause not used."
        self._refresh_worker()
        return result

    def resume_worker(self, config: dict | None = None) -> dict:
        result = worker_runtime.resume_worker(config=config)
        self._worker_notice = "Worker resumed." if result.get("resumed") else "Worker resume failed."
        self._refresh_worker()
        self._schedule_poll()
        return result

    def stop_worker(self) -> dict:
        result = worker_runtime.stop_worker()
        self._worker_notice = "Training Worker stopped." if result.get("stopped") else "Worker still stopping."
        self._refresh_worker()
        return result

    def recover_worker(self, resume: bool = False, config: dict | None = None) -> dict:
        result = worker_runtime.recover_worker(resume=resume, config=config)
        self._worker_notice = f"Recovery checked: {result.get('recovered', 0)} cycle(s)."
        self._refresh_worker()
        return result

    def configure_sync_identity(self, peer_id: str, role: str,
                                pairing_code: str) -> dict:
        try:
            result = sync.configure_identity(peer_id, role, pairing_code)
        except Exception as exc:                  # noqa: BLE001
            result = {"configured": False, "reason": str(exc)}
        self._worker_notice = ("Sync identity configured." if result.get("configured")
                               else f"Sync identity failed: {result.get('reason')}")
        self._refresh_worker()
        return result

    def authorize_sync_peer(self, peer_id: str, role: str, pairing_code: str,
                            note: str = "") -> dict:
        try:
            result = sync.authorize_peer(peer_id, role, pairing_code, note=note)
        except Exception as exc:                  # noqa: BLE001
            result = {"authorized": False, "reason": str(exc)}
        self._worker_notice = ("Sync peer authorized." if result.get("authorized")
                               else f"Sync peer failed: {result.get('reason')}")
        self._refresh_worker()
        return result

    def _ask_authorize_peer(self):
        try:
            peer_id = simpledialog.askstring("Authorize sync peer", "Peer id:", parent=self,
                                             initialvalue="windows-advisor")
            if not peer_id:
                return
            role = simpledialog.askstring("Authorize sync peer",
                                          "Role (campaign_advisor or training_worker):",
                                          parent=self, initialvalue=("campaign_advisor"
                                                                     if peer_id.startswith("windows")
                                                                     else "training_worker"))
            if not role:
                return
            code = simpledialog.askstring("Authorize sync peer",
                                          "Shared pairing code (8+ characters):", parent=self,
                                          show="*")
            if not code:
                return
        except tk.TclError:
            return
        self.authorize_sync_peer(peer_id, role, code)

    def import_sync_packages(self, folder: str | None = None) -> dict:
        try:
            result = sync.import_packages(folder)
            self._worker_notice = (f"Sync import: {result.get('imported', 0)} package(s), "
                                   f"{result.get('quarantined', 0)} quarantined.")
        except Exception as exc:                  # noqa: BLE001
            result = {"imported": 0, "error": str(exc)}
            self._worker_notice = f"Sync import failed: {exc}"
        self._refresh_worker()
        return result

    def export_sync_packages(self, recipient: str = "windows-advisor",
                             folder: str | None = None,
                             evidence_ids: list[int] | None = None) -> dict:
        try:
            result = sync.export_all(recipient, folder, evidence_ids=evidence_ids)
            self._worker_notice = f"Sync export: {result.get('exported', 0)} package(s)."
        except Exception as exc:                  # noqa: BLE001
            result = {"exported": 0, "error": str(exc)}
            self._worker_notice = f"Sync export failed: {exc}"
        self._refresh_worker()
        return result

    def run_retention(self, **overrides) -> dict:
        result = maintenance.run_retention(**overrides)
        self._worker_notice = (f"Retention: archived {result['cycle_iterations'].get('archived', 0)} "
                               f"cycle row(s), moved {result['campaign_files'].get('moved', 0)} "
                               "campaign file(s).")
        self._refresh_worker()
        return result

    def sync_working_folder(self, folder: str | None = None) -> dict:
        """Set the local exchange folder used by sync and imports."""
        target = sync.exchange_dir(folder)
        return {"folder": str(target), "exists": target.exists()}

    # ------------------------------------------- Wimblton remote management

    def refresh_remote_worker(self) -> dict:
        """Fetch the Wimblton worker status over the existing SSH setup."""
        result = remote_worker.remote_worker_status()
        self._remote_worker_cache = result
        self._remote_worker_notice = ("Remote status refreshed." if result.get("ok")
                                      else f"Remote status failed: {result.get('message')}")
        self._refresh_worker()
        return result

    def remote_worker_action(self, action: str) -> dict:
        """Run a Windows-side control action on the Wimblton worker."""
        result = remote_worker.remote_worker_action(action)
        self._remote_worker_cache = result
        ok = bool(result.get("ok"))
        self._remote_worker_notice = (f"Remote action '{action}' completed." if ok
                                      else f"Remote action '{action}' failed: "
                                           f"{result.get('message')}")
        self._refresh_worker()
        return result

    def _refresh_worker(self):
        try:
            status = worker_runtime.worker_status()
            self._worker_status_cache = status
            sync_state = status.get("sync") or {}
            retention = maintenance.retention_status()
            text = worker_runtime.worker_text(status)
            text += "\n\n" + sync.sync_text()
            text += "\n\n" + maintenance.retention_text(retention)
            if self._remote_worker_cache is not None or self._remote_worker_notice:
                text += "\n\n" + remote_worker.remote_worker_text(self._remote_worker_cache)
                if self._remote_worker_notice:
                    text += "\nRemote notice: " + self._remote_worker_notice
            if self._worker_notice:
                text = "NOTICE: " + self._worker_notice + "\n\n" + text
            self._write(self.worker_panel_text, text)
            self.worker_summary_label.configure(
                text=(f"Training Worker: {status.get('availability')} | "
                      f"authorized={'YES' if status.get('authorized') else 'NO'} | "
                      f"worker={status.get('status')} | last sync="
                      f"{status.get('last_sync_at') or 'never'} | awaiting lessons="
                      f"{status.get('validated_lessons_awaiting_import', 0)} | "
                      f"sync peers={sync_state.get('authorized_peers', 0)}"))
        except Exception as exc:                  # noqa: BLE001 - UI must stay usable
            try:
                self.worker_summary_label.configure(
                    text=f"Training Worker refresh issue: {type(exc).__name__}: {exc}")
            except tk.TclError:
                pass

    def _refresh_continuous(self):
        try:
            owner_id = self._owner_id()
            self._load_cycle_controls()
            status = autonomous.cycle_status(owner_id=owner_id)
            cycle = status.get("cycle")
            cycle_id = cycle["id"] if cycle else None
            metrics = autonomous.cycle_metrics(cycle_id=cycle_id, owner_id=owner_id)
            stats = autonomous.system_stats()
            text = autonomous.cycle_text(cycle_id=cycle_id, owner_id=owner_id)
            text += "\n\nMEASURED SYSTEM AND DB METRICS\n"
            text += (f"Process RAM: {stats.get('working_set_mb')} MB (peak "
                     f"{stats.get('peak_working_set_mb')} MB) | CPU time: "
                     f"{stats.get('cpu_seconds')} s | Threads: {stats.get('threads')}\n")
            text += (f"Database total: {stats.get('database', {}).get('total_mb')} MB across "
                     f"{stats.get('database', {}).get('campaign_files')} training DB(s) | "
                     f"Cycle DB growth: {metrics.get('db_growth_mb')} MB\n")
            text += (f"Cycle measured: total CPU {metrics.get('total_cpu_seconds')} s | "
                     f"avg iteration {metrics.get('avg_iteration_s')} s | peak RAM "
                     f"{metrics.get('peak_ram_mb')} MB | checkpoints {metrics.get('checkpoints')} | "
                     f"genuine improvements {metrics.get('genuine_improvements')} | difficulty "
                     f"changes {metrics.get('difficulty_changes')} | lessons recorded "
                     f"{metrics.get('lessons_recorded')} | avg score delta "
                     f"{metrics.get('avg_score_delta')}\n")
            self._write(self.cycle_text, text)
            # Adaptive curriculum tree.
            for item in self.curriculum_tree.get_children():
                self.curriculum_tree.delete(item)
            rows = autonomous.curriculum_rows(owner_id)
            for row in sorted(rows, key=lambda r: (-float(r.get("priority") or 0), r["scenario"])):
                self.curriculum_tree.insert("", "end", values=(
                    row["title"], row["difficulty"], row.get("priority"), row.get("attempts"),
                    row.get("repetitions"), row.get("best_score"),
                    row.get("last_verdict") or "none", row.get("consecutive_failures")))
            self._write(self.curriculum_text, autonomous.curriculum_text(owner_id))
            # Iterations tree.
            for item in self.iterations_tree.get_children():
                self.iterations_tree.delete(item)
            iterations = autonomous.cycle_iterations(cycle_id=cycle_id, limit=20) if cycle_id \
                else autonomous.cycle_iterations(owner_id=owner_id, limit=20)
            for row in reversed(iterations):
                self.iterations_tree.insert("", "end", values=(
                    row.get("iteration"), row.get("scenario"), row.get("difficulty"),
                    row.get("strategy"), row.get("verdict"),
                    "YES" if row.get("genuine_improvement") else "NO",
                    "YES" if row.get("difficulty_changed") else "NO",
                    f"{row.get('score_delta')}/{row.get('objective_delta')}",
                    row.get("checkpoint") or "-"))
            self._write(self.long_term_text, autonomous.long_term_text(owner_id))
            if self._worker_report is None:
                self._worker_report = worker_protocol.verify_local_worker()
            self._write(self.worker_text, worker_protocol.protocol_text(self._worker_report))
            self.cycle_summary_label.configure(
                text=(f"Continuous learning: {cycle['status'] if cycle else 'not started'} | "
                      f"Owner long-term campaign #{owner_id} | workers "
                      f"{status.get('worker_count')} | iterations "
                      f"{cycle['iterations'] if cycle else 0} | {status.get('note')}"))
        except Exception as exc:                  # noqa: BLE001 - UI must stay usable
            try:
                self.cycle_summary_label.configure(
                    text=f"Continuous learning refresh issue: {type(exc).__name__}: {exc}")
            except tk.TclError:
                pass

    # -------------------------------------------------------------- campaign

    def _ask_new_campaign(self):
        try:
            name = simpledialog.askstring("New training campaign",
                                          "Training campaign name:", parent=self,
                                          initialvalue="Academy practice")
        except tk.TclError:
            return
        if not name:
            return
        scenario = self._selected_scenario_key()
        self.new_campaign(name, scenario, self.difficulty_var.get() or "normal")

    def _selected_scenario_key(self) -> str:
        title = self.scenario_var.get()
        try:
            return self._scenario_keys[list(self.scenario_combo.cget("values")).index(title)]
        except Exception:                         # noqa: BLE001
            return self._scenario_keys[0] if self._scenario_keys else "economic_development"

    def _show_scenario_info(self):
        key = self._selected_scenario_key()
        info = academy_sim.scenario_info(key)
        self.scenario_info_label.configure(
            text=f"{info['title']} | {info['category']} | ruleset {info['ruleset_id']} | "
                 f"version {info['version']} | max turns {info.get('override', {}).get('max_turns', academy_sim.DEFAULT_TURNS)}\n"
                 f"Objective: {info['objective']}")
        mechanics = info.get("mechanics") or {}
        incomplete = (info.get("incomplete_mechanics")
                      or mechanics.get("incomplete") or ["none recorded"])
        lines = [f"SCENARIO: {info['title']} ({key})",
                 f"Category: {info['category']}",
                 f"Ruleset: {info['ruleset_id']} | Simulator version: {info['version']}",
                 f"Objective: {info['objective']}",
                 "Initial state: " + ", ".join(info.get("initial_state") or []),
                 "Focus actions: " + ", ".join(info.get("focus_actions") or []),
                 "", "INCOMPLETE SIMULATION MECHANICS (explicitly labelled):",]
        lines.extend("- " + item for item in incomplete)
        if mechanics.get("practice_values"):
            lines.append("")
            lines.append("PRACTICE-ONLY VALUES (not official game numbers):")
            lines.extend("- " + item for item in mechanics.get("practice_values") or [])
        self._write(self.scenario_text, "\n".join(lines))

    def refresh_campaigns(self):
        camps = training.list_training_campaigns()
        if not camps:
            try:
                training.ensure_default_campaign()
                camps = training.list_training_campaigns()
            except Exception:                     # noqa: BLE001
                camps = []
        previous = self._cid()
        self._campaign_ids = []
        values = []
        for camp in camps:
            self._campaign_ids.append(int(camp["id"]))
            values.append(f"#{camp['id']} {camp['name']} - {camp['scenario']} "
                          f"({camp['difficulty']}, turn {camp['turn']})")
        self.campaign_combo.configure(values=values)
        if previous in self._campaign_ids:
            self._select_campaign(previous)
        elif values:
            self.campaign_combo.current(0)
            self.campaign_var.set(values[0])
        else:
            self.campaign_var.set("")

    def new_campaign(self, name: str, scenario: str = "economic_development",
                     difficulty: str = "normal", seed: int | None = None) -> dict:
        camp = training.create_training_campaign(name, scenario, difficulty, seed=seed)
        self._last_report = None
        self.refresh_campaigns()
        self._select_campaign(int(camp["id"]))
        self.refresh()
        return camp

    def select_campaign(self, campaign_id: int) -> None:
        self._select_campaign(campaign_id)
        self.refresh()

    # ------------------------------------------------------------ run controls

    def run_selected(self, speed: str | None = None) -> dict:
        cid = self._cid()
        if cid is None:
            return {"started": False, "reason": "No training campaign."}
        speed = speed or self.speed_var.get() or "accelerated"
        if speed not in academy_sim.SPEEDS:
            speed = "accelerated"
        self.speed_var.set(speed)
        settings = training.resource_settings()
        turns = max(1, int(settings.get("max_turns_per_run", 10)))
        result = training.start_auto_run(cid, turns=turns, speed=speed)
        self._schedule_poll()
        self.refresh()
        return result

    def run_steps(self, turns: int = 3, speed: str = "accelerated") -> dict:
        """Synchronous run for quick UI actions and tests."""
        cid = self._cid()
        if cid is None:
            return {"status": "no campaign"}
        result = training.run_turns(cid, turns=turns, speed=speed)
        self.refresh()
        return result

    def pause_selected(self) -> dict:
        cid = self._cid()
        result = training.request_pause(cid) if cid is not None else {"paused": False}
        self.refresh()
        return result

    def resume_selected(self) -> dict:
        cid = self._cid()
        result = training.resume_training(cid) if cid is not None else {"resumed": False}
        self._schedule_poll()
        self.refresh()
        return result

    def reset_selected(self) -> dict:
        cid = self._cid()
        if cid is None:
            return {}
        result = training.reset_training(cid)
        self._last_report = None
        self.refresh()
        return result

    def save_checkpoint_selected(self) -> dict:
        cid = self._cid()
        if cid is None:
            return {}
        try:
            name = simpledialog.askstring("Save checkpoint", "Checkpoint name:",
                                          parent=self, initialvalue="manual")
        except tk.TclError:
            name = "manual"
        if name is None:
            return {}
        result = training.save_checkpoint(cid, name or "manual")
        self.refresh()
        return result

    def restore_latest_selected(self) -> dict:
        cid = self._cid()
        if cid is None:
            return {}
        try:
            result = training.restore_checkpoint(cid)
        except ValueError as exc:
            self.status_summary(str(exc))
            return {"restored": False, "reason": str(exc)}
        self._last_report = None
        self.refresh()
        return result

    def _schedule_poll(self):
        if self._closed:
            return
        try:
            if self._poll_job:
                self.after_cancel(self._poll_job)
        except (tk.TclError, ValueError):
            pass
        try:
            self._poll_job = self.after(350, self._poll_runs)
        except tk.TclError:
            self._poll_job = None

    def _poll_runs(self):
        self._poll_job = None
        if self._closed:
            return
        try:
            cycle_live = bool(autonomous.cycle_status(owner_id=self.cycle_owner_id).get("active"))
            worker_live = bool(worker_runtime._thread_alive())
            if training.active_worker_count() > 0 or cycle_live or worker_live:
                self._refresh_status()
                self._refresh_resources()
                self._refresh_continuous()
                self._refresh_worker()
                self._schedule_poll()
            else:
                self.refresh()
        except tk.TclError:
            pass

    def shutdown(self):
        self._closed = True
        if self._poll_job:
            try:
                self.after_cancel(self._poll_job)
            except (tk.TclError, ValueError):
                pass
            self._poll_job = None
        try:
            worker_runtime.shutdown_worker(timeout=2.5)
        except Exception:                         # noqa: BLE001
            pass
        try:
            autonomous.shutdown_cycles()
        except Exception:                         # noqa: BLE001
            pass
        try:
            training.shutdown_runs()
        except Exception:                         # noqa: BLE001
            pass

    # -------------------------------------------------------------- exercises

    def run_exercise(self) -> dict:
        key = self._selected_scenario_key()
        info = academy_sim.scenario_info(key)
        difficulty = self.difficulty_var.get()
        if difficulty not in academy_sim.DIFFICULTIES:
            difficulty = "normal"
        camp = self.new_campaign(f"Exercise: {info['title']}", key, difficulty)
        result = self.run_steps(turns=4, speed="accelerated")
        return {"campaign": camp, "result": result}

    # ------------------------------------------------------- decisions/lessons

    def revisit_selected(self) -> dict:
        cid = self._cid()
        if cid is None:
            return {}
        result = learning.revisit_decisions(cid)
        self.refresh()
        return result

    def refine_lessons(self) -> dict:
        cid = self._cid()
        if cid is None:
            return {}
        refined = learning.extract_lessons(cid)
        revisited = learning.revisit_decisions(cid)
        self.refresh()
        return {"refined": refined, "revisit": revisited}

    def run_supervisor(self, promote_ready: bool = False) -> dict:
        cid = self._cid()
        if cid is None:
            return {}
        report = supervisor.supervise(cid, promote_ready=promote_ready)
        self._last_report = report
        self._last_report_campaign = cid
        self.refresh()
        return report

    def promote_selected_lesson(self) -> dict:
        cid = self._cid()
        if cid is None or not self.lessons_tree.selection():
            return {"promoted": False, "reason": "Select a lesson first."}
        lesson_id = int(self.lessons_tree.selection()[0])
        result = supervisor.promote_lesson(cid, lesson_id)
        self.refresh()
        return result

    def rollback_selected_knowledge(self) -> dict:
        if not self.knowledge_tree.selection():
            return {"rolled_back": False, "reason": "Select a knowledge item first."}
        item_id = int(self.knowledge_tree.selection()[0])
        result = learning.rollback_knowledge(item_id)
        self._last_report = None
        self.refresh()
        return result

    # ------------------------------------------------------------- designation

    def apply_designation(self, label: str | None = None,
                          campaign_id: int | None = None) -> dict:
        chosen = label or self.designation_var.get() or "Main campaign"
        key = DESIGNATION_KEYS.get(chosen, chosen)
        if campaign_id is None:
            try:
                campaign_id = int(self.app.campaign_id)
            except Exception:                     # noqa: BLE001
                campaign_id = None
        if campaign_id is None:
            self._set_authority_text("No campaign selected. Select a campaign first.")
            return {"ok": False, "reason": "No campaign selected."}
        try:
            result = training.designate_campaign(campaign_id, key)
        except Exception as exc:                  # noqa: BLE001
            self._set_authority_text(f"Designation failed: {exc}")
            return {"ok": False, "reason": str(exc)}
        self.refresh_designation()
        return result

    def _set_authority_text(self, text: str):
        try:
            self.authority_label.configure(text=text)
        except tk.TclError:
            pass

    def refresh_designation(self) -> dict:
        try:
            campaign_id = int(self.app.campaign_id)
        except Exception:                         # noqa: BLE001
            campaign_id = None
        if campaign_id is None:
            self._set_authority_text("No campaign selected.")
            return {}
        name = ""
        try:
            row = next((item for item in db.campaigns() if int(item["id"]) == campaign_id), None)
            name = row.get("name") if row else ""
        except Exception:                         # noqa: BLE001
            name = ""
        designation = training.get_designation(campaign_id)
        current = (designation or {}).get("designation") or "main"
        label = DESIGNATION_LABELS.get(current, "Main campaign")
        try:
            self.designation_var.set(label)
        except tk.TclError:
            pass
        authority = training.authority_for(current)
        authority_notes = {
            "advisory_only": "Advisory only. Live campaign decisions stay with you.",
            "offline_training_only": "Offline training only. No authority over live campaigns.",
            "observation_only": "Observation only. Records and advises; sends nothing to the game.",
            "test_environment_authorized_future": "Future authorized test environment only.",
        }
        status = training.automation_status(campaign_id)
        self.designation_target_label.configure(
            text=f"Campaign #{campaign_id} {name} - designation:")
        self._set_authority_text(
            f"{label}: {authority_notes.get(authority, authority)} Automated Call of War "
            f"participation: {'ON' if status['automated_participation'] else 'OFF'} (passive only).")
        return designation or {}

    # ----------------------------------------------------------- search evidence

    def _clear_search(self):
        self.search_var.set("")
        self.category_var.set("All categories")
        self.search_evidence()

    def search_evidence(self, query: str | None = None,
                        category_label: str | None = None) -> list[dict]:
        text = self.search_var.get() if query is None else query
        chosen = self.category_var.get() if category_label is None else category_label
        labels = evidence_library.category_labels()
        label_to_category = {label: key for key, label in labels.items()}
        category = label_to_category.get(chosen)
        items = evidence_library.search(query=text, category=category)
        for row in self.evidence_tree.get_children():
            self.evidence_tree.delete(row)
        for item in items:
            self.evidence_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item.get("category") or "", item.get("screen") or "",
                item.get("label") or "", item.get("session") or "",
                item.get("created_at") or ""))
        stats = evidence_library.stats()
        self.evidence_stats_label.configure(
            text=f"Evidence: {stats['files']} file(s), {stats['megabytes']} MB, "
                 f"{stats['duplicates_skipped']} duplicate(s) skipped | Showing {len(items)} item(s) | "
                 f"Library: {stats['folder']}")
        hints = evidence_library.simulator_hints()
        lines = [evidence_library.text_listing(items), "", "REAL EVIDENCE COVERAGE FOR THE SIMULATOR"]
        for item in hints.get("mechanics") or []:
            lines.append(f"- {item['mechanic']}: {item['evidence_items']} item(s) "
                         f"[{item['status']}]")
        lines.append(hints.get("note") or "")
        self._write(self.evidence_text, "\n".join(lines))
        return items

    # ------------------------------------------------------------------ refresh

    def status_summary(self, text: str):
        try:
            self.summary_label.configure(text=text)
        except tk.TclError:
            pass

    def _refresh_evidence_categories(self):
        labels = [label for label in evidence_library.category_labels().values()]
        self._category_labels = ["All categories"] + labels
        try:
            self.category_combo.configure(values=self._category_labels)
            if self.category_var.get() not in self._category_labels:
                self.category_var.set("All categories")
        except tk.TclError:
            pass

    def refresh(self):
        try:
            self.refresh_campaigns()
            self._refresh_scenarios()
            self._refresh_evidence_categories()
            self.refresh_designation()
            self._refresh_status()
            self._refresh_decisions()
            self._refresh_performance()
            self._refresh_lessons()
            self._refresh_supervisor()
            self._refresh_knowledge()
            self.search_evidence()
            self._refresh_resources()
            self._refresh_continuous()
            self._refresh_worker()
        except Exception as exc:                  # noqa: BLE001 - UI must stay usable
            self.status_summary(f"Training Academy refresh issue: {type(exc).__name__}: {exc}")

    def _refresh_scenarios(self):
        if not self._scenario_keys:
            self._scenario_keys = []
            values = []
            for info in academy_sim.scenario_list():
                self._scenario_keys.append(info["key"])
                values.append(f"{info['title']} - {info['category']} ({info['key']})")
            self.scenario_combo.configure(values=values)
            if values:
                self.scenario_combo.current(0)
                self.scenario_var.set(values[0])
        self._show_scenario_info()

    def _refresh_status(self):
        cid = self._cid()
        if cid is None:
            self._write(self.status_text, "No training campaign yet. "
                       "Press 'New training campaign' or open the Exercises tab.")
            return
        camp = training.get_training_campaign(cid)
        if not camp:
            return
        state = training.load_state(cid)
        run = training.training_run_status(cid)
        scenario = academy_sim.scenario_info(camp["scenario"])
        mechanics = (state.get("mechanics") or scenario.get("mechanics") or {})
        if not mechanics.get("incomplete"):
            mechanics = dict(mechanics, incomplete=list(scenario.get("incomplete_mechanics") or []))
        checkpoints = training.list_checkpoints(cid)
        summary = learning.outcome_summary(cid)
        stats = evidence_library.stats()
        self.summary_label.configure(
            text=f"Training turn {state.get('turn', 0)}/{state.get('max_turns', academy_sim.DEFAULT_TURNS)}"
                 f"  |  Objective {float(state.get('objective_progress') or 0):.1f}%"
                 f"  |  Score {float(state.get('score') or 0):.1f}"
                 f"  |  Run: {run.get('status', 'idle')}"
                 f"  |  Decisions: {summary.get('total', 0)}"
                 f"  |  Evidence files: {stats.get('files', 0)}")
        lines = [
            "TRAINING STATUS",
            f"Campaign: #{camp['id']} {camp['name']}",
            f"Scenario: {scenario['title']} ({scenario['key']})",
            f"Category: {scenario['category']} | Difficulty: {camp['difficulty']} | "
            f"Speed mode: {camp.get('speed_mode') or 'normal'}",
            f"Ruleset: {state.get('ruleset_id', scenario['ruleset_id'])} | "
            f"Simulator version: {scenario['version']}",
            f"Database: {camp.get('db_path')}  (separate from the main campaign database)",
            "",
            "OBJECTIVE",
            f"- {scenario['objective']}",
            f"- Progress: {float(state.get('objective_progress') or 0):.1f}% | "
            f"Score: {float(state.get('score') or 0):.1f} | "
            f"Turn: {state.get('turn', 0)}/{state.get('max_turns', academy_sim.DEFAULT_TURNS)}",
            "",
            "RUN STATUS AND CONTROLS",
            f"- Worker: {run.get('status', 'idle')}"
            + (f" ({run.get('speed')}, {run.get('turns')} turns requested)" if run.get("active") else ""),
            f"- Active background workers: {training.active_worker_count()} (maximum 1)",
            "- Use Run accelerated, Run normal, Pause, Resume, Reset, Save checkpoint, "
            "Restore latest.",
            "",
            "CHECKPOINTS AND RECOVERY",
            f"- Stored checkpoints: {len(checkpoints)}"
            + (f" | latest: turn {checkpoints[0]['turn']} ({checkpoints[0]['name']})"
               if checkpoints else ""),
            "- Crash recovery uses the last checkpoint reference in the academy registry.",
            "",
            "ACTIVITY SO FAR",
            f"- Decisions: {summary.get('total', 0)} total, {summary.get('evaluated', 0)} evaluated",
            f"- Outcomes: {summary.get('outcomes')}",
            f"- Mistakes: {summary.get('mistakes') or 'none'}",
            f"- Checkpoints: {len(checkpoints)}",
            f"- Real evidence files in library: {stats.get('files', 0)}",
            "",
            "INCOMPLETE SIMULATION MECHANICS (explicitly labelled)",
        ]
        lines.extend("- " + item for item in mechanics.get("incomplete") or ["none recorded"])
        lines.append("")
        lines.append("Training uses practice-only values where official costs or times are unknown. "
                     "Training never reads or changes the main campaign database.")
        self._write(self.status_text, "\n".join(lines))

    def _refresh_decisions(self):
        cid = self._cid()
        for row in self.decisions_tree.get_children():
            self.decisions_tree.delete(row)
        if cid is None:
            self._write(self.decisions_text, "No training campaign selected.")
            return
        rows = learning.decisions(cid, limit=300)
        for item in rows:
            expected = item.get("expected") or {}
            actual = item.get("actual") or {}
            self.decisions_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item.get("turn"), item.get("kind"), item.get("outcome_status"),
                item.get("score"),
                ", ".join(item.get("mistakes") or []) or "-"))
        if not rows:
            self._write(self.decisions_text, "No decisions yet. Run training turns to record "
                                              "decisions, reasoning and expected outcomes.")
            return
        replay = learning.experience_replay(cid, limit=5)
        lines = ["DECISIONS, REASONING AND OUTCOMES",
                 "Expected and actual outcomes are recorded for every practice step.", ""]
        for item in rows[:40]:
            expected = item.get("expected") or {}
            actual = item.get("actual") or {}
            lines.append(f"Decision #{item['id']} | turn {item['turn']} | {item.get('kind')} "
                         f"| outcome: {item.get('outcome_status')} | score {item.get('score')}")
            lines.append(f"  Action: {json_get(item.get('chosen_action'))}")
            lines.append(f"  Reasoning: {item.get('reasoning')}")
            lines.append(f"  Alternatives: {item.get('alternatives') or []}")
            lines.append(f"  Expected: {json_get(expected)}")
            lines.append(f"  Actual: {json_get(actual)}")
            if item.get("mistakes"):
                lines.append(f"  Mistakes: {item.get('mistakes')}")
            if item.get("revisit_note"):
                lines.append(f"  Revisit: {item.get('revisit_note')}")
            lines.append("")
        lines.append(f"EXPERIENCE REPLAY (top {len(replay)} for review)")
        for item in replay:
            lines.append(f"- Decision #{item['id']} ({item.get('kind')}): "
                         f"{item.get('reasoning')} -> {item.get('outcome_status')} "
                         f"({', '.join(item.get('mistakes') or []) or 'no mistake'})")
        self._write(self.decisions_text, "\n".join(lines))

    def _refresh_performance(self):
        cid = self._cid()
        for row in self.performance_tree.get_children():
            self.performance_tree.delete(row)
        if cid is None:
            self._write(self.performance_text, "No training campaign selected.")
            return
        results = learning.exercise_results(cid, limit=50)
        for item in results:
            self.performance_tree.insert("", "end", iid=f"r{item['id']}", values=(
                item.get("exercise_key"), item.get("campaign_id"), item.get("status"),
                item.get("score"), item.get("turns"), item.get("turns_target"),
                item.get("created_at")))
        summary = learning.outcome_summary(cid)
        state = training.load_state(cid)
        lines = ["PERFORMANCE HISTORY", ""]
        lines.append(f"Current objective progress: {float(state.get('objective_progress') or 0):.1f}% "
                     f"| Score: {float(state.get('score') or 0):.1f}")
        lines.append(f"Decisions: {summary.get('total', 0)} total, "
                     f"{summary.get('evaluated', 0)} evaluated")
        lines.append(f"Outcomes: {summary.get('outcomes')}")
        lines.append(f"Mistakes: {summary.get('mistakes') or 'none'}")
        lines.append("")
        lines.append(f"EXERCISE RESULTS ({len(results)})")
        if not results:
            lines.append("- Run an exercise or complete training turns to record results.")
        for item in results[:30]:
            lines.append(f"- {item.get('exercise_key')} | {item.get('status')} | "
                         f"score {item.get('score')} | turns {item.get('turns')}"
                         f"/{item.get('turns_target')} | {item.get('created_at')}")
        if self._last_report and self._last_report_campaign == cid:
            imp = self._last_report.get("improvement") or {}
            lines.extend(["", "MEASURED IMPROVEMENT (last supervisor run)",
                          f"- {imp.get('direction')}: early {imp.get('early_average')} -> "
                          f"later {imp.get('late_average')} (delta {imp.get('delta')})",
                          f"- {imp.get('note')}"])
        else:
            lines.extend(["", "Run the supervisor to measure improvement across evaluated decisions."])
        self._write(self.performance_text, "\n".join(lines))

    def _refresh_lessons(self):
        cid = self._cid()
        for row in self.lessons_tree.get_children():
            self.lessons_tree.delete(row)
        if cid is None:
            self._write(self.lessons_text, "No training campaign selected.")
            return
        rows = learning.lessons(cid)
        for item in rows:
            self.lessons_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item.get("decision_kind"), item.get("statement"),
                item.get("evidence_count"), f"{float(item.get('confidence') or 0):.2f}",
                learning.LESSON_STATUS_LABELS.get(item.get("status"), item.get("status"))))
        if not rows:
            self._write(self.lessons_text, "No lessons yet. Run decisions, then press "
                                           "'Extract / refine lessons'.")
            return
        lines = ["LESSONS LEARNED", ""]
        for item in rows:
            lines.append(f"Lesson #{item['id']} [{item.get('status')}]")
            lines.append(f"  Kind: {item.get('decision_kind')} | Scenario: {item.get('scenario')} | "
                         f"Evidence: {item.get('evidence_count')} decisions | Confidence: "
                         f"{float(item.get('confidence') or 0):.2f}")
            lines.append(f"  Successes: {item.get('success_count')} | "
                         f"Failures: {item.get('failure_count')} | "
                         f"Source decisions: {item.get('source_decision_ids') or []}")
            lines.append(f"  {item.get('statement')}")
            lines.append("")
        self._write(self.lessons_text, "\n".join(lines))

    def _refresh_supervisor(self):
        cid = self._cid()
        for row in self.findings_tree.get_children():
            self.findings_tree.delete(row)
        if cid is None:
            self._write(self.supervisor_text, "No training campaign selected.")
            return
        if self._last_report and self._last_report_campaign == cid:
            report = self._last_report
        else:
            stored = supervisor.findings(cid, latest_only=True)
            lines = ["TRAINING SUPERVISOR (latest stored findings)"]
            if not stored:
                lines.append("No supervisor run yet. Press 'Run supervisor (challenging review)'.")
            for item in stored:
                lines.append(f"[{item['severity']}] {item['title']} ({item['kind']})")
                lines.append(f"    {item['detail']}")
                self.findings_tree.insert("", "end", values=(
                    item["severity"], item["kind"], item["title"], item.get("created_at")))
            lines.extend(["", "The supervisor challenges conclusions and blocks weak lessons. "
                              "Rules stay advisory."])
            self._write(self.supervisor_text, "\n".join(lines))
            return
        for item in report.get("findings") or []:
            self.findings_tree.insert("", "end", values=(
                item["severity"], item["kind"], item["title"], report.get("generated_at")))
        self._write(self.supervisor_text, report.get("text") or supervisor.report_text(report))

    def _refresh_knowledge(self):
        cid = self._cid()
        for row in self.knowledge_tree.get_children():
            self.knowledge_tree.delete(row)
        items = learning.knowledge_items()
        for item in items:
            self.knowledge_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item.get("category"), item.get("title"), item.get("status"),
                f"{float(item.get('confidence') or 0):.2f}", item.get("evidence_count"),
                item.get("version"), "yes" if item.get("active") else "no"))
        queue = learning.awaiting_validation()
        lines = ["KNOWLEDGE TRANSFER QUEUE", "",
                 "Separate categories: " + ", ".join(learning.KNOWLEDGE_LABELS[cat]
                                                     for cat in learning.KNOWLEDGE_CATEGORIES),
                 f"Promotion threshold: at least {learning.MIN_EVIDENCE} evaluated decisions, "
                 f"confidence >= {learning.MIN_CONFIDENCE:.2f}, supervisor endorsement.",
                 ""]
        lines.append(f"Knowledge awaiting validation: {len(queue.get('knowledge_items') or [])} item(s)")
        for item in queue.get("knowledge_items") or []:
            lines.append(f"- #{item['id']} [{item['category']}] {item['title']}")
        lines.append(f"Candidate lessons: {len(queue.get('lessons') or [])}")
        if cid is not None:
            for item in learning.lessons(cid):
                lines.append(f"- Lesson #{item['id']} [{item.get('status')}] "
                             f"{item.get('statement')} "
                             f"(evidence {item.get('evidence_count')}, confidence "
                             f"{float(item.get('confidence') or 0):.2f})")
        lines.append("")
        lines.append("PROMOTED / STORED KNOWLEDGE")
        if not items:
            lines.append("- No knowledge items stored yet.")
        for item in items:
            lines.append(f"#{item['id']} [{item.get('category')}] {item.get('title')} | "
                         f"status {item.get('status')} | active {item.get('active')} | "
                         f"version {item.get('version')} | confidence "
                         f"{float(item.get('confidence') or 0):.2f} | evidence "
                         f"{item.get('evidence_count')}")
            lines.append(f"  {item.get('content')}")
            revisions = learning.knowledge_revisions(item["id"])
            if revisions:
                lines.append("  Revisions: " + "; ".join(
                    f"v{rev.get('version')} {rev.get('action')} ({rev.get('created_at')})"
                    for rev in revisions[-4:]))
        trusted = learning.trusted_knowledge()
        lines.extend(["", f"Trusted lessons available to Campaign Advisor: {len(trusted)}",
                      "Only validated_strategic_lessons with supervisor approval, enough evidence "
                      "and high confidence enter this trusted set."])
        self._write(self.knowledge_text, "\n".join(lines))

    def _refresh_resources(self):
        settings = training.resource_settings()
        workers = training.active_worker_count()
        self.low_priority_var.set(bool(settings.get("low_priority_background")))
        self.max_turns_var.set(str(settings.get("max_turns_per_run", 20)))
        lines = [
            "RESOURCE USAGE AND INDEPENDENCE",
            "",
            f"Active training workers: {workers} / {settings.get('max_background_workers', 1)}",
            f"CPU-first simulation: {'ON' if settings.get('cpu_first') else 'OFF'}",
            f"Low-priority background training: {'ON' if settings.get('low_priority_background') else 'OFF'}",
            f"Normal turn delay: {settings.get('normal_turn_delay_s')} s | "
            f"Max turns per run: {settings.get('max_turns_per_run')}",
            f"Keep checkpoints: {settings.get('keep_checkpoints')}",
            f"GPU inference enabled: {'ON' if settings.get('gpu_inference_enabled') else 'OFF'}",
            f"Idle-only GPU option stored (future): {'ON' if settings.get('idle_gpu_only') else 'OFF'}",
            "",
            f"- {settings.get('cpu_note')}",
            f"- {settings.get('gpu_note')}",
            "- Only one background training worker is allowed at a time.",
            "- Training runs independently of the Campaign Advisor. The main campaign is never touched.",
            "- Crash recovery: the registry keeps the last checkpoint state and can restore it.",
            "- Portable Linux worker: the offline simulation is pure Python and CPU-only; "
            "training.py uses the same local database calls, so a remote worker can use the same "
            "boundary later. No remote worker is configured or started now.",
            "- Portable worker protocol: JSON envelope + SHA-256 checksum, same canonical version "
            f"{worker_protocol.CANONICAL_VERSION} and knowledge format "
            f"{worker_protocol.KNOWLEDGE_FORMAT_VERSION}; local verification only, no network.",
            "",
            "Pause and resume controls are on the top bar. Closing the app stops training workers.",
        ]
        try:
            owner = self.cycle_owner_id or autonomous.ensure_long_term_campaign()["id"]
            status = autonomous.cycle_status(owner_id=owner)
            cycle = status.get("cycle")
            metrics = autonomous.cycle_metrics(cycle_id=cycle["id"] if cycle else None,
                                               owner_id=owner)
            stats = autonomous.system_stats()
            lines.extend([
                "",
                "CONTINUOUS LEARNING AND PORTABLE WORKER",
                f"Cycle status: {cycle['status'] if cycle else 'not started'} | live worker: "
                f"{'YES' if status.get('active') else 'NO'} | workers named "
                f"{autonomous.CYCLE_THREAD_NAME}: {status.get('worker_count')}",
                f"Continuous iterations: {metrics.get('iterations')} | CPU "
                f"{metrics.get('total_cpu_seconds')} s | peak RAM {metrics.get('peak_ram_mb')} MB | "
                f"DB growth {metrics.get('db_growth_mb')} MB | checkpoints {metrics.get('checkpoints')}",
                f"Process RAM {stats.get('working_set_mb')} MB | threads {stats.get('threads')} | "
                f"database total {stats.get('database', {}).get('total_mb')} MB",
                f"Worker protocol: portable JSON + SHA-256, canonical "
                f"{worker_protocol.CANONICAL_VERSION}, knowledge format "
                f"{worker_protocol.KNOWLEDGE_FORMAT_VERSION}; Linux worker "
                f"{worker_protocol.TARGET_LINUX_MACHINE} is deployed with a user-level service.",
            ])
        except Exception:                         # noqa: BLE001 - keep resources panel safe
            pass
        self._write(self.resources_text, "\n".join(lines))

    def apply_resource_settings(self) -> dict:
        try:
            turns = int(self.max_turns_var.get())
        except (TypeError, ValueError):
            turns = 20
        settings = training.set_resource_settings(
            low_priority_background=bool(self.low_priority_var.get()),
            max_turns_per_run=turns,
            cpu_first=True,
            gpu_inference_enabled=False,
        )
        self._refresh_resources()
        return settings


def json_get(value) -> str:
    """Compact readable form for nested decision values."""
    if isinstance(value, dict):
        return ", ".join(f"{key}={val}" for key, val in value.items())
    return str(value)
