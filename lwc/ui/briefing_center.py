"""Unified Strategic Briefing UI.

One place for the campaign briefing, unified priorities, important alerts,
consolidated intelligence requests, detailed supporting information, data
integrity audit, guided real-gameplay validation and the offline knowledge base.
All advice is advisory; nothing is sent to the game.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import gameplay_evidence, integrity, knowledge, strategy
from . import widgets


class BriefingCenter(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._situation: dict | None = None
        self._advice: dict = {}
        self._requests: dict = {}
        self._alerts: list[dict] = []
        self._integrity: dict = {}
        self._validation: dict = {}
        self._knowledge: dict = {}
        self._briefing_cache: dict[str, dict] = {}
        self.level_var = tk.StringVar(value="medium")
        self._build()
        self.refresh()

    def _cid(self) -> int | None:
        try:
            return int(self.app.campaign_id)
        except Exception:                     # noqa: BLE001
            return None

    # ------------------------------------------------------------------ build

    def _build(self):
        top = tk.Frame(self, bg=widgets.BG)
        top.pack(fill="x", pady=(4, 2))
        tk.Label(top, text="STRATEGIC BRIEFING", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(top, text="  One unified advisory view. Nothing is sent to the game.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(top, text="Ask advisor", style="Accent.TButton",
                   command=self.ask_advisor).pack(side="right", padx=4)
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=4)
        self.summary_label = tk.Label(
            self, text="", bg=widgets.BG, fg=widgets.FG, anchor="w", justify="left",
            wraplength=1250, font=("Segoe UI Semibold", 10))
        self.summary_label.pack(fill="x", pady=(0, 4))
        self.note_label = tk.Label(
            self, text="Advisory only. Observations, projections and hypothetical items stay labelled.",
            bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1250,
            font=("Segoe UI", 9))
        self.note_label.pack(fill="x", pady=(0, 2))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_briefing(self._new_tab("Campaign Briefing"))
        self._build_priorities(self._new_tab("Strategic Priorities"))
        self._build_alerts(self._new_tab("Important Alerts"))
        self._build_requests(self._new_tab("Intelligence Requests"))
        self._build_details(self._new_tab("Detailed Info"))
        self._build_integrity(self._new_tab("Data Integrity"))
        self._build_validation(self._new_tab("Guided Validation"))
        self._build_knowledge(self._new_tab("Knowledge Base"))
        self.tabs.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _new_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _write(self, widget: tk.Text, text: str):
        widgets.set_text(widget, text)
        widget.configure(state="disabled")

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

    def _build_briefing(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        tk.Label(bar, text="Briefing length:", bg=widgets.BG, fg=widgets.FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self.level_buttons = {}
        for level, label in (("short", "Short"), ("medium", "Medium"), ("detailed", "Detailed")):
            button = ttk.Button(bar, text=label, command=lambda value=level: self.set_level(value))
            button.pack(side="left", padx=3)
            self.level_buttons[level] = button
        self.level_status = tk.Label(bar, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                     font=("Segoe UI", 9))
        self.level_status.pack(side="left", padx=8)
        self.briefing_text = widgets.text_block(parent, height=20)
        self.briefing_text.configure(state="disabled")

    def _build_priorities(self, parent):
        self.priorities_status = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                          anchor="w", justify="left", wraplength=1200,
                                          font=("Segoe UI", 9))
        self.priorities_status.pack(fill="x", padx=4, pady=(4, 2))
        self.priorities_tree = self._tree(parent, [
            ("priority", "Priority", 70), ("category", "Category", 95),
            ("title", "Unified priority", 330), ("origin", "Integrated systems", 230),
            ("confidence", "Confidence", 85)], height=8)
        self.priorities_tree.bind("<<TreeviewSelect>>", self._on_priority_selected)
        self.priorities_text = widgets.text_block(parent, height=9)
        self.priorities_text.configure(state="disabled")

    def _build_alerts(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        self.alerts_status = tk.Label(bar, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                      anchor="w", justify="left", wraplength=800,
                                      font=("Segoe UI", 9))
        self.alerts_status.pack(side="left")
        ttk.Button(bar, text="Open Command Center alerts",
                   command=lambda: self.app.open_command_center(3)).pack(side="right", padx=4)
        self.alerts_tree = self._tree(parent, [
            ("severity", "Severity", 75), ("kind", "Type", 130),
            ("verification", "Verification", 105), ("title", "Alert", 460)], height=7)
        self.alerts_tree.bind("<<TreeviewSelect>>", self._on_alert_selected)
        self.alerts_text = widgets.text_block(parent, height=8)
        self.alerts_text.configure(state="disabled")

    def _build_requests(self, parent):
        self.requests_status = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                        anchor="w", justify="left", wraplength=1200,
                                        font=("Segoe UI", 9))
        self.requests_status.pack(fill="x", padx=4, pady=(4, 2))
        self.requests_tree = self._tree(parent, [
            ("rank", "#", 35), ("priority", "Priority", 65), ("panel", "Panel to open", 175),
            ("area", "Area / target", 230), ("score", "Usefulness", 75),
            ("why", "Why it matters", 390)], height=7)
        self.requests_tree.bind("<<TreeviewSelect>>", self._on_request_selected)
        self.requests_text = widgets.text_block(parent, height=9)
        self.requests_text.configure(state="disabled")

    def _build_details(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        tk.Label(bar, text="Supporting systems:", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        for label, action in (
            ("Command Center", lambda: self.app.open_command_center(0)),
            ("Strategic Map", lambda: self.app.open_strategic_map(0)),
            ("Military", lambda: self.app.open_military(0)),
            ("Economic", lambda: self.app.open_economic_intelligence(0)),
            ("Intelligence Center", lambda: self.app.notebook.select(1)),
        ):
            ttk.Button(bar, text=label, command=action).pack(side="left", padx=3)
        tk.Label(parent, text="Full detailed briefing with every section, evidence, actions and collective checks.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", font=("Segoe UI", 9)).pack(
            fill="x", padx=4, pady=(0, 2))
        self.details_text = widgets.text_block(parent, height=18)
        self.details_text.configure(state="disabled")

    def _build_integrity(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        self.integrity_status = tk.Label(bar, text="", bg=widgets.BG, fg=widgets.FG,
                                         anchor="w", justify="left", wraplength=760,
                                         font=("Segoe UI Semibold", 9))
        self.integrity_status.pack(side="left")
        ttk.Button(bar, text="Run integrity audit (read-only)",
                   style="Accent.TButton", command=self.run_integrity_audit).pack(side="right", padx=4)
        tk.Label(parent, text="Read-only checks. Questionable intelligence is preserved with its evidence; nothing is deleted or repaired automatically.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.integrity_tree = self._tree(parent, [
            ("category", "Audit category", 290), ("severity", "Severity", 80),
            ("count", "Findings", 70)], height=6)
        self.integrity_tree.bind("<<TreeviewSelect>>", self._on_integrity_selected)
        self.integrity_text = widgets.text_block(parent, height=10)
        self.integrity_text.configure(state="disabled")

    def _build_validation(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        self.validation_status = tk.Label(bar, text="", bg=widgets.BG, fg=widgets.FG,
                                          anchor="w", justify="left", wraplength=760,
                                          font=("Segoe UI Semibold", 9))
        self.validation_status.pack(side="left")
        ttk.Button(bar, text="Real evidence audit",
                   command=lambda: self.show_validation(show_audit=True)).pack(side="right", padx=4)
        ttk.Button(bar, text="Guided session", style="Accent.TButton",
                   command=lambda: self.show_validation(show_audit=False)).pack(side="right", padx=4)
        tk.Label(parent, text="Manual navigation only. The app never clicks, scrolls or sends keys. Synthetic checks are not real gameplay proof.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1200,
                 font=("Segoe UI", 9)).pack(fill="x", padx=4, pady=(0, 2))
        self.validation_text = widgets.text_block(parent, height=17)
        self.validation_text.configure(state="disabled")

    def _build_knowledge(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        self.knowledge_status = tk.Label(bar, text="", bg=widgets.BG, fg=widgets.FG,
                                         anchor="w", justify="left", wraplength=900,
                                         font=("Segoe UI Semibold", 9))
        self.knowledge_status.pack(side="left")
        ttk.Button(bar, text="Refresh", command=self.refresh_knowledge).pack(side="right", padx=4)
        self.knowledge_text = widgets.text_block(parent, height=18)
        self.knowledge_text.configure(state="disabled")

    # ---------------------------------------------------------------- actions

    def ask_advisor(self):
        try:
            self.app.open_advisor()
        except Exception:                     # noqa: BLE001 - keep UI usable
            try:
                self.app.notebook.select(3)
            except Exception:                 # noqa: BLE001
                pass

    def set_level(self, level: str):
        level = level if level in strategy.BRIEFING_LEVELS else "medium"
        self.level_var.set(level)
        try:
            self.level_status.configure(text=f"Showing {level} briefing")
        except tk.TclError:
            pass
        cid = self._cid()
        if cid is None:
            self._write(self.briefing_text, "No active campaign.")
            return
        try:
            report = self._briefing_cache.get(level)
            if report is None:
                report = strategy.briefing(
                    cid, level=level, situation=self._situation,
                    advice=self._advice or None, requests=self._requests or None)
                self._briefing_cache[level] = report
        except Exception as exc:              # noqa: BLE001
            self._write(self.briefing_text, f"Could not build briefing: {exc}")
            return
        if level == "detailed" and hasattr(self, "details_text"):
            self._write(self.details_text, report["text"])
        self._write(self.briefing_text, report["text"])

    def refresh(self, force_profile: bool = False):
        cid = self._cid()
        if cid is None:
            return
        try:
            self._situation = strategy.build_situation(cid)
            self._advice = strategy.unified_recommendations(cid, situation=self._situation)
            self._requests = strategy.recon_requests(cid, situation=self._situation)
            self._alerts = self._situation.get("alerts") or []
            self._briefing_cache = {}
            self.set_level(self.level_var.get() or "medium")
            self._fill_priorities()
            self._fill_alerts()
            self._fill_requests()
            detailed = strategy.briefing(cid, level="detailed", situation=self._situation,
                                         advice=self._advice, requests=self._requests)
            self._briefing_cache["detailed"] = detailed
            if hasattr(self, "details_text"):
                self._write(self.details_text, detailed["text"])
            self.run_integrity_audit()
            self.refresh_validation()
            self.refresh_knowledge()
            counts = self._advice.get("counts") or {}
            summary = (f"Priorities: {len(self._advice.get('recommendations') or [])} "
                       f"(High {counts.get('High', 0)}, Critical {counts.get('Critical', 0)})  |  "
                       f"Requests: {len(self._requests.get('requests') or [])}  |  "
                       f"Alerts: {len(self._alerts)}  |  "
                       f"Agreements: {len(self._situation.get('agreements') or [])}")
            self.summary_label.configure(text=summary)
            sidebar = getattr(self.app, "workspace_sidebar", None)
            if sidebar is not None:
                try:
                    sidebar.refresh_command()
                except Exception:             # noqa: BLE001 - sidebar stays usable
                    pass
        except Exception as exc:              # noqa: BLE001 - show error, do not crash app
            self.summary_label.configure(text=f"Briefing refresh failed: {exc}")

    def _fill_priorities(self):
        tree = self.priorities_tree
        for item in tree.get_children():
            tree.delete(item)
        for index, rec in enumerate(self._advice.get("recommendations") or []):
            tree.insert("", "end", iid=str(index), values=(
                rec.get("priority"), rec.get("category"), rec.get("title"),
                rec.get("origin"), rec.get("confidence")))
        counts = self._advice.get("counts") or {}
        self.priorities_status.configure(
            text=("All recommendations are agreement-guarded and checked against objectives, "
                  "resources, capabilities, diplomatic restrictions and uncertainty. "
                  f"Counts: {counts}. Guarded draft conflicts: "
                  f"{len(self._advice.get('guarded_conflicts') or [])}."))
        if self._advice.get("recommendations"):
            self._show_priority(0)
        else:
            self._write(self.priorities_text,
                        "No unified recommendations yet. Record objectives in Command Center "
                        "and collect intelligence to get evaluated advice.")

    def _show_priority(self, index: int):
        rows = self._advice.get("recommendations") or []
        if not (0 <= index < len(rows)):
            return
        rec = rows[index]
        lines = [
            f"[{rec.get('priority')}] {rec.get('title')}",
            f"Category: {rec.get('category')} | Integrated from: {rec.get('origin')} | "
            f"Confidence: {rec.get('confidence')} | Basis: {rec.get('basis')}",
            "",
            f"EVIDENCE: {rec.get('evidence') or 'not recorded'}",
            f"ADVISED ACTION: {rec.get('action') or 'not recorded'}",
            f"BENEFIT: {rec.get('benefit') or 'not recorded'}",
            f"RISK: {rec.get('risk') or 'not recorded'}",
        ]
        if rec.get("missing"):
            lines.append(f"MISSING INFORMATION: {rec['missing']}")
        if rec.get("sources"):
            lines.append("SOURCES: " + "; ".join(str(item) for item in rec["sources"]))
        lines.append("")
        lines.append("COLLECTIVE STRATEGIC CHECK")
        considerations = rec.get("considerations") or {}
        for label, key in (("Objectives", "objectives"),
                           ("Available resources", "resources"),
                           ("Military capabilities", "military_capabilities"),
                           ("Diplomatic restrictions", "diplomatic_restrictions"),
                           ("Intelligence uncertainty", "intelligence_uncertainty")):
            lines.append(f"- {label}: {considerations.get(key) or 'not evaluated'}")
        self._write(self.priorities_text, "\n".join(lines))

    def _on_priority_selected(self, _event=None):
        selection = self.priorities_tree.selection()
        if selection:
            try:
                self._show_priority(int(selection[0]))
            except (ValueError, TypeError):
                pass

    def _fill_alerts(self):
        tree = self.alerts_tree
        for item in tree.get_children():
            tree.delete(item)
        for index, alert in enumerate(self._alerts):
            tree.insert("", "end", iid=str(index), values=(
                alert.get("severity"), (alert.get("kind") or "").replace("_", " "),
                alert.get("verification") or "-", alert.get("title") or ""))
        guarded = len(self._advice.get("guarded_conflicts") or [])
        self.alerts_status.configure(
            text=(f"{len(self._alerts)} open alert(s); {guarded} guarded draft conflict(s). "
                  "Verified and suspected violations are kept separate."))
        if self._alerts:
            self._show_alert(0)
        else:
            self._write(self.alerts_text,
                        "No open important alerts. Alerts appear when objectives, agreements or "
                        "recommendations conflict, or when information is needed.")

    def _show_alert(self, index: int):
        if not (0 <= index < len(self._alerts)):
            return
        alert = self._alerts[index]
        lines = [
            f"[{alert.get('severity')}] {alert.get('title')}",
            f"Type: {alert.get('kind')} | Verification: {alert.get('verification') or '-'} | "
            f"Status: {alert.get('status') or 'open'} | Updated: {alert.get('updated_at') or ''}",
            "",
            str(alert.get("detail") or ""),
        ]
        if alert.get("kind") == "violation":
            lines.append("")
            lines.append("Verified means the player/in-game evidence confirms it. Suspected means "
                         "unconfirmed; check the Diplomacy panel before acting.")
        self._write(self.alerts_text, "\n".join(lines))

    def _on_alert_selected(self, _event=None):
        selection = self.alerts_tree.selection()
        if selection:
            try:
                self._show_alert(int(selection[0]))
            except (ValueError, TypeError):
                pass

    def _fill_requests(self):
        tree = self.requests_tree
        for item in tree.get_children():
            tree.delete(item)
        rows = self._requests.get("requests") or []
        for index, item in enumerate(rows):
            tree.insert("", "end", iid=str(index), values=(
                item.get("rank"), item.get("priority"), item.get("panel"),
                item.get("area"), item.get("strategic_score"),
                item.get("why") or item.get("reason")))
        counts = self._requests.get("counts") or {}
        self.requests_status.configure(
            text=(f"Showing {len(rows)} consolidated request(s) from "
                  f"{self._requests.get('total_considered', 0)} candidate(s); "
                  f"{self._requests.get('collapsed_or_deferred', 0)} lower-value item(s) collapsed. "
                  f"Priorities: {counts}. Manual navigation only."))
        if rows:
            self._write(self.requests_text, strategy.requests_text(self._requests))
            self.requests_tree.selection_set("0")
            self._show_request(0)
        else:
            self._write(self.requests_text, "No missing information with strategic value. Keep records fresh.")

    def _show_request(self, index: int):
        rows = self._requests.get("requests") or []
        if not (0 <= index < len(rows)):
            return
        item = rows[index]
        lines = [
            f"{item.get('rank')}. [{item.get('priority')}] Open: {item.get('panel')}",
            f"Area / target: {item.get('area')}",
            f"Examine manually: {item.get('action')}",
            f"Why it matters: {item.get('why')}",
            f"Usefulness score: {item.get('strategic_score')} | Sources: "
            + ", ".join(item.get("merged_sources") or []) ,
            f"Automation: {item.get('automation')}",
        ]
        # Show the full consolidated list below the selected request for quick scan.
        self._write(self.requests_text, "\n".join(lines) + "\n\n" +
                    strategy.requests_text(self._requests))

    def _on_request_selected(self, _event=None):
        selection = self.requests_tree.selection()
        if selection:
            try:
                self._show_request(int(selection[0]))
            except (ValueError, TypeError):
                pass

    def run_integrity_audit(self):
        cid = self._cid()
        if cid is None:
            return
        try:
            self._integrity = integrity.audit(cid)
        except Exception as exc:              # noqa: BLE001
            self.integrity_status.configure(text=f"Integrity audit failed: {exc}", fg=widgets.RED)
            self._write(self.integrity_text, f"Integrity audit failed: {exc}")
            return
        tree = self.integrity_tree
        for item in tree.get_children():
            tree.delete(item)
        for index, category in enumerate(self._integrity.get("categories") or []):
            tree.insert("", "end", iid=str(index), values=(
                category.get("label"), category.get("severity"), category.get("count")))
        report = self._integrity
        colour = widgets.GREEN if report.get("status") == "clean" else (
            widgets.ORANGE if report.get("database_ok") else widgets.RED)
        self.integrity_status.configure(
            text=(f"Status: {report.get('status', '').upper()} | Findings: "
                  f"{report.get('total_issues')} | Database: "
                  f"{'OK' if report.get('database_ok') else 'FAILED'} | "
                  f"Deleted: {report.get('deleted')} | Modified: {report.get('modified')} | "
                  f"Evidence preserved: {report.get('preserved_evidence')}"),
            fg=colour)
        self._write(self.integrity_text, integrity.audit_text(cid, data=report))

    def _on_integrity_selected(self, _event=None):
        selection = self.integrity_tree.selection()
        if not selection:
            return
        try:
            index = int(selection[0])
        except ValueError:
            return
        categories = self._integrity.get("categories") or []
        if not (0 <= index < len(categories)):
            return
        category = categories[index]
        lines = [f"[{category.get('severity')}] {category.get('label')} — "
                 f"{category.get('count')} finding(s)",
                 f"Action: {category.get('action')}", ""]
        if category.get("items"):
            for row in category["items"]:
                if category.get("key") == "database_integrity" and category.get("severity") == "Clean":
                    lines.append(f"- {row.get('detail')}: {row.get('evidence')}")
                    continue
                lines.append(f"- {row.get('table')} #{row.get('id')}: {row.get('detail')}")
                lines.append(f"  Evidence (kept): {row.get('evidence')}")
        else:
            lines.append("No findings in this category.")
        self._write(self.integrity_text, "\n".join(lines))

    def refresh_validation(self):
        cid = self._cid()
        try:
            self._validation = gameplay_evidence.validation_plan(cid)
        except Exception as exc:              # noqa: BLE001
            self.validation_status.configure(text=f"Validation session failed: {exc}", fg=widgets.RED)
            self._write(self.validation_text, f"Validation session failed: {exc}")
            return
        summary = self._validation.get("evidence_summary") or {}
        self.validation_status.configure(
            text=(f"Required validation steps outstanding: "
                  f"{self._validation.get('outstanding', 0)}/"
                  f"{self._validation.get('required_total', 0)} | Real images: "
                  f"{summary.get('real_images_found', 0)} | Validated real systems: "
                  f"{summary.get('validated_real', 0)} | Partial: "
                  f"{summary.get('partially_validated_real', 0)} | Not validated: "
                  f"{summary.get('not_validated_real', 0)}"))
        self.show_validation(show_audit=False)

    def show_validation(self, show_audit: bool = False):
        if show_audit:
            try:
                ev = self._validation.get("evidence") or gameplay_evidence.audit()
                self._write(self.validation_text, gameplay_evidence.audit_text(ev))
            except Exception as exc:          # noqa: BLE001
                self._write(self.validation_text, f"Evidence audit failed: {exc}")
            return
        if not self._validation:
            self._write(self.validation_text, "Validation session has not loaded yet.")
            return
        self._write(self.validation_text, self._validation.get("text") or
                    gameplay_evidence.validation_text(self._validation))

    def refresh_knowledge(self):
        try:
            self._knowledge = knowledge.coverage()
        except Exception as exc:              # noqa: BLE001
            self.knowledge_status.configure(text=f"Knowledge base failed: {exc}", fg=widgets.RED)
            return
        counts = self._knowledge.get("status_counts") or {}
        self.knowledge_status.configure(
            text=(f"Offline ruleset {self._knowledge.get('ruleset', {}).get('id', 'missing')} | "
                  f"Verified: {self._knowledge.get('verified_on')} | Units: "
                  f"{self._knowledge.get('units')} (unique keys "
                  f"{self._knowledge.get('unique_unit_keys')}) | Buildings: "
                  f"{self._knowledge.get('buildings')} | Topics: {counts} | "
                  f"Unresolved gaps: {len(self._knowledge.get('gaps') or [])}"))
        self._write(self.knowledge_text, knowledge.text())

    def _on_tab_changed(self, _event=None):
        try:
            index = self.tabs.index("current")
        except Exception:                     # noqa: BLE001
            return
        if index == 3 and not self._requests:
            self._fill_requests()
        elif index == 5 and not self._integrity:
            self.run_integrity_audit()
        elif index == 6 and not self._validation:
            self.refresh_validation()
        elif index == 7 and not self._knowledge:
            self.refresh_knowledge()
