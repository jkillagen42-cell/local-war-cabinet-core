"""Military Intelligence UI: briefing, army memory, identities, requests, guided
collection and combat assessment.

Advisory only. Live reconnaissance writes provisional observations; the player
confirms uncertain identities and sides before they change advice. The app never
clicks or sends input to the game.
"""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import filedialog, ttk

from .. import army_detail, economy, engagement, geography, military, rules
from . import widgets

SIDE_CHOICES = ["friendly", "allied", "neutral", "hostile", "unknown"]
KIND_CHOICES = ["coalition", "nation", "faction", "alliance", "other"]
ROLE_CHOICES = ["own", "partner", "enemy", "neutral", "other"]
TERRAIN_CHOICES = list(rules.TERRAINS)

ARMY_COLUMNS = [
    ("record", "Rec", 40), ("army_id", "ID", 48), ("name", "Army", 165),
    ("side", "Side", 68), ("owner", "Owner", 92), ("coalition", "Coalition", 92),
    ("location", "Location", 95), ("status", "Status", 85),
    ("health", "Health / condition", 108), ("speed", "Speed", 50),
    ("terrain", "Terrain", 88), ("confidence", "Conf.", 52),
    ("freshness", "Freshness", 64), ("uncertain", "Uncertain / missing", 145),
    ("composition", "Composition", 230), ("units", "Units", 48),
    ("destination", "Destination / arrival", 135), ("seen", "Last seen", 115),
    ("confirmed", "Confirmed", 78), ("source", "Source", 90),
]


def _split_names(text: str) -> list[str]:
    return [part.strip() for part in (text or "").replace(";", ",").split(",") if part.strip()]


def _number(text):
    text = str(text or "").strip()
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"'{text}' is not a number")


