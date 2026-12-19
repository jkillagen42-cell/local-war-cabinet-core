"""Campaign Command Center UI: objectives, instructions, agreements and corrections.

Everything in this tab is player-confirmed. OCR and live reconnaissance never
overwrite these values. Recommendations stay advisory.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import command, economy, geography, intel
from . import widgets

PROFILE_MULTILINE = (
    "victory_conditions", "short_term_objectives", "long_term_objectives",
    "territorial_ambitions", "defensive_priorities", "economic_priorities",
    "military_priorities",
)

AGREEMENT_FILTERS = {"Active": "active", "Expired": "expired", "Revoked": "revoked",
                     "All": None}


class CommandCenter(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._loaded_campaign = None
        self._profile_widgets = {}
        self._profile_vars = {}
        self._selected_agreement: int | None = None
        self._selected_alert: int | None = None
        self._selected_intel: int | None = None
        self._last_history: list[dict] = []
        self._build()
        self.refresh(force_profile=True)

    # ------------------------------------------------------------------ build

    def _build(self):
        top = tk.Frame(self, bg=widgets.BG)
        top.pack(fill="x", pady=(4, 2))
        tk.Label(top, text="CAMPAIGN COMMAND CENTER", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(top, text="  Player-confirmed intent. Advisory only; nothing is sent to the game.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        self.summary_label = tk.Label(self, text="", bg=widgets.BG, fg=widgets.FG,
                                      anchor="w", justify="left", wraplength=1200,
                                      font=("Segoe UI Semibold", 10))
        self.summary_label.pack(fill="x", pady=(0, 4))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_objectives(self._new_tab("Objectives & Instructions"))
        self._build_agreements(self._new_tab("Diplomatic Agreements"))
        self._build_intel(self._new_tab("Intelligence Corrections"))
        self._build_alerts(self._new_tab("Alerts & History"))
        self._build_geography(self._new_tab("Geography & Planning"))
        self._build_economy(self._new_tab("Economic & Planning"))

    def _new_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _build_objectives(self, parent):
        scroll = widgets.ScrollFrame(parent)
        scroll.pack(fill="both", expand=True)
        inner = scroll.inner
        tk.Label(inner, text="Define what you want to achieve. The advisor reads these goals "
                             "when it makes recommendations.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(fill="x", padx=6, pady=(4, 4))

        row = tk.Frame(inner, bg=widgets.BG)
        row.pack(fill="x", padx=6, pady=3)
        tk.Label(row, text="Desired finishing position:", bg=widgets.BG, fg=widgets.FG,
                 width=26, anchor="w").pack(side="left")
        var = tk.StringVar()
        ttk.Entry(row, textvariable=var, width=60).pack(side="left", fill="x", expand=True)
        self._profile_vars["desired_finish"] = var

        for key in PROFILE_MULTILINE:
            card = tk.Frame(inner, bg=widgets.BG)
            card.pack(fill="x", padx=6, pady=3)
            tk.Label(card, text=command.PROFILE_LABELS[key] + ":", bg=widgets.BG,
                     fg=widgets.FG, anchor="w").pack(fill="x")
            block = widgets.text_block(card, height=3, bg=widgets.BG_CARD)
            self._profile_widgets[key] = block

        instructions_card = widgets.Card(inner, "Permanent Campaign Instructions")
        instructions_card.pack(fill="both", expand=True, padx=6, pady=(8, 4))
        tk.Label(instructions_card,
                 text="Explain the current situation in your own words. The strategic advisor "
                      "follows these instructions whenever it gives advice.",
                 bg=widgets.BG_CARD, fg=widgets.FG_DIM, anchor="w", justify="left",
                 wraplength=1000, font=("Segoe UI", 9)).pack(fill="x", padx=8, pady=(0, 4))
        self.instructions_text = widgets.text_block(instructions_card, height=7)
        self.instructions_meta = tk.Label(
            instructions_card, text="Instructions: not saved yet.", bg=widgets.BG_CARD,
            fg=widgets.FG_DIM, anchor="w", font=("Segoe UI", 9))
        self.instructions_meta.pack(fill="x", padx=8, pady=(4, 2))
        bar = tk.Frame(instructions_card, bg=widgets.BG_CARD)
        bar.pack(fill="x", padx=6, pady=(2, 8))
        ttk.Button(bar, text="Save objectives", style="Accent.TButton",
                   command=self.save_profile).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="Save instructions", style="Accent.TButton",
                   command=self.save_instructions).pack(side="left", padx=4)
        ttk.Button(bar, text="Revoke instructions",
                   command=self.revoke_instructions).pack(side="left", padx=4)
        self.objectives_status = tk.Label(instructions_card, text="", bg=widgets.BG_CARD,
                                          fg=widgets.BLUE, anchor="w", justify="left",
                                          wraplength=1000, font=("Segoe UI", 9))
        self.objectives_status.pack(fill="x", padx=8, pady=(0, 6))

    def _build_agreements(self, parent):
        tk.Label(parent, text="Player-confirmed agreements are separate from official in-game "
                              "diplomatic status. The official status column comes from "
                              "diplomacy observations; the agreement itself is your record.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left",
                 wraplength=1150).pack(fill="x", padx=6, pady=(4, 2))
        form = tk.Frame(parent, bg=widgets.BG)
        form.pack(fill="x", padx=6, pady=4)
        self.agreement_kind_var = tk.StringVar(value=command.AGREEMENT_KINDS["non_aggression"])
        self.agreement_cp_var = tk.StringVar()
        self.agreement_pos_var = tk.StringVar()
        self.agreement_terms_var = tk.StringVar()
        self.agreement_invalidate_var = tk.StringVar()
        self.agreement_expires_var = tk.StringVar()
        rows = [
            ("Agreement type:", "kind"),
            ("Counterparty (nation or coalition):", "cp"),
            ("Agreed finishing position:", "pos"),
            ("Expires (optional YYYY-MM-DD or ISO):", "expires"),
            ("Terms:", "terms"),
            ("Conditions that invalidate it:", "invalidate"),
        ]
        for index, (label, key) in enumerate(rows):
            tk.Label(form, text=label, bg=widgets.BG, fg=widgets.FG, anchor="w",
                     width=36).grid(row=index, column=0, sticky="w", pady=2)
            if key == "kind":
                self.agreement_kind_box = ttk.Combobox(
                    form, textvariable=self.agreement_kind_var, state="readonly", width=52,
                    values=list(command.AGREEMENT_KINDS.values()))
                self.agreement_kind_box.grid(row=index, column=1, sticky="ew", pady=2)
            else:
                var = {
                    "cp": self.agreement_cp_var, "pos": self.agreement_pos_var,
                    "expires": self.agreement_expires_var, "terms": self.agreement_terms_var,
                    "invalidate": self.agreement_invalidate_var,
                }[key]
                ttk.Entry(form, textvariable=var, width=70).grid(
                    row=index, column=1, sticky="ew", pady=2)
        form.columnconfigure(1, weight=1)
        buttons = tk.Frame(parent, bg=widgets.BG)
        buttons.pack(fill="x", padx=6, pady=4)
        ttk.Button(buttons, text="Add agreement", style="Accent.TButton",
                   command=self.add_agreement).pack(side="left", padx=(0, 4))
        ttk.Button(buttons, text="Update selected",
                   command=self.update_agreement).pack(side="left", padx=4)
        ttk.Button(buttons, text="Mark expired",
                   command=self.expire_agreement).pack(side="left", padx=4)
        ttk.Button(buttons, text="Revoke selected",
                   command=self.revoke_agreement).pack(side="left", padx=4)
        ttk.Button(buttons, text="Clear form", command=self.clear_agreement_form).pack(
            side="left", padx=4)
        self.agreement_filter_var = tk.StringVar(value="Active")
        self.agreement_filter_box = ttk.Combobox(
            buttons, textvariable=self.agreement_filter_var, state="readonly",
            width=10, values=list(AGREEMENT_FILTERS))
        self.agreement_filter_box.pack(side="right", padx=4)
        self.agreement_filter_box.bind("<<ComboboxSelected>>",
                                       lambda _e: self._refresh_agreements())
        tk.Label(buttons, text="Show:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="right")
        columns = ("id", "kind", "counterparty", "status", "player", "official", "expires",
                   "terms", "position", "invalidate")
        self.agreement_tree = ttk.Treeview(parent, columns=columns, show="headings", height=10)
        headings = (("id", "#", 36), ("kind", "Type", 150), ("counterparty", "Counterparty", 150),
                    ("status", "Status", 70), ("player", "Player agreement", 110),
                    ("official", "Official in-game status", 130), ("expires", "Expires", 95),
                    ("terms", "Terms", 220), ("position", "Agreed finish", 130),
                    ("invalidate", "Invalidated by", 200))
        for column, label, width in headings:
            self.agreement_tree.heading(column, text=label)
            self.agreement_tree.column(column, width=width, anchor="w")
        self.agreement_tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.agreement_tree.bind("<<TreeviewSelect>>", self._on_agreement_selected)
        self.agreement_status = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.BLUE,
                                         anchor="w", justify="left", wraplength=1150,
                                         font=("Segoe UI", 9))
        self.agreement_status.pack(fill="x", padx=6, pady=(0, 4))

    def _build_intel(self, parent):
        tk.Label(parent, text="Add, edit, confirm, dispute or retire intelligence by hand. "
                              "Player-confirmed and corrected records are protected; OCR "
                              "observations cannot silently overwrite them.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left",
                 wraplength=1150).pack(fill="x", padx=6, pady=(4, 2))
        form = tk.Frame(parent, bg=widgets.BG)
        form.pack(fill="x", padx=6, pady=4)
        self.intel_kind_var = tk.StringVar(value="diplomacy")
        self.intel_subject_var = tk.StringVar()
        self.intel_attr_var = tk.StringVar(value="relation")
        self.intel_value_var = tk.StringVar()
        self.intel_notes_var = tk.StringVar()
        fields = [("Kind:", self.intel_kind_var, 18, sorted(intel.KIND_CATEGORY)),
                  ("Subject:", self.intel_subject_var, 22, None),
                  ("Attribute:", self.intel_attr_var, 16, None),
                  ("Value:", self.intel_value_var, 24, None),
                  ("Notes:", self.intel_notes_var, 30, None)]
        for index, (label, var, width, values) in enumerate(fields):
            column = 0 if index < 3 else 2
            row = index if index < 3 else index - 3
            tk.Label(form, text=label, bg=widgets.BG, fg=widgets.FG).grid(
                row=row, column=column, sticky="e", padx=(0, 4), pady=2)
            if values:
                ttk.Combobox(form, textvariable=var, values=values, width=width).grid(
                    row=row, column=column + 1, sticky="w", padx=(0, 10), pady=2)
            else:
                ttk.Entry(form, textvariable=var, width=width).grid(
                    row=row, column=column + 1, sticky="w", padx=(0, 10), pady=2)
        buttons = tk.Frame(parent, bg=widgets.BG)
        buttons.pack(fill="x", padx=6, pady=4)
        for label, action in (("Add manual intel", self.add_intel),
                              ("Update selected", self.update_intel),
                              ("Confirm selected", self.confirm_intel),
                              ("Dispute selected", self.dispute_intel),
                              ("Retire selected", self.retire_intel),
                              ("Clear form", self.clear_intel_form)):
            style = "Accent.TButton" if label == "Add manual intel" else "TButton"
            ttk.Button(buttons, text=label, style=style, command=action).pack(
                side="left", padx=(0, 4))
        columns = ("id", "kind", "subject", "attribute", "value", "status", "confirmed",
                   "observed", "notes")
        self.intel_tree = ttk.Treeview(parent, columns=columns, show="headings", height=13)
        for column, label, width in (("id", "#", 40), ("kind", "Kind", 90),
                                     ("subject", "Subject", 140), ("attribute", "Attribute", 100),
                                     ("value", "Value", 160), ("status", "Status", 80),
                                     ("confirmed", "Confirmed", 75), ("observed", "Observed", 110),
                                     ("notes", "Notes", 220)):
            self.intel_tree.heading(column, text=label)
            self.intel_tree.column(column, width=width, anchor="w")
        self.intel_tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.intel_tree.bind("<<TreeviewSelect>>", self._on_intel_selected)
        self.intel_status = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.BLUE,
                                     anchor="w", justify="left", wraplength=1150,
                                     font=("Segoe UI", 9))
        self.intel_status.pack(fill="x", padx=6, pady=(0, 4))

    def _build_alerts(self, parent):
        tk.Label(parent, text="Strategic alerts: verified violations, suspected violations, "
                              "objective risk, strategy conflicts, diplomatic changes and "
                              "information requests.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(fill="x", padx=6, pady=(4, 2))
        alert_bar = tk.Frame(parent, bg=widgets.BG)
        alert_bar.pack(fill="x", padx=6, pady=2)
        ttk.Button(alert_bar, text="Refresh alerts",
                   command=self.app.refresh_command_center).pack(side="left", padx=(0, 4))
        ttk.Button(alert_bar, text="Dismiss selected",
                   command=self.dismiss_alert).pack(side="left", padx=4)
        self.alerts_tree = ttk.Treeview(
            parent, columns=("level", "type", "kind", "title", "detail", "when"),
            show="headings", height=7)
        for column, label, width in (("level", "Level", 65), ("type", "Type", 170),
                                     ("kind", "Kind", 110), ("title", "Alert", 260),
                                     ("detail", "Detail", 380), ("when", "Updated", 120)):
            self.alerts_tree.heading(column, text=label)
            self.alerts_tree.column(column, width=width, anchor="w")
        self.alerts_tree.pack(fill="x", padx=6, pady=4)
        self.alerts_tree.bind("<<TreeviewSelect>>", self._on_alert_selected)
        self.alert_detail = widgets.text_block(parent, height=3, bg=widgets.BG_CARD)
        self.alert_detail.pack(fill="x", padx=6, pady=(0, 4))

        tk.Label(parent, text="Revision history (objectives, instructions and agreements)",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(fill="x", padx=6, pady=(8, 2))
        hist_bar = tk.Frame(parent, bg=widgets.BG)
        hist_bar.pack(fill="x", padx=6, pady=2)
        ttk.Button(hist_bar, text="Restore instructions from selected revision",
                   command=self.restore_instructions).pack(side="left")
        self.history_tree = ttk.Treeview(
            parent, columns=("when", "entity", "action", "summary"), show="headings", height=6)
        for column, label, width in (("when", "When", 130), ("entity", "Entity", 100),
                                     ("action", "Action", 140), ("summary", "Summary", 650)):
            self.history_tree.heading(column, text=label)
            self.history_tree.column(column, width=width, anchor="w")
        self.history_tree.pack(fill="both", expand=True, padx=6, pady=(2, 6))

    def _build_geography(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        tk.Label(bar, text="Geographic intelligence from the Strategic Map, guarded by your "
                           "active agreements and instructions. Advisory only.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(side="left")
        ttk.Button(bar, text="Open Strategic Map",
                   command=lambda: self.app.open_strategic_map(0)).pack(side="right")
        self.geography_text = widgets.text_block(parent, height=18, bg=widgets.BG_CARD)
        self.geography_text.pack(fill="both", expand=True, padx=6, pady=4)
        self.geography_text.configure(state="disabled")

    def _build_economy(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        tk.Label(bar, text="Economic intelligence integrated with Command Center objectives, "
                           "agreements, military memory and the Strategic Map. Advisory only.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(side="left")
        ttk.Button(bar, text="Open Economic Intelligence",
                   command=lambda: self.app.open_economic_intelligence(0)).pack(side="right")
        self.economy_text = widgets.text_block(parent, height=18, bg=widgets.BG_CARD)
        self.economy_text.pack(fill="both", expand=True, padx=6, pady=4)
        self.economy_text.configure(state="disabled")

    # ---------------------------------------------------------------- helpers

    def _set_status(self, label, text: str, colour=widgets.BLUE):
        try:
            label.configure(text=text, fg=colour)
        except tk.TclError:
            pass

    def _campaign_id(self) -> int:
        return int(self.app.campaign_id)

    def _agreement_kind_key(self) -> str:
        raw = self.agreement_kind_var.get().strip()
        return command.normalize_agreement_kind(raw)

    def _set_text_widget(self, widget: tk.Text, value: str):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value or "")

    def _get_text_widget(self, widget: tk.Text) -> str:
        return widget.get("1.0", "end").strip()

    # ---------------------------------------------------------------- refresh

    def refresh(self, force_profile: bool = False):
        campaign_id = self._campaign_id()
        campaign_changed = campaign_id != self._loaded_campaign
        if force_profile or campaign_changed or not self._profile_widgets:
            self._load_profile()
            self._loaded_campaign = campaign_id
        self._refresh_agreements()
        self._refresh_intel()
        self._refresh_alerts_and_history()
        try:
            widgets.set_text(self.geography_text,
                             geography.planning_text(campaign_id, state=getattr(self.app, "state", None)))
            self.geography_text.configure(status="normal" if False else "normal")
            self.geography_text.configure(state="disabled")
        except Exception:                     # noqa: BLE001
            pass
        try:
            widgets.set_text(self.economy_text,
                             economy.planning_text(campaign_id, state=getattr(self.app, "state", None)))
            self.economy_text.configure(state="disabled")
        except Exception:                     # noqa: BLE001
            pass
        try:
            self.summary_label.configure(
                text=command.advisor_summary(campaign_id) + "  |  Advisory only.")
        except Exception:                     # noqa: BLE001
            pass

    def _load_instructions(self, profile: dict | None = None):
        profile = profile or command.get_profile(self._campaign_id())
        self._set_text_widget(self.instructions_text, profile.get("instructions") or "")
        self._update_instructions_meta(profile)

    def _update_instructions_meta(self, profile: dict | None = None):
        profile = profile or command.get_profile(self._campaign_id())
        revision = profile.get("instructions_revision") or 0
        revoked = profile.get("instructions_revoked") or 0
        if profile.get("instructions"):
            meta = (f"Instructions revision {revision}  |  updated "
                    f"{(profile.get('instructions_updated_at') or '')[:16].replace('T', ' ')}")
        elif revoked:
            meta = f"Instructions revoked  |  last change {(profile.get('updated_at') or '')[:16].replace('T', ' ')}"
        else:
            meta = "Instructions: not saved yet."
        try:
            self.instructions_meta.configure(text=meta)
        except tk.TclError:
            pass

    def _load_profile(self):
        profile = command.get_profile(self._campaign_id())
        self._profile_vars["desired_finish"].set(profile.get("desired_finish") or "")
        for key, widget in self._profile_widgets.items():
            self._set_text_widget(widget, profile.get(key) or "")
        self._load_instructions(profile)

    def _refresh_agreements(self):
        if not hasattr(self, "agreement_tree"):
            return
        self.agreement_tree.delete(*self.agreement_tree.get_children())
        wanted = AGREEMENT_FILTERS.get(self.agreement_filter_var.get(), "active")
        try:
            rows = command.agreements(self._campaign_id(), status=wanted,
                                      include_inactive=wanted is None)
        except Exception:                     # noqa: BLE001
            rows = []
        for item in rows:
            self.agreement_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item.get("label") or item.get("kind"), item.get("counterparty"),
                item.get("status"), "Player-confirmed" if item.get("player_confirmed") else "Other",
                item.get("current_official_status") or "unknown", item.get("expires_at") or "-",
                item.get("terms") or "", item.get("agreed_position") or "",
                item.get("conditions_invalidate") or ""))
        if self._selected_agreement and self.agreement_tree.exists(str(self._selected_agreement)):
            self.agreement_tree.selection_set(str(self._selected_agreement))

    def _refresh_intel(self):
        if not hasattr(self, "intel_tree"):
            return
        self.intel_tree.delete(*self.intel_tree.get_children())
        try:
            rows = intel.records(self._campaign_id(), include_stale=True, limit=400)
        except Exception:                     # noqa: BLE001
            rows = []
        for row in rows:
            self.intel_tree.insert("", "end", iid=str(row["id"]), values=(
                row["id"], row["kind"], row["subject"], row.get("attribute") or "",
                row.get("value") or "", intel.display_status(row),
                "yes" if row.get("confirmed") else "no",
                (row.get("observed_at") or "")[:16].replace("T", " "),
                (row.get("notes") or "")[:160]))
        if self._selected_intel and self.intel_tree.exists(str(self._selected_intel)):
            self.intel_tree.selection_set(str(self._selected_intel))

    def _refresh_alerts_and_history(self):
        if not hasattr(self, "alerts_tree"):
            return
        campaign_id = self._campaign_id()
        self.alerts_tree.delete(*self.alerts_tree.get_children())
        try:
            alert_rows = command.alerts(campaign_id)
        except Exception:                     # noqa: BLE001
            alert_rows = []
        for item in alert_rows:
            self.alerts_tree.insert("", "end", iid=str(item["id"]), values=(
                item.get("severity"), command.alert_label(item), item.get("kind"),
                item.get("title"), item.get("detail"),
                (item.get("updated_at") or "")[:16].replace("T", " ")))
        if not alert_rows:
            widgets.set_text(self.alert_detail,
                             "No open strategic alerts. The advisor checks agreements, "
                             "objectives and instructions again after every update.")
        self.history_tree.delete(*self.history_tree.get_children())
        try:
            self._last_history = command.history(campaign_id, limit=120)
        except Exception:                     # noqa: BLE001
            self._last_history = []
        for item in self._last_history:
            self.history_tree.insert("", "end", iid=str(item["id"]), values=(
                (item.get("created_at") or "")[:19].replace("T", " "),
                item.get("entity_type"), item.get("action"), item.get("summary")))
        try:
            self.agreement_status.configure(
                text=f"Active: {sum(1 for row in command.agreements(campaign_id) if row.get('status') == 'active')}  |  "
                     f"Open alerts: {len(alert_rows)}. Add a player-confirmed agreement, or select one to update, "
                     "expire or revoke it.")
        except tk.TclError:
            pass

    # --------------------------------------------------------------- profile

    def save_profile(self):
        fields = {"desired_finish": self._profile_vars["desired_finish"].get()}
        for key, widget in self._profile_widgets.items():
            fields[key] = self._get_text_widget(widget)
        try:
            profile = command.save_profile(self._campaign_id(), fields)
            self._set_status(self.objectives_status,
                             "Objectives saved. The advisor now uses them.")
            self._update_instructions_meta(profile)
            self.app.command_changed("Campaign objectives updated")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.objectives_status, f"Could not save objectives: {exc}",
                             widgets.RED)

    def save_instructions(self):
        try:
            profile = command.save_instructions(self._campaign_id(),
                                                self._get_text_widget(self.instructions_text))
            self._set_status(self.objectives_status,
                             "Campaign instructions saved. The advisor must follow them.")
            self._load_instructions(profile)
            self.app.command_changed("Campaign instructions updated")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.objectives_status, f"Could not save instructions: {exc}",
                             widgets.RED)

    def revoke_instructions(self):
        try:
            profile = command.revoke_instructions(self._campaign_id())
            self._set_text_widget(self.instructions_text, "")
            self._set_status(self.objectives_status,
                             "Campaign instructions revoked. Earlier revisions stay in history.")
            self._update_instructions_meta(profile)
            self.app.command_changed("Campaign instructions revoked")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.objectives_status, f"Could not revoke instructions: {exc}",
                             widgets.RED)

    # ------------------------------------------------------------ agreements

    def _on_agreement_selected(self, _event=None):
        selection = self.agreement_tree.selection()
        if not selection:
            return
        try:
            agreement_id = int(selection[0])
            rows = command.agreements(self._campaign_id())
            item = next((row for row in rows if row["id"] == agreement_id), None)
            if item is None:
                return
            self._selected_agreement = agreement_id
            self.agreement_kind_var.set(item.get("label") or command.agreement_label(item["kind"]))
            self.agreement_cp_var.set(item.get("counterparty") or "")
            self.agreement_pos_var.set(item.get("agreed_position") or "")
            self.agreement_terms_var.set(item.get("terms") or "")
            self.agreement_invalidate_var.set(item.get("conditions_invalidate") or "")
            self.agreement_expires_var.set(item.get("expires_at") or "")
        except Exception:                     # noqa: BLE001
            pass

    def clear_agreement_form(self):
        self._selected_agreement = None
        self.agreement_kind_var.set(command.AGREEMENT_KINDS["non_aggression"])
        for var in (self.agreement_cp_var, self.agreement_pos_var, self.agreement_terms_var,
                    self.agreement_invalidate_var, self.agreement_expires_var):
            var.set("")
        self.agreement_tree.selection_remove(self.agreement_tree.selection())

    def add_agreement(self):
        try:
            kind = self._agreement_kind_key()
            agreement_id = command.add_agreement(
                self._campaign_id(), kind, self.agreement_cp_var.get().strip(),
                terms=self.agreement_terms_var.get().strip(),
                agreed_position=self.agreement_pos_var.get().strip(),
                conditions_invalidate=self.agreement_invalidate_var.get().strip(),
                expires_at=self.agreement_expires_var.get().strip() or None)
            self._selected_agreement = agreement_id
            self._set_status(self.agreement_status,
                             f"Player-confirmed {command.agreement_label(kind)} #{agreement_id} saved. "
                             "This is separate from official in-game status.")
            self._refresh_agreements()
            self.app.command_changed("Diplomatic agreement added")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.agreement_status, f"Could not add agreement: {exc}", widgets.RED)

    def update_agreement(self):
        if not self._selected_agreement:
            self._set_status(self.agreement_status, "Select an agreement first.", widgets.ORANGE)
            return
        try:
            command.update_agreement(
                self._selected_agreement, kind=self._agreement_kind_key(),
                counterparty=self.agreement_cp_var.get().strip(),
                terms=self.agreement_terms_var.get().strip(),
                agreed_position=self.agreement_pos_var.get().strip(),
                conditions_invalidate=self.agreement_invalidate_var.get().strip(),
                expires_at=self.agreement_expires_var.get().strip() or None)
            self._set_status(self.agreement_status,
                             f"Agreement #{self._selected_agreement} updated. History kept.")
            self._refresh_agreements()
            self.app.command_changed("Diplomatic agreement updated")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.agreement_status, f"Could not update agreement: {exc}",
                             widgets.RED)

    def expire_agreement(self):
        if not self._selected_agreement:
            self._set_status(self.agreement_status, "Select an agreement first.", widgets.ORANGE)
            return
        try:
            command.expire_agreement(self._selected_agreement)
            self._set_status(self.agreement_status,
                             f"Agreement #{self._selected_agreement} marked expired and kept in history.")
            self._refresh_agreements()
            self.app.command_changed("Diplomatic agreement expired")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.agreement_status, f"Could not expire agreement: {exc}",
                             widgets.RED)

    def revoke_agreement(self):
        if not self._selected_agreement:
            self._set_status(self.agreement_status, "Select an agreement first.", widgets.ORANGE)
            return
        try:
            command.revoke_agreement(self._selected_agreement)
            self._set_status(self.agreement_status,
                             f"Agreement #{self._selected_agreement} revoked and kept in history.")
            self._refresh_agreements()
            self.app.command_changed("Diplomatic agreement revoked")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.agreement_status, f"Could not revoke agreement: {exc}",
                             widgets.RED)

    # --------------------------------------------------------------- intel

    def _on_intel_selected(self, _event=None):
        selection = self.intel_tree.selection()
        if not selection:
            return
        try:
            record_id = int(selection[0])
            rows = intel.records(self._campaign_id(), include_stale=True, limit=1000)
            row = next((item for item in rows if item["id"] == record_id), None)
            if row is None:
                return
            self._selected_intel = record_id
            self.intel_kind_var.set(row.get("kind") or "")
            self.intel_subject_var.set(row.get("subject") or "")
            self.intel_attr_var.set(row.get("attribute") or "")
            self.intel_value_var.set(row.get("value") or "")
            self.intel_notes_var.set(row.get("notes") or "")
        except Exception:                     # noqa: BLE001
            pass

    def clear_intel_form(self):
        self._selected_intel = None
        self.intel_kind_var.set("diplomacy")
        self.intel_subject_var.set("")
        self.intel_attr_var.set("relation")
        self.intel_value_var.set("")
        self.intel_notes_var.set("")
        self.intel_tree.selection_remove(self.intel_tree.selection())

    def add_intel(self):
        try:
            record_id = intel.manual_add(
                self._campaign_id(), self.intel_kind_var.get().strip(),
                self.intel_subject_var.get().strip(), self.intel_attr_var.get().strip(),
                self.intel_value_var.get().strip(), notes=self.intel_notes_var.get().strip())
            self._selected_intel = record_id
            command.log_history(self._campaign_id(), "intel", record_id, "manual_add",
                                f"Manual intelligence added: {self.intel_kind_var.get()} "
                                f"{self.intel_subject_var.get()} = {self.intel_value_var.get()}")
            self._set_status(self.intel_status,
                             f"Manual intelligence #{record_id} saved. It is player-confirmed.")
            self._refresh_intel()
            self.app.command_changed("Intelligence correction added")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.intel_status, f"Could not add intelligence: {exc}", widgets.RED)

    def update_intel(self):
        if not self._selected_intel:
            self._set_status(self.intel_status, "Select an intelligence record first.",
                             widgets.ORANGE)
            return
        try:
            updated = intel.manual_edit(
                self._selected_intel, self.intel_kind_var.get().strip(),
                self.intel_subject_var.get().strip(), self.intel_attr_var.get().strip(),
                self.intel_value_var.get().strip(), notes=self.intel_notes_var.get().strip())
            command.log_history(
                self._campaign_id(), "intel", self._selected_intel, "manual_edit",
                f"Intelligence record #{self._selected_intel} edited by the player: "
                f"{updated.get('subject')} {updated.get('attribute') or ''} = {updated.get('value')}")
            self._set_status(self.intel_status,
                             f"Intelligence #{self._selected_intel} updated and confirmed by the player.")
            self._refresh_intel()
            self.app.command_changed("Intelligence correction edited")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.intel_status, f"Could not update intelligence: {exc}",
                             widgets.RED)

    def _intel_action(self, action: str, verb: str):
        if not self._selected_intel:
            self._set_status(self.intel_status, "Select an intelligence record first.",
                             widgets.ORANGE)
            return
        try:
            if action == "confirm":
                intel.confirm([self._selected_intel], True)
            elif action == "dispute":
                intel.dispute(self._selected_intel, "Disputed by the player in Command Center.")
            elif action == "retire":
                intel.retire(self._selected_intel, "Retired by the player in Command Center.")
            command.log_history(
                self._campaign_id(), "intel", self._selected_intel, f"manual_{action}",
                f"Intelligence record #{self._selected_intel} {verb} by the player.")
            self._set_status(self.intel_status,
                             f"Intelligence #{self._selected_intel} {verb}. OCR cannot overwrite it.")
            self._refresh_intel()
            self.app.command_changed(f"Intelligence record {verb}")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.intel_status, f"Could not {action} intelligence: {exc}",
                             widgets.RED)

    def confirm_intel(self):
        self._intel_action("confirm", "confirmed")

    def dispute_intel(self):
        self._intel_action("dispute", "disputed")

    def retire_intel(self):
        self._intel_action("retire", "retired")

    # --------------------------------------------------------------- alerts

    def _on_alert_selected(self, _event=None):
        selection = self.alerts_tree.selection()
        if not selection:
            return
        try:
            self._selected_alert = int(selection[0])
            values = self.alerts_tree.item(selection[0], "values")
            widgets.set_text(
                self.alert_detail,
                f"[{values[1]}] {values[3]}\n{values[4]}\n"
                "Verified violations come from official in-game status. Suspected violations "
                "come from incomplete or indirect evidence and need confirmation.")
        except Exception:                     # noqa: BLE001
            pass

    def dismiss_alert(self):
        if not self._selected_alert:
            return
        try:
            command.dismiss_alert(self._selected_alert)
            self._selected_alert = None
            self.app.refresh_command_center()
        except Exception:                     # noqa: BLE001
            pass

    def restore_instructions(self):
        selection = self.history_tree.selection()
        if not selection:
            self._set_status(self.objectives_status,
                             "Select an instructions revision in History first.", widgets.ORANGE)
            return
        try:
            history_id = int(selection[0])
            item = next((row for row in self._last_history if row["id"] == history_id), None)
            if not item or item.get("entity_type") != "profile":
                self._set_status(self.objectives_status,
                                 "Select an instructions revision in History first.", widgets.ORANGE)
                return
            instructions = (item.get("snapshot") or {}).get("instructions") or ""
            profile = command.save_instructions(
                self._campaign_id(), instructions,
                note=f"Campaign instructions restored from revision history (#{history_id}).")
            self._load_instructions(profile)
            self._set_status(self.objectives_status,
                             f"Instructions restored from history record #{history_id}.")
            self.app.command_changed("Campaign instructions restored from history")
        except Exception as exc:             # noqa: BLE001
            self._set_status(self.objectives_status, f"Could not restore instructions: {exc}",
                             widgets.RED)