class MilitaryCenter(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._selected_identity: int | None = None
        self._armies_cache: list[dict] = []
        self._army_sort: tuple[str, bool] | None = None
        self._combat_choices: dict[str, int] = {}
        self._last_engagement: dict | None = None
        self._build()
        self.refresh()

    # ------------------------------------------------------------------ build

    def _cid(self) -> int | None:
        try:
            return int(self.app.campaign_id)
        except Exception:                     # noqa: BLE001
            return None

    def _build(self):
        top = tk.Frame(self, bg=widgets.BG)
        top.pack(fill="x", pady=(4, 2))
        tk.Label(top, text="MILITARY INTELLIGENCE", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(top, text="  Campaign memory and threat assessment. Advisory only; no game "
                           "commands are sent.", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=4)
        self.summary_label = tk.Label(self, text="", bg=widgets.BG, fg=widgets.FG,
                                      anchor="w", justify="left", wraplength=1200,
                                      font=("Segoe UI Semibold", 10))
        self.summary_label.pack(fill="x", pady=(0, 4))
        self.status_label = tk.Label(self, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                     anchor="w", justify="left", wraplength=1200)
        self.status_label.pack(fill="x", pady=(0, 2))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_briefing(self._new_tab("Campaign Briefing"))
        self._build_armies(self._new_tab("Armies & Memory"))
        self._build_identities(self._new_tab("Diplomatic Identities"))
        self._build_threats(self._new_tab("Threats & Information Requests"))
        self._build_guided(self._new_tab("Guided Collection"))
        self._build_combat(self._new_tab("Combat Assessment"))
        self._build_geography(self._new_tab("Geography & Planning"))
        self._build_economy(self._new_tab("Economic & Planning"))

    def _new_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _tree(self, parent, columns: list[tuple[str, str, int]],
              headings: dict | None = None) -> ttk.Treeview:
        frame = tk.Frame(parent, bg=widgets.BG)
        frame.pack(fill="both", expand=True, padx=4, pady=4)
        holder = tk.Frame(frame, bg=widgets.BG)
        holder.pack(fill="both", expand=True)
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        tree = ttk.Treeview(holder, columns=[key for key, _label, _width in columns],
                            show="headings", height=13)
        for key, label, width in columns:
            command = (headings or {}).get(key)
            if command is not None:
                tree.heading(key, text=label, command=command)
            else:
                tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=35, anchor="w", stretch=True)
        scroll_y = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        scroll_x = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        tree.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        return tree

    def _build_briefing(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        ttk.Button(bar, text="Refresh briefing", command=self.refresh).pack(side="left")
        tk.Label(bar, text="  Objectives, agreements, forces, threats, combat estimates, changes, "
                           "missing information and priorities.", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=6)
        self.briefing_text = widgets.text_block(parent, height=26)
        self.briefing_text.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def _build_armies(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        ttk.Button(bar, text="Confirm selected", style="Accent.TButton",
                   command=self.confirm_selected_army).pack(side="left", padx=(0, 6))
        tk.Label(bar, text="Side:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.side_var = tk.StringVar(value="friendly")
        ttk.Combobox(bar, textvariable=self.side_var, values=SIDE_CHOICES, width=9,
                     state="readonly").pack(side="left", padx=4)
        ttk.Button(bar, text="Set side", command=self.set_selected_side).pack(side="left", padx=4)
        ttk.Button(bar, text="Edit selected...", command=self.edit_selected_army).pack(
            side="left", padx=(8, 4))
        tk.Label(bar, text="Search:", bg=widgets.BG, fg=widgets.FG).pack(side="left", padx=(10, 2))
        self.army_search_var = tk.StringVar(value="")
        search_entry = ttk.Entry(bar, textvariable=self.army_search_var, width=22)
        search_entry.pack(side="left", padx=4)
        search_entry.bind("<KeyRelease>", lambda _e: self._apply_army_filter())
        ttk.Button(bar, text="Clear", command=self._clear_army_search).pack(side="left", padx=2)
        tk.Label(parent, text="Click a column heading to sort. Select a row to see confidence, "
                              "freshness, missing fields, OCR notes and history. "
                              "Only visible data is recorded; missing from view is not destroyed.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", font=("Segoe UI", 9)).pack(
            fill="x", padx=6, pady=(0, 2))
        self.armies_tree = self._tree(parent, ARMY_COLUMNS,
                                      headings={key: (lambda k=key: self._sort_armies(k))
                                                for key, _l, _w in ARMY_COLUMNS})
        self.armies_tree.bind("<<TreeviewSelect>>", self._on_army_selected)
        tk.Label(parent, text="History / detail:", bg=widgets.BG, fg=widgets.FG_DIM,
                 anchor="w").pack(fill="x", padx=6)
        self.army_detail = widgets.text_block(parent, height=8)
        self.army_detail.pack(fill="x", padx=6, pady=(0, 6))

    def _build_identities(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        tk.Label(bar, text="Name:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.identity_name = tk.StringVar()
        ttk.Entry(bar, textvariable=self.identity_name, width=22).pack(side="left", padx=(4, 8))
        tk.Label(bar, text="Kind:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.identity_kind = tk.StringVar(value="coalition")
        ttk.Combobox(bar, textvariable=self.identity_kind, values=KIND_CHOICES, width=10,
                     state="readonly").pack(side="left", padx=(4, 8))
        tk.Label(bar, text="Role:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.identity_role = tk.StringVar(value="other")
        ttk.Combobox(bar, textvariable=self.identity_role, values=ROLE_CHOICES, width=9,
                     state="readonly").pack(side="left", padx=(4, 8))
        bar2 = tk.Frame(parent, bg=widgets.BG)
        bar2.pack(fill="x", padx=6, pady=(0, 2))
        tk.Label(bar2, text="Aliases (comma separated):", bg=widgets.BG,
                 fg=widgets.FG).pack(side="left")
        self.identity_aliases = tk.StringVar()
        ttk.Entry(bar2, textvariable=self.identity_aliases, width=26).pack(side="left", padx=(4, 8))
        tk.Label(bar2, text="Members (comma separated):", bg=widgets.BG,
                 fg=widgets.FG).pack(side="left")
        self.identity_members = tk.StringVar()
        ttk.Entry(bar2, textvariable=self.identity_members, width=26).pack(side="left", padx=(4, 8))
        ttk.Button(bar2, text="Propose (needs confirmation)", command=self.propose_identity).pack(
            side="left", padx=4)
        ttk.Button(bar2, text="Add confirmed", command=lambda: self.add_identity(True)).pack(
            side="left", padx=4)
        bar3 = tk.Frame(parent, bg=widgets.BG)
        bar3.pack(fill="x", padx=6, pady=(0, 2))
        ttk.Button(bar3, text="Confirm selected identity and links",
                   style="Accent.TButton", command=self.confirm_selected_identity).pack(
            side="left", padx=(0, 6))
        tk.Label(bar3, text="Uncertain aliases and members stay inactive until you confirm them.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left", padx=6)
        self.identities_tree = self._tree(parent, [
            ("id", "ID", 40), ("name", "Canonical name", 170), ("kind", "Kind", 80),
            ("role", "Role", 70), ("status", "Status", 135),
            ("aliases", "Aliases (confirmed / proposed)", 300),
            ("members", "Members (confirmed / proposed)", 300),
        ])
        self.identities_tree.bind("<<TreeviewSelect>>", self._on_identity_selected)

    def _build_threats(self, parent):
        tk.Label(parent, text="Assessed forces (capability is kept separate from hostile intent)",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(fill="x", padx=6, pady=(4, 0))
        self.threats_tree = self._tree(parent, [
            ("level", "Level", 75), ("name", "Army", 190), ("owner", "Owner", 110),
            ("coalition", "Coalition", 110),
            ("side", "Side", 80), ("capability", "Capability", 70),
            ("intent", "Intent", 220), ("location", "Location", 110),
            ("terrain", "Terrain", 90), ("freshness", "Freshness", 80),
            ("basis", "Intent basis", 260),
        ])
        tk.Label(parent, text="Missing information — open the named in-game panel yourself",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(fill="x", padx=6, pady=(4, 0))
        self.requests_tree = self._tree(parent, [
            ("priority", "Priority", 70), ("panel", "Open this panel", 170),
            ("target", "Target", 220), ("reason", "What is missing and why", 620),
        ])

    def _build_guided(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        ttk.Button(bar, text="Import Army Information panel(s)", style="Accent.TButton",
                   command=self.import_guided_panels).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Refresh guide", command=self.refresh).pack(side="left", padx=4)
        tk.Label(bar, text="  Manual navigation only: you open the panel and capture a screenshot; "
                           "the app reads it locally with OCR.", bg=widgets.BG, fg=widgets.FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=6)
        self.guided_progress_label = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.FG,
                                              anchor="w", justify="left", wraplength=1180,
                                              font=("Segoe UI Semibold", 10))
        self.guided_progress_label.pack(fill="x", padx=6, pady=(2, 2))
        self.guided_result_label = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.BLUE,
                                            anchor="w", justify="left", wraplength=1180,
                                            font=("Segoe UI", 9))
        self.guided_result_label.pack(fill="x", padx=6, pady=(0, 2))
        self.guided_text = widgets.text_block(parent, height=25)
        self.guided_text.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def _build_geography(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        tk.Label(bar, text="Geographic intelligence from the Strategic Map, integrated with "
                           "military memory. Advisory only.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(side="left")
        ttk.Button(bar, text="Open Strategic Map",
                   command=lambda: self.app.open_strategic_map(0)).pack(side="right")
        self.geography_text = widgets.text_block(parent, height=18, bg=widgets.BG_CARD)
        self.geography_text.pack(fill="both", expand=True, padx=6, pady=4)
        self.geography_text.configure(state="disabled")

    def _build_economy(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(4, 2))
        tk.Label(bar, text="Economic intelligence integrated with military memory and the "
                           "Strategic Map. Advisory only.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w").pack(side="left")
        ttk.Button(bar, text="Open Economic Intelligence",
                   command=lambda: self.app.open_economic_intelligence(0)).pack(side="right")
        self.economy_text = widgets.text_block(parent, height=18, bg=widgets.BG_CARD)
        self.economy_text.pack(fill="both", expand=True, padx=6, pady=4)
        self.economy_text.configure(state="disabled")

    def _build_combat(self, parent):
        row1 = tk.Frame(parent, bg=widgets.BG)
        row1.pack(fill="x", padx=6, pady=(4, 2))
        tk.Label(row1, text="Friendly army:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.friendly_combo_var = tk.StringVar()
        self.friendly_combo = ttk.Combobox(row1, textvariable=self.friendly_combo_var, width=56,
                                           state="readonly")
        self.friendly_combo.pack(side="left", padx=(4, 10))
        tk.Label(row1, text="Opposing army:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.opposing_combo_var = tk.StringVar()
        self.opposing_combo = ttk.Combobox(row1, textvariable=self.opposing_combo_var, width=56,
                                           state="readonly")
        self.opposing_combo.pack(side="left", padx=(4, 4))

        row2 = tk.Frame(parent, bg=widgets.BG)
        row2.pack(fill="x", padx=6, pady=(0, 2))
        self.friendly_attacks_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row2, text="Friendly attacks (default: friendly defends)",
                        variable=self.friendly_attacks_var).pack(side="left", padx=(0, 8))
        tk.Label(row2, text="Friendly terrain:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.engagement_friendly_terrain = tk.StringVar(value="plains")
        ttk.Combobox(row2, textvariable=self.engagement_friendly_terrain, values=TERRAIN_CHOICES,
                     width=11, state="readonly").pack(side="left", padx=(2, 8))
        tk.Label(row2, text="Opposing terrain:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.engagement_opposing_terrain = tk.StringVar(value="plains")
        ttk.Combobox(row2, textvariable=self.engagement_opposing_terrain, values=TERRAIN_CHOICES,
                     width=11, state="readonly").pack(side="left", padx=(2, 8))
        self.engagement_friendly_home = tk.BooleanVar(value=False)
        ttk.Checkbutton(row2, text="Friendly in core (+15%)",
                        variable=self.engagement_friendly_home).pack(side="left", padx=4)
        self.engagement_opposing_home = tk.BooleanVar(value=False)
        ttk.Checkbutton(row2, text="Opposing in core (+15%)",
                        variable=self.engagement_opposing_home).pack(side="left", padx=4)

        row3 = tk.Frame(parent, bg=widgets.BG)
        row3.pack(fill="x", padx=6, pady=(0, 4))
        tk.Label(row3, text="Friendly fort reduction %:", bg=widgets.BG,
                 fg=widgets.FG_DIM).pack(side="left")
        self.engagement_friendly_fort = tk.StringVar(value="0")
        ttk.Entry(row3, textvariable=self.engagement_friendly_fort, width=6).pack(side="left", padx=4)
        tk.Label(row3, text="Opposing fort reduction %:", bg=widgets.BG,
                 fg=widgets.FG_DIM).pack(side="left")
        self.engagement_opposing_fort = tk.StringVar(value="0")
        ttk.Entry(row3, textvariable=self.engagement_opposing_fort, width=6).pack(side="left", padx=4)
        tk.Label(row3, text="Runs:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left", padx=(8, 0))
        self.engagement_runs = tk.StringVar(value="120")
        ttk.Entry(row3, textvariable=self.engagement_runs, width=6).pack(side="left", padx=4)
        ttk.Button(row3, text="Compare armies", style="Accent.TButton",
                   command=self.run_comparison).pack(side="left", padx=(10, 4))
        ttk.Button(row3, text="Send friendly to Combat Calculator",
                   command=lambda: self.send_army_to_combat("friendly")).pack(side="left", padx=4)
        ttk.Button(row3, text="Send opposing to Combat Calculator",
                   command=lambda: self.send_army_to_combat("opposing")).pack(side="left", padx=4)
        tk.Label(parent, text="Uses complete visible unit tables, the active versioned ruleset, "
                              "terrain, home defence, fortification reduction, air/artillery "
                              "support and unit counters. Missing data is listed as uncertainty; "
                              "no hidden information is assumed.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left", wraplength=1180,
                 font=("Segoe UI", 9)).pack(fill="x", padx=6, pady=(0, 2))
        self.combat_assessment_output = widgets.text_block(parent, height=24)
        self.combat_assessment_output.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    # --------------------------------------------------------------- actions

    def _status(self, message: str, colour: str | None = None) -> None:
        try:
            self.status_label.configure(text=message, fg=colour or widgets.FG_DIM)
        except tk.TclError:
            pass

    def _on_identity_selected(self, _event=None):
        selection = self.identities_tree.selection()
        if selection:
            try:
                self._selected_identity = int(selection[0])
            except ValueError:
                self._selected_identity = None
        else:
            self._selected_identity = None

    def _selected_army_id(self) -> int | None:
        selection = self.armies_tree.selection()
        if not selection:
            return None
        try:
            return int(selection[0])
        except ValueError:
            return None

    def _on_army_selected(self, _event=None):
        record_id = self._selected_army_id()
        if record_id is None:
            return
        try:
            record = military.get_army(record_id)
        except Exception:                     # noqa: BLE001
            record = None
        if not record:
            return
        lines = [
            f"#{record.get('army_id') or '-'} {record.get('name') or record.get('display_name')}"
            f" | owner {record.get('owner') or 'unknown'}"
            f" | coalition {record.get('coalition') or 'unknown'}"
            f" | side {record.get('side')} ({record.get('side_basis') or 'unconfirmed'})",
            f"Location {record.get('location') or 'unknown'}"
            f" | destination {record.get('destination') or '-'}"
            f" | arrival {record.get('arrival_text') or '-'}"
            + (f" (~{record.get('arrival_seconds')} s)" if record.get("arrival_seconds") is not None else "")
            + f" | status {record.get('status') or 'unknown'}",
        ]
        health = "not visible"
        if record.get("health_current") is not None and record.get("health_max") is not None:
            health = f"{record['health_current']:g}/{record['health_max']:g}"
        if record.get("health_percent") is not None:
            health += f" ({record['health_percent']:.0f}%)"
        lines.append(
            f"Health {health} | speed "
            + (f"{record['speed']:g}" if record.get("speed") is not None else "not visible")
            + f" | terrain {record.get('terrain') or 'not visible'}"
            + (f" ({record['terrain_modifier']:+g}%)" if record.get("terrain_modifier") is not None else "")
            + (f" | speed mod {record['speed_modifier']:+g}%" if record.get("speed_modifier") is not None else ""))
        if record.get("combat_stats"):
            lines.append("Visible combat statistics: " + ", ".join(
                f"{key}={value}" for key, value in record["combat_stats"].items()))
        else:
            lines.append("Visible combat statistics: not visible")
        lines.append(
            f"Confidence {float(record.get('confidence') or 0):.0%} "
            f"({record.get('confidence_label')}) | {'CONFIRMED' if record.get('confirmed') else 'PROVISIONAL'}"
            f" | freshness {record.get('freshness')} | source {record.get('source_kind')}")
        if record.get("missing_fields"):
            lines.append("Missing: " + ", ".join(record["missing_fields"]))
        if record.get("uncertain_fields"):
            lines.append("Uncertain OCR fields (verify by hand): " + ", ".join(record["uncertain_fields"]))
        if record.get("ocr_notes"):
            lines.append("OCR notes: " + record["ocr_notes"])
        if record.get("notes"):
            lines.append(f"Notes: {record['notes']}")
        try:
            history = military.army_history(record["campaign_id"], record_id=record["id"], limit=12)
        except Exception:                     # noqa: BLE001
            history = []
        for row in history:
            detail = ""
            changes = row.get("changes") or {}
            if row.get("action") == "composition_event" and isinstance(changes, dict):
                bits = []
                for label, key in (("reinforcements", "reinforcements"), ("losses", "losses"),
                                   ("level changes", "level_changes"), ("added", "added")):
                    if changes.get(key):
                        bits.append(f"{label}: {changes[key]}")
                detail = "; ".join(bits)
            elif row.get("action") in ("possible_split", "possible_merge") and isinstance(changes, dict):
                detail = changes.get("reason") or "possible only; not confirmed"
            elif isinstance(changes, dict) and changes:
                keys = ", ".join(str(key) for key in changes)
                detail = f"changed: {keys}"
            lines.append(
                f"{str(row.get('observed_at') or '')[:16]} {row.get('action')} "
                f"conf {float(row.get('confidence') or 0):.0%} {detail}".rstrip())
        widgets.set_text(self.army_detail, "\n".join(lines[:30]))
        self.army_detail.configure(state="disabled")

    def confirm_selected_army(self):
        record_id = self._selected_army_id()
        if record_id is None:
            self._status("Select an army first.")
            return
        try:
            record = military.confirm_army(record_id)
            self._status(f"Confirmed {record.get('display_name')}.", widgets.GREEN)
            self.refresh()
        except Exception as exc:              # noqa: BLE001
            self._status(f"Could not confirm army: {exc}", widgets.RED)

    def set_selected_side(self):
        record_id = self._selected_army_id()
        if record_id is None:
            self._status("Select an army first.")
            return
        try:
            record = military.update_army(record_id, side=self.side_var.get())
            self._status(f"Set {record.get('display_name')} to {record.get('side')} "
                         "(player-confirmed).", widgets.GREEN)
            self.refresh()
        except Exception as exc:              # noqa: BLE001
            self._status(f"Could not set side: {exc}", widgets.RED)

    def update_selected_army(self, fields: dict) -> dict:
        """Apply a dictionary of corrections to the selected army record."""
        record_id = self._selected_army_id()
        if record_id is None:
            self._status("Select an army first.")
            raise ValueError("Select an army first.")
        prepared = dict(fields or {})
        if "composition_text" in prepared:
            prepared["unit_types"] = military.parse_composition_text(
                str(prepared.pop("composition_text") or ""))
        if "combat_stats_text" in prepared:
            raw = str(prepared.pop("combat_stats_text") or "").strip()
            if raw:
                try:
                    prepared["combat_stats"] = json.loads(raw) if raw.startswith("{") else {
                        part.split("=", 1)[0].strip(): _number(part.split("=", 1)[1])
                        for part in raw.split(",") if "=" in part}
                except (ValueError, json.JSONDecodeError) as exc:
                    raise ValueError(f"Combat stats must be JSON or key=value pairs: {exc}")
            else:
                prepared["combat_stats"] = {}
        for key in ("health_current", "health_max", "health_percent", "speed",
                    "terrain_modifier", "speed_modifier"):
            if key in prepared:
                prepared[key] = _number(prepared[key])
        record = military.update_army(record_id, **prepared)
        self._status(f"Saved corrections for {record.get('display_name')} (player-confirmed).",
                     widgets.GREEN)
        self.refresh()
        return record

    def edit_selected_army(self):
        record_id = self._selected_army_id()
        if record_id is None:
            self._status("Select an army first.")
            return
        record = military.get_army(record_id)
        if not record:
            self._status("Army record not found.")
            return
        dialog = tk.Toplevel(self)
        dialog.title(f"Edit army record #{record_id}")
        dialog.configure(bg=widgets.BG)
        dialog.transient(self.winfo_toplevel())
        fields = [
            ("army_id", "Army ID"), ("name", "Army name"), ("owner", "Owning nation"),
            ("coalition", "Coalition"), ("location", "Location"), ("destination", "Destination"),
            ("arrival_text", "Arrival text"), ("status", "Status / combat status"),
            ("health_current", "Health current"), ("health_max", "Health max"),
            ("health_percent", "Health %"), ("speed", "Speed"),
            ("terrain", "Terrain"), ("terrain_modifier", "Terrain modifier %"),
            ("speed_modifier", "Speed modifier %"),
        ]
        variables: dict[str, tk.StringVar] = {}
        r = 0
        for key, label in fields:
            tk.Label(dialog, text=label, bg=widgets.BG, fg=widgets.FG).grid(
                row=r, column=0, sticky="w", padx=8, pady=2)
            value = record.get(key)
            var = tk.StringVar(value="" if value is None else str(value))
            variables[key] = var
            ttk.Entry(dialog, textvariable=var, width=46).grid(row=r, column=1, sticky="w",
                                                               padx=6, pady=2)
            r += 1
        tk.Label(dialog, text="Side", bg=widgets.BG, fg=widgets.FG).grid(
            row=r, column=0, sticky="w", padx=8, pady=2)
        side_var = tk.StringVar(value=record.get("side") or "unknown")
        ttk.Combobox(dialog, textvariable=side_var, values=SIDE_CHOICES, width=16,
                     state="readonly").grid(row=r, column=1, sticky="w", padx=6, pady=2)
        r += 1
        tk.Label(dialog, text="Composition (one per line: 'Medium Tank x4 L2 85%')",
                 bg=widgets.BG, fg=widgets.FG).grid(row=r, column=0, sticky="nw", padx=8, pady=2)
        composition_text = "\n".join(
            f"{unit.get('type')} x{unit.get('count')}"
            + (f" L{unit.get('level')}" if unit.get("level") is not None else "")
            + (f" {unit.get('hp_percent'):g}%" if unit.get("hp_percent") is not None else "")
            for unit in record.get("unit_types") or [])
        comp_box = widgets.text_block(dialog, height=6)
        widgets.set_text(comp_box, composition_text)
        comp_box.grid(row=r, column=1, sticky="w", padx=6, pady=2)
        r += 1
        tk.Label(dialog, text="Combat stats (JSON, or 'attack=10, defense=20')",
                 bg=widgets.BG, fg=widgets.FG).grid(row=r, column=0, sticky="w", padx=8, pady=2)
        stats_var = tk.StringVar(value=json.dumps(record.get("combat_stats") or {}))
        ttk.Entry(dialog, textvariable=stats_var, width=46).grid(row=r, column=1, sticky="w",
                                                                 padx=6, pady=2)
        r += 1
        tk.Label(dialog, text="Notes", bg=widgets.BG, fg=widgets.FG).grid(
            row=r, column=0, sticky="w", padx=8, pady=2)
        notes_var = tk.StringVar(value=record.get("notes") or "")
        ttk.Entry(dialog, textvariable=notes_var, width=46).grid(row=r, column=1, sticky="w",
                                                                 padx=6, pady=2)
        r += 1
        error_label = tk.Label(dialog, text="", bg=widgets.BG, fg=widgets.RED, anchor="w")
        error_label.grid(row=r, column=0, columnspan=2, sticky="w", padx=8, pady=2)
        r += 1

        def save():
            try:
                payload = {key: var.get().strip() for key, var in variables.items()}
                payload["side"] = side_var.get()
                payload["composition_text"] = comp_box.get("1.0", "end").strip()
                payload["combat_stats_text"] = stats_var.get().strip()
                payload["notes"] = notes_var.get().strip()
                self.update_selected_army(payload)
            except Exception as exc:          # noqa: BLE001
                error_label.configure(text=str(exc))
                return
            dialog.destroy()

        buttons = tk.Frame(dialog, bg=widgets.BG)
        buttons.grid(row=r, column=0, columnspan=2, sticky="e", padx=8, pady=6)
        ttk.Button(buttons, text="Save corrections", style="Accent.TButton",
                   command=save).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="left", padx=4)

    def add_identity(self, confirmed: bool):
        cid = self._cid()
        name = self.identity_name.get().strip()
        if cid is None or not name:
            self._status("Enter an identity name first.")
            return
        aliases = _split_names(self.identity_aliases.get())
        members = _split_names(self.identity_members.get())
        kind = self.identity_kind.get()
        role = self.identity_role.get()
        try:
            if confirmed:
                identity = military.add_identity(
                    cid, name, kind=kind, role=role, aliases=aliases, members=members,
                    confirmed=True, source="player", evidence="Entered in Military Intelligence")
            else:
                identity = military.propose_identity(
                    cid, name, kind=kind, role=role, aliases=aliases, members=members,
                    evidence="Proposed in Military Intelligence")
            self.identity_name.set("")
            self.identity_aliases.set("")
            self.identity_members.set("")
            self._selected_identity = identity.get("id")
            if confirmed:
                self._status(f"Added confirmed identity: {identity.get('canonical_name')}.",
                             widgets.GREEN)
            else:
                self._status(f"Proposed {identity.get('canonical_name')}. Confirm it before it "
                             "changes advice.", widgets.ACCENT)
            self.refresh()
        except Exception as exc:              # noqa: BLE001
            self._status(f"Could not add identity: {exc}", widgets.RED)

    def propose_identity(self):
        self.add_identity(False)

    def confirm_selected_identity(self):
        identity_id = self._selected_identity
        if identity_id is None:
            selection = self.identities_tree.selection()
            if selection:
                try:
                    identity_id = int(selection[0])
                except ValueError:
                    identity_id = None
        if identity_id is None:
            self._status("Select a proposed identity first.")
            return
        try:
            identity = military.confirm_identity(identity_id)
            self._status(f"Confirmed identity: {identity.get('canonical_name')} and its listed "
                         "aliases/members.", widgets.GREEN)
            self.refresh()
        except Exception as exc:              # noqa: BLE001
            self._status(f"Could not confirm identity: {exc}", widgets.RED)

    def import_guided_panels(self, paths: list[str] | None = None):
        cid = self._cid()
        if cid is None:
            self._status("No active campaign selected.")
            return []
        if paths is None:
            chosen = filedialog.askopenfilenames(
                title="Select Army Information panel screenshots",
                filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.webp"), ("All files", "*.*")])
            paths = list(chosen or [])
        if not paths:
            return []
        results = []
        summary = []
        for path in paths:
            try:
                result = army_detail.record_panel_image(cid, path)
            except Exception as exc:          # noqa: BLE001
                result = {"ok": False, "info": {"reason": str(exc)}, "record": {}, "result": {}}
            results.append(result)
            name = str(path).replace("\\", "/").rsplit("/", 1)[-1]
            info = result.get("info") or {}
            if result.get("ok"):
                record = result.get("record") or {}
                missing = ", ".join(info.get("missing") or []) or "none"
                summary.append(f"{name}: stored {record.get('display_name')} "
                               f"(missing: {missing}; uncertain: "
                               f"{', '.join(info.get('uncertain_fields') or []) or 'none'})")
            else:
                summary.append(f"{name}: {info.get('reason') or 'not recognised'}")
        try:
            self.guided_result_label.configure(
                text=f"Imported {len(paths)} image(s): " + " | ".join(summary)[:900])
        except tk.TclError:
            pass
        self._status(f"Processed {len(paths)} panel image(s).", widgets.GREEN)
        self.refresh()
        return results

    def _choice_label(self, item: dict) -> str:
        bits = [item.get("display_name") or item.get("name") or "Unknown army"]
        details = [item.get("side") or "unknown"]
        if item.get("owner"):
            details.append(item.get("owner"))
        if item.get("detailed"):
            details.append("detailed")
        elif item.get("missing_composition"):
            details.append("no composition")
        else:
            details.append("partial")
        return f"{bits[0]} [{'; '.join(details)}]"

    def _refresh_combat_choices(self, armies: list[dict]):
        previous_friendly = self._combat_choices.get(self.friendly_combo_var.get())
        previous_opposing = self._combat_choices.get(self.opposing_combo_var.get())
        choices: dict[str, int] = {}
        labels = []
        for item in armies:
            label = self._choice_label(item)
            if label in choices:
                label = f"{label} (rec {item.get('id')})"
            choices[label] = int(item["id"])
            labels.append(label)
        self._combat_choices = choices
        self.friendly_combo.configure(values=labels)
        self.opposing_combo.configure(values=labels)
        by_id = {record_id: label for label, record_id in choices.items()}

        def pick(previous, side):
            if previous in by_id:
                return by_id[previous]
            candidates = [item for item in armies
                          if item.get("side") == side and item.get("detailed")]
            if not candidates:
                candidates = [item for item in armies if item.get("side") == side]
            if not candidates and side == "hostile":
                candidates = [item for item in armies if item.get("side") != "friendly"]
            return self._choice_label(candidates[0]) if candidates else ""
        friendly_label = pick(previous_friendly, "friendly")
        opposing_label = pick(previous_opposing, "hostile")
        if opposing_label and opposing_label == friendly_label and len(labels) > 1:
            opposing_label = next(label for label in labels if label != friendly_label)
        self.friendly_combo_var.set(friendly_label)
        self.opposing_combo_var.set(opposing_label)

    def run_comparison(self) -> dict | None:
        cid = self._cid()
        if cid is None:
            self._status("No active campaign selected.")
            return None
        friendly_id = self._combat_choices.get(self.friendly_combo_var.get())
        opposing_id = self._combat_choices.get(self.opposing_combo_var.get())
        if friendly_id is None or opposing_id is None:
            self._status("Select a friendly and an opposing army first.")
            return None
        if friendly_id == opposing_id:
            self._status("Select two different army records.")
            return None
        try:
            friendly_fort = _number(self.engagement_friendly_fort.get()) or 0.0
            opposing_fort = _number(self.engagement_opposing_fort.get()) or 0.0
            runs = int(_number(self.engagement_runs.get()) or 120)
        except ValueError as exc:
            self._status(f"Fort reduction and runs must be numbers: {exc}", widgets.RED)
            return None
        try:
            report = military.assess_engagement(
                cid, friendly_id, opposing_id,
                friendly_attacks=bool(self.friendly_attacks_var.get()),
                friendly_terrain=self.engagement_friendly_terrain.get() or "plains",
                opposing_terrain=self.engagement_opposing_terrain.get() or "plains",
                friendly_home=bool(self.engagement_friendly_home.get()),
                opposing_home=bool(self.engagement_opposing_home.get()),
                friendly_protection_pct=friendly_fort,
                opposing_protection_pct=opposing_fort,
                runs=runs)
        except Exception as exc:              # noqa: BLE001
            self._status(f"Could not compare armies: {exc}", widgets.RED)
            return None
        self._last_engagement = report
        widgets.set_text(self.combat_assessment_output, military.engagement_text(report))
        self.combat_assessment_output.configure(state="disabled")
        if report.get("ok"):
            self._status(engagement.short_summary(report), widgets.GREEN)
        else:
            self._status(report.get("error") or "Composition incomplete.", widgets.FG_DIM)
        return report

    def send_army_to_combat(self, which: str):
        var = self.friendly_combo_var if which == "friendly" else self.opposing_combo_var
        record_id = self._combat_choices.get(var.get())
        if record_id is None:
            self._status("Select an army first.")
            return
        try:
            self.app.load_army_into_combat(record_id, side="mine" if which == "friendly" else "enemy")
            self._status(f"Loaded army record #{record_id} into the Combat Calculator.", widgets.GREEN)
        except Exception as exc:              # noqa: BLE001
            self._status(f"Could not load army into calculator: {exc}", widgets.RED)

    # --------------------------------------------------------------- refresh

    def refresh(self, force_profile: bool = False):
        cid = self._cid()
        if cid is None:
            self.summary_label.configure(text="No active campaign selected.")
            widgets.set_text(self.briefing_text, "No active campaign selected.")
            return
        try:
            armies = military.armies(cid)
        except Exception:                     # noqa: BLE001
            armies = []
        try:
            threats = military.assess_threats(cid)
        except Exception:                     # noqa: BLE001
            threats = {"threats": [], "counts": {}}
        try:
            requests = military.information_requests(cid)
        except Exception:                     # noqa: BLE001
            requests = []
        try:
            data = military.briefing(cid)
            text = data.get("text") or ""
        except Exception as exc:              # noqa: BLE001
            text = f"Briefing could not be built: {exc}"
        widgets.set_text(self.briefing_text, text)
        self.briefing_text.configure(state="disabled")
        current = sum(1 for a in armies if a.get("freshness") == "current")
        outdated = len(armies) - current
        identities = []
        try:
            identities = military.identities(cid)
        except Exception:                     # noqa: BLE001
            identities = []
        pending = sum(1 for i in identities if not i.get("confirmed"))
        hostile = sum(1 for a in armies if a.get("side") == "hostile")
        detailed = sum(1 for a in armies if a.get("detailed"))
        try:
            progress = army_detail.collection_progress(cid)
            collected = f"{progress['targets_collected']}/{progress['targets_total']}"
        except Exception:                     # noqa: BLE001
            collected = "-"
        uncertain = sum(1 for a in armies if a.get("uncertain_fields"))
        self.summary_label.configure(
            text=f"Armies: {len(armies)} tracked ({current} current, {outdated} outdated, "
                 f"{detailed} detailed, {uncertain} with uncertain OCR fields)  |  "
                 f"Hostile: {hostile}  |  Threats: {len(threats.get('threats') or [])}  |  "
                 f"Missing information: {len(requests)}  |  "
                 f"Identities: {len(identities)} ({pending} awaiting confirmation)  |  "
                 f"Guided targets collected: {collected}")
        self._refresh_armies(armies)
        self._refresh_identities(identities)
        self._refresh_threats(threats, requests)
        self._refresh_guided(cid)
        self._refresh_combat_choices(armies)
        try:
            widgets.set_text(self.geography_text,
                             geography.planning_text(cid, state=getattr(self.app, "state", None)))
            self.geography_text.configure(state="disabled")
        except Exception:                     # noqa: BLE001
            pass
        try:
            widgets.set_text(self.economy_text,
                             economy.planning_text(cid, state=getattr(self.app, "state", None)))
            self.economy_text.configure(state="disabled")
        except Exception:                     # noqa: BLE001
            pass

    def _refresh_guided(self, cid: int):
        try:
            progress = army_detail.collection_progress(cid)
            text = army_detail.guided_collection_text(cid)
        except Exception as exc:              # noqa: BLE001
            text = f"Guided collection could not be built: {exc}"
            progress = {"targets_collected": 0, "targets_total": 4, "sides": []}
        widgets.set_text(self.guided_text, text)
        self.guided_text.configure(state="disabled")
        try:
            self.guided_progress_label.configure(
                text=f"Representative panel targets collected: {progress['targets_collected']}/"
                     f"{progress['targets_total']}  |  detailed army records: "
                     f"{progress.get('detailed_armies', 0)}")
        except tk.TclError:
            pass

    def _clear_army_search(self):
        self.army_search_var.set("")
        self._apply_army_filter()

    def _sort_armies(self, key: str):
        if self._army_sort and self._army_sort[0] == key:
            self._army_sort = (key, not self._army_sort[1])
        else:
            self._army_sort = (key, False)
        self._apply_army_filter()

    def _army_values(self, item: dict) -> dict:
        health = ""
        if item.get("health_current") is not None and item.get("health_max") is not None:
            health = f"{item['health_current']:g}/{item['health_max']:g}"
        if item.get("health_percent") is not None:
            health += f" ({item['health_percent']:.0f}%)"
        if item.get("condition_percent") is not None:
            health += f" cond {item['condition_percent']:g}%"
        units = item.get("unit_fraction_text") or (
            str(item.get("unit_count")) if item.get("unit_count") is not None else "")
        composition = ", ".join(
            f"{u.get('type')} x{u.get('count')}"
            + (f" L{u.get('level')}" if u.get("level") is not None else "")
            for u in (item.get("unit_types") or [])) or "not visible"
        destination = item.get("destination") or ""
        if item.get("arrival_text"):
            destination = (destination + " " if destination else "") + item["arrival_text"]
        terrain = item.get("terrain") or ""
        if terrain and item.get("terrain_modifier") is not None:
            terrain += f" ({item['terrain_modifier']:+g}%)"
        uncertain = list(item.get("uncertain_fields") or [])
        missing = list(item.get("missing_fields") or [])
        issues = []
        if uncertain:
            issues.append("uncertain: " + ",".join(uncertain))
        if missing:
            issues.append("missing: " + ",".join(missing))
        return {
            "record": item["id"], "army_id": item.get("army_id") or "-",
            "name": item.get("name") or "-", "owner": item.get("owner") or "unknown",
            "coalition": item.get("coalition") or "-", "side": item.get("side") or "unknown",
            "location": item.get("location") or "-", "destination": destination or "-",
            "status": item.get("status") or "unknown", "health": health or "not visible",
            "speed": f"{item['speed']:g}" if item.get("speed") is not None else "-",
            "terrain": terrain or "-", "units": units or "-", "composition": composition,
            "confidence": f"{float(item.get('confidence') or 0):.0%}",
            "uncertain": "; ".join(issues) or "-",
            "seen": str(item.get("last_seen_at") or "")[:16],
            "freshness": item.get("freshness") or "-",
            "confirmed": "YES" if item.get("confirmed") else "provisional",
            "source": item.get("source_kind") or "-",
        }

    def _apply_army_filter(self):
        tree = self.armies_tree
        selected = tree.selection()
        tree.delete(*tree.get_children())
        query = (self.army_search_var.get() if hasattr(self, "army_search_var") else "").strip().lower()
        rows = []
        for item in self._armies_cache:
            values = self._army_values(item)
            haystack = " ".join(str(value) for value in values.values()).lower()
            haystack += " " + str(item.get("ocr_notes") or "").lower()
            if query and query not in haystack:
                continue
            rows.append((item, values))
        if self._army_sort:
            key, reverse = self._army_sort
            rows.sort(key=lambda pair: pair[1].get(key, ""), reverse=reverse)
        for item, values in rows:
            tree.insert("", "end", iid=str(item["id"]),
                        values=tuple(values.get(key, "") for key, _l, _w in ARMY_COLUMNS))
        for key, label, _width in ARMY_COLUMNS:
            if self._army_sort and self._army_sort[0] == key:
                tree.heading(key, text=label + (" v" if self._army_sort[1] else " ^"))
            else:
                tree.heading(key, text=label,
                             command=lambda k=key: self._sort_armies(k))
        keep = [iid for iid in selected if tree.exists(iid)]
        if keep:
            tree.selection_set(keep)

    def _refresh_armies(self, armies: list[dict]):
        self._armies_cache = list(armies or [])
        self._apply_army_filter()

    def _refresh_identities(self, identities: list[dict]):
        tree = self.identities_tree
        selected = tree.selection()
        tree.delete(*tree.get_children())

        def listed(identity: dict, name_key: str, confirmed_key: str, flag: bool) -> str:
            parts = []
            for entry in identity.get(name_key, []):
                if bool(entry.get(confirmed_key)) == flag:
                    parts.append(str(entry.get("alias") if name_key == "aliases"
                                     else entry.get("nation_name") or "?"))
            return ", ".join(parts)

        for identity in identities:
            tree.insert("", "end", iid=str(identity["id"]), values=(
                identity["id"], identity.get("canonical_name") or "-",
                identity.get("kind") or "-", identity.get("role") or "-",
                "confirmed" if identity.get("confirmed") else "needs confirmation",
                f"CONFIRMED: {listed(identity, 'aliases', 'confirmed', True) or '-'}  |  "
                f"PROPOSED: {listed(identity, 'aliases', 'confirmed', False) or '-'}",
                f"CONFIRMED: {listed(identity, 'members', 'confirmed', True) or '-'}  |  "
                f"PROPOSED: {listed(identity, 'members', 'confirmed', False) or '-'}"))
        keep = [iid for iid in selected if tree.exists(iid)]
        if keep:
            tree.selection_set(keep)

    def _refresh_threats(self, threat_data: dict, requests: list[dict]):
        tree = self.threats_tree
        tree.delete(*tree.get_children())
        for row in threat_data.get("threats") or []:
            intent = row.get("intent") or "Unknown"
            if row.get("verified_violation"):
                intent += " [VERIFIED]"
            elif row.get("protected"):
                intent += " [PROTECTED]"
            tree.insert("", "end", values=(
                row.get("threat_level") or "-", row.get("display_name") or "-",
                row.get("owner") or "unknown", row.get("coalition") or "-",
                row.get("side") or "unknown",
                row.get("capability") or "-", intent,
                row.get("location") or "-", row.get("terrain") or "-",
                row.get("freshness") or "-", row.get("intent_basis") or "-"))
        req_tree = self.requests_tree
        req_tree.delete(*req_tree.get_children())
        for item in requests:
            req_tree.insert("", "end", values=(
                item.get("priority") or "-", item.get("panel_to_open") or "-",
                item.get("label") or item.get("target") or "-",
                item.get("reason") or "-"))

    def open_tab(self, index: int):
        try:
            self.tabs.select(index)
        except (tk.TclError, IndexError):
            pass
