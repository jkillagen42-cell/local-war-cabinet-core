"""Economic Intelligence interface: persistent economy memory and planning.

Shows observed resources, trends, projections, shortage warnings, economic
recommendations, guided collection, and a production planner. Everything is
advisory: the app never starts production, construction, research or market
transactions. Uncertain values are rejected; manual corrections are protected.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import db, economy
from . import widgets

PLAN_TYPES = ("unit", "building", "research")
CORRECTION_KINDS = (
    "resource_stockpile", "resource_production", "resource_consumption",
    "province_production", "industrial_building", "infrastructure",
    "construction_queue", "unit_production_queue", "research", "market_price",
    "market_transaction", "capacity", "spending",
)
TREND_KINDS = ("resource_stockpile", "resource_production", "resource_consumption")


class EconomicIntelligence(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._data: dict | None = None
        self._saved_plans: list[dict] = []
        self._plan_items: list[dict] = []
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
        tk.Label(top, text="ECONOMIC INTELLIGENCE", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(top, text="  Persistent economic memory and advisory planning. "
                           "Nothing is started in the game.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=4)
        ttk.Button(top, text="Open Strategic Map",
                   command=lambda: self.app.open_strategic_map(0)).pack(side="right", padx=4)
        self.summary_label = tk.Label(self, text="", bg=widgets.BG, fg=widgets.FG,
                                      anchor="w", justify="left", wraplength=1250,
                                      font=("Segoe UI Semibold", 10))
        self.summary_label.pack(fill="x", pady=(0, 4))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_overview(self._new_tab("Resources & Warnings"))
        self._build_trends(self._new_tab("Trends & Forecasts"))
        self._build_planner(self._new_tab("Production Planner"))
        self._build_coverage(self._new_tab("Coverage & Guided Collection"))
        self._build_corrections(self._new_tab("Missing Info & Corrections"))

    def _new_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _tree(self, parent, columns: list[tuple[str, str, int]], height: int = 8) -> ttk.Treeview:
        frame = tk.Frame(parent, bg=widgets.BG)
        frame.pack(fill="both", expand=True, padx=4, pady=(2, 2))
        tree = ttk.Treeview(frame, columns=[key for key, _label, _width in columns],
                            show="headings", height=height)
        for key, label, width in columns:
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=40, anchor="w", stretch=True)
        scroll_y = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scroll_x = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        tree.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree

    def _build_overview(self, parent):
        paned = tk.PanedWindow(parent, orient="vertical", bg=widgets.BG, sashrelief="flat",
                               sashwidth=4)
        paned.pack(fill="both", expand=True)
        upper = tk.Frame(paned, bg=widgets.BG)
        lower = tk.Frame(paned, bg=widgets.BG)
        paned.add(upper, minsize=180)
        paned.add(lower, minsize=150)
        tk.Label(upper, text="CURRENT RESOURCE OVERVIEW (observed values; blanks mean not "
                             "observed)", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=4)
        columns = [("resource", "Resource", 130), ("stock", "Stockpile", 95),
                   ("capacity", "Capacity", 85), ("production", "Production /h", 100),
                   ("consumption", "Consumption /h", 105), ("net", "Net /h", 85),
                   ("status", "Status", 85), ("freshness", "Freshness", 80),
                   ("confidence", "Confidence", 80), ("seen", "Last seen", 130),
                   ("missing", "Missing", 170)]
        self.resource_tree = self._tree(upper, columns, height=8)
        tk.Label(lower, text="SHORTAGE WARNINGS AND PROJECTIONS", bg=widgets.BG,
                 fg=widgets.ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=4)
        self.warning_text = widgets.text_block(lower, height=8, bg=widgets.BG_CARD)
        self.warning_text.configure(state="disabled")

    def _build_trends(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=4, pady=(4, 2))
        tk.Label(bar, text="Resource:", bg=widgets.BG, fg=widgets.FG).pack(side="left")
        self.trend_identity_var = tk.StringVar(value="food")
        self.trend_identity_box = ttk.Combobox(
            bar, textvariable=self.trend_identity_var, state="readonly", width=14,
            values=[economy.IDENTITY_LABELS[i] for i in economy.TRACKED])
        self.trend_identity_box.pack(side="left", padx=4)
        self.trend_identity_box.bind("<<ComboboxSelected>>", lambda _e: self._draw_trend())
        tk.Label(bar, text="  Trend lines use stored historical observations. Projections are "
                           "labelled separately in the forecast text.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        self.trend_canvas = tk.Canvas(parent, bg="#101820", highlightthickness=1,
                                      highlightbackground="#2a3a4a", height=170)
        self.trend_canvas.pack(fill="x", padx=4, pady=2)
        self.trend_canvas.bind("<Configure>", lambda _e: self._draw_trend())
        self.forecast_text = widgets.text_block(parent, height=18, bg=widgets.BG_CARD)
        self.forecast_text.configure(state="disabled")

    def _build_planner(self, parent):
        form = tk.Frame(parent, bg=widgets.BG)
        form.pack(fill="x", padx=4, pady=(4, 2))
        self.plan_type_var = tk.StringVar(value="unit")
        self.plan_name_var = tk.StringVar()
        self.plan_level_var = tk.StringVar()
        self.plan_qty_var = tk.StringVar(value="1")
        self.plan_costs_var = tk.StringVar()
        self.plan_time_var = tk.StringVar()
        self.plan_province_var = tk.StringVar()
        fields = [("Type:", "type"), ("Name:", "name"), ("Level:", "level"),
                  ("Quantity:", "qty"), ("Costs (food=100,metal=50):", "costs"),
                  ("Time (hours):", "time"), ("Province (optional):", "province")]
        for index, (label, key) in enumerate(fields):
            tk.Label(form, text=label, bg=widgets.BG, fg=widgets.FG).grid(
                row=index // 4, column=(index % 4) * 2, sticky="e", padx=(6, 2), pady=2)
            if key == "type":
                widget = ttk.Combobox(form, textvariable=self.plan_type_var, state="readonly",
                                      width=11, values=PLAN_TYPES)
                widget.bind("<<ComboboxSelected>>", lambda _e: self._fill_plan_names())
            elif key == "name":
                self.plan_name_box = ttk.Combobox(form, textvariable=self.plan_name_var, width=24)
                widget = self.plan_name_box
            else:
                var = {"level": self.plan_level_var, "qty": self.plan_qty_var,
                       "costs": self.plan_costs_var, "time": self.plan_time_var,
                       "province": self.plan_province_var}[key]
                widget = ttk.Entry(form, textvariable=var, width=20 if key == "costs" else 9)
            widget.grid(row=index // 4, column=(index % 4) * 2 + 1, sticky="w", padx=(0, 6), pady=2)
        buttons = tk.Frame(parent, bg=widgets.BG)
        buttons.pack(fill="x", padx=4, pady=2)
        ttk.Button(buttons, text="Add item", command=self.add_plan_item).pack(side="left", padx=(0, 4))
        ttk.Button(buttons, text="Remove selected", command=self.remove_plan_item).pack(
            side="left", padx=4)
        ttk.Button(buttons, text="Evaluate plan", style="Accent.TButton",
                   command=self.evaluate_plan).pack(side="left", padx=4)
        ttk.Button(buttons, text="Save plan for comparison",
                   command=self.save_plan).pack(side="left", padx=4)
        ttk.Button(buttons, text="Compare saved plans",
                   command=self.compare_plans).pack(side="left", padx=4)
        ttk.Button(buttons, text="Clear saved", command=self.clear_saved_plans).pack(
            side="left", padx=4)
        tk.Label(buttons, text="  Advisory only: the app never starts production, construction, "
                               "research or trades.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left", padx=4)
        columns = [("type", "Type", 80), ("name", "Name", 180), ("level", "Level", 50),
                   ("qty", "Qty", 50), ("costs", "Costs", 220), ("time", "Time", 100),
                   ("province", "Province", 110)]
        self.plan_tree = self._tree(parent, columns, height=5)
        self.planner_text = widgets.text_block(parent, height=15, bg=widgets.BG_CARD)
        self.planner_text.configure(state="disabled")
        self._fill_plan_names()

    def _build_coverage(self, parent):
        paned = tk.PanedWindow(parent, orient="horizontal", bg=widgets.BG, sashrelief="flat",
                               sashwidth=4)
        paned.pack(fill="both", expand=True)
        left = tk.Frame(paned, bg=widgets.BG)
        right = tk.Frame(paned, bg=widgets.BG)
        paned.add(left, minsize=400)
        paned.add(right, minsize=400)
        tk.Label(left, text="ECONOMIC COVERAGE", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=4, pady=(4, 0))
        self.coverage_text = widgets.text_block(left, height=22, bg=widgets.BG_CARD)
        self.coverage_text.configure(state="disabled")
        tk.Label(right, text="GUIDED ECONOMIC PANEL COLLECTION", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=4, pady=(4, 0))
        self.guided_text = widgets.text_block(right, height=22, bg=widgets.BG_CARD)
        self.guided_text.configure(state="disabled")

    def _build_corrections(self, parent):
        top = tk.Frame(parent, bg=widgets.BG)
        top.pack(fill="x", padx=4, pady=(4, 2))
        tk.Label(top, text="ECONOMIC RECORDS (confidence, freshness and status)",
                 bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 9)).pack(side="left")
        tk.Label(top, text="  Manual corrections are player-confirmed and protected from wrong OCR.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        columns = [("kind", "Kind", 120), ("subject", "Subject", 140),
                   ("attribute", "Attribute", 110), ("value", "Value", 100),
                   ("status", "Status", 80), ("freshness", "Freshness", 75),
                   ("confidence", "Conf.", 55), ("seen", "Last seen", 130),
                   ("source", "Source", 160), ("notes", "Notes", 220)]
        self.metrics_tree = self._tree(parent, columns, height=10)
        form = tk.Frame(parent, bg=widgets.BG)
        form.pack(fill="x", padx=4, pady=(4, 2))
        self.corr_kind_var = tk.StringVar(value="resource_stockpile")
        self.corr_subject_var = tk.StringVar(value="food")
        self.corr_attribute_var = tk.StringVar(value="stockpile")
        self.corr_value_var = tk.StringVar()
        self.corr_unit_var = tk.StringVar()
        self.corr_note_var = tk.StringVar()
        entries = [("Kind:", "kind"), ("Subject:", "subject"), ("Attribute:", "attribute"),
                   ("Value:", "value"), ("Unit:", "unit"), ("Note:", "note")]
        for index, (label, key) in enumerate(entries):
            row = index // 3
            col = (index % 3) * 2
            tk.Label(form, text=label, bg=widgets.BG, fg=widgets.FG).grid(
                row=row, column=col, sticky="e", padx=(4, 2), pady=2)
            if key == "kind":
                widget = ttk.Combobox(form, textvariable=self.corr_kind_var, width=22,
                                      values=CORRECTION_KINDS)
            elif key == "subject":
                widget = ttk.Combobox(form, textvariable=self.corr_subject_var, width=22,
                                      values=list(economy.IDENTITIES) + [
                                          economy.IDENTITY_LABELS[i] for i in economy.IDENTITIES])
            elif key == "attribute":
                widget = ttk.Combobox(form, textvariable=self.corr_attribute_var, width=18,
                                      values=["stockpile", "capacity", "per_hour", "production",
                                              "progress", "remaining", "buy_offer", "sell_offer"])
            else:
                var = {"value": self.corr_value_var, "unit": self.corr_unit_var,
                       "note": self.corr_note_var}[key]
                widget = ttk.Entry(form, textvariable=var, width=24 if key != "unit" else 10)
            widget.grid(row=row, column=col + 1, sticky="w", padx=(0, 6), pady=2)
        save_row = tk.Frame(parent, bg=widgets.BG)
        save_row.pack(fill="x", padx=4, pady=(0, 2))
        ttk.Button(save_row, text="Save confirmed correction", style="Accent.TButton",
                   command=self.save_correction).pack(side="left", padx=(0, 6))
        self.correction_status = tk.Label(save_row, text="", bg=widgets.BG, fg=widgets.BLUE,
                                          anchor="w", justify="left", wraplength=1000,
                                          font=("Segoe UI", 9))
        self.correction_status.pack(side="left", padx=4)
        tk.Label(parent, text="OPEN CONFLICTS (confirmed value protected; OCR reading rejected)",
                 bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=4, pady=(4, 0))
        self.conflict_text = widgets.text_block(parent, height=5, bg=widgets.BG_CARD)
        self.conflict_text.configure(state="disabled")

    # ---------------------------------------------------------------- refresh

    def refresh(self, force_profile: bool = False):
        cid = self._cid()
        if cid is None:
            return
        try:
            data = economy.dashboard_state(cid, state=getattr(self.app, "state", None))
        except Exception as exc:              # noqa: BLE001 - UI must stay usable
            try:
                self.summary_label.configure(text=f"Economy view could not be built: {exc}")
            except tk.TclError:
                pass
            return
        self._data = data
        self._render_overview(data)
        self._render_forecast(data)
        self._render_coverage(data)
        self._render_metrics(data)
        self._draw_trend()

    def _render_overview(self, data: dict):
        self.summary_label.configure(text=data["summary"]["text"])
        tree = self.resource_tree
        for item in tree.get_children():
            tree.delete(item)
        for identity in economy.TRACKED:
            row = data["resource_state"]["identities"][identity]
            freshness = row.get("freshness") or "missing"
            status = ("confirmed" if row.get("confirmed") else
                      "outdated" if freshness == "outdated" else
                      "provisional" if freshness == "current" else "missing")
            tree.insert("", "end", values=(
                row["label"],
                economy._fmt_number(row.get("stockpile")) or "-",
                economy._fmt_number(row.get("capacity")) or "-",
                economy._fmt_number(row.get("production")) or "-",
                economy._fmt_number(row.get("consumption")) or "-",
                economy._fmt_number(row.get("net")) or "-",
                status, freshness,
                f"{row.get('confidence', 0):.0%}" if row.get("freshness") != "missing" else "-",
                str(row.get("last_observed_at") or "-")[:16].replace("T", " "),
                ", ".join(row.get("missing") or []) or "none",
            ))
        lines = ["SHORTAGE WARNINGS (observed and projected are labelled separately)"]
        if data["forecast"]["bottlenecks"]:
            for item in data["forecast"]["bottlenecks"]:
                lines.append(f"  [{item['severity']}] {item['title']} ({item['basis']}) - "
                             f"{item['detail']}")
        else:
            lines.append("  No observed or projected shortage from current data.")
        lines.append("")
        lines.append("ECONOMIC DISRUPTIONS (observed changes; causes are not assumed)")
        if data["disruptions"]:
            for item in data["disruptions"][:12]:
                lines.append(f"  [{item['severity']}] {item['kind'].replace('_', ' ')}: "
                             f"{item['detail']} ({str(item.get('detected_at') or '')[:16].replace('T', ' ')})")
        else:
            lines.append("  No economic disruptions recorded yet.")
        widgets.set_text(self.warning_text, "\n".join(lines))
        self.warning_text.configure(state="disabled")

    def _selected_identity(self) -> str:
        label = self.trend_identity_var.get()
        for identity, text in economy.IDENTITY_LABELS.items():
            if text == label:
                return identity
        return "food"

    def _render_forecast(self, data: dict):
        widgets.set_text(self.forecast_text,
                         data["forced_text"] if "forced_text" in data else data["planning_text"])
        self.forecast_text.configure(state="disabled")

    def _draw_trend(self):
        canvas = self.trend_canvas
        canvas.delete("all")
        cid = self._cid()
        if cid is None or not self._data:
            return
        identity = self._selected_identity()
        rows = [row for row in self._data.get("history", [])
                if row.get("subject") == identity and row.get("kind") in TREND_KINDS
                and row.get("numeric") is not None]
        width = max(200, canvas.winfo_width() or 700)
        height = max(120, canvas.winfo_height() or 170)
        canvas.create_text(10, 6, anchor="nw", fill=widgets.FG_DIM,
                           font=("Segoe UI", 9),
                           text=f"{economy.IDENTITY_LABELS.get(identity, identity)} trend "
                                "(stored observations)")
        series = []
        for kind, colour in (("resource_stockpile", widgets.ACCENT),
                             ("resource_production", widgets.GREEN),
                             ("resource_consumption", widgets.RED)):
            points = [(index, float(row["numeric"]), row)
                      for index, row in enumerate(rows) if row.get("kind") == kind]
            if len(points) >= 2:
                series.append((kind, colour, points))
        if not series:
            canvas.create_text(width / 2, height / 2, fill=widgets.FG_DIM,
                               font=("Segoe UI", 10),
                               text="Not enough observations yet for a trend line. "
                                    "Observe the panel again to build history.")
            return
        values = [value for _kind, _colour, points in series for _i, value, _r in points]
        low, high = min(values), max(values)
        if abs(high - low) < 1e-9:
            high = low + 1.0
        left, right, top, bottom = 50, width - 20, 44, height - 28
        count = max(len(rows), 2)
        legend_x = left
        for kind, colour, points in series:
            coords = []
            for index, value, _row in points:
                x = left + (right - left) * (index / max(1, count - 1))
                y = bottom - (bottom - top) * ((value - low) / (high - low))
                coords.extend([x, y])
                canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=colour, outline=colour)
            if len(coords) >= 4:
                canvas.create_line(*coords, fill=colour, width=2)
            label = kind.replace("resource_", "").replace("_", " ")
            canvas.create_rectangle(legend_x, 24, legend_x + 10, 31, fill=colour, outline=colour)
            canvas.create_text(legend_x + 14, 20, anchor="nw", fill=colour,
                               font=("Segoe UI", 8), text=label)
            legend_x += 130
        canvas.create_text(left, bottom + 6, anchor="nw", fill=widgets.FG_DIM,
                           font=("Segoe UI", 8), text=f"min {low:,.0f}")
        canvas.create_text(right, bottom + 6, anchor="ne", fill=widgets.FG_DIM,
                           font=("Segoe UI", 8), text=f"max {high:,.0f}")

    def _render_coverage(self, data: dict):
        widgets.set_text(self.coverage_text, data["coverage_text"])
        self.coverage_text.configure(state="disabled")
        widgets.set_text(self.guided_text, data["guided_text"])
        self.guided_text.configure(state="disabled")

    def _render_metrics(self, data: dict):
        tree = self.metrics_tree
        for item in tree.get_children():
            tree.delete(item)
        for row in data["metrics"]:
            tree.insert("", "end", values=(
                row.get("kind"), row.get("subject_label") or row.get("subject"),
                row.get("attribute"), row.get("value"), row.get("display_status"),
                row.get("freshness"), f"{row.get('confidence', 0):.0%}",
                str(row.get("last_observed_at") or "")[:16].replace("T", " "),
                str(row.get("source") or "")[:80], str(row.get("notes") or "")[:180],
            ))
        conflicts = data.get("conflicts") or []
        if conflicts:
            lines = []
            for row in conflicts[:20]:
                lines.append(f"  {row.get('kind')} {row.get('subject')} [{row.get('attribute')}]: "
                             f"confirmed '{row.get('confirmed_value')}' vs OCR "
                             f"'{row.get('new_value')}' (confidence {row.get('confidence', 0):.2f}, "
                             f"source {row.get('source') or '-'}) - confirmed value kept.")
            text = "\n".join(lines)
        else:
            text = "  No open economic conflicts. Confirmed values are protected from wrong OCR."
        widgets.set_text(self.conflict_text, text)
        self.conflict_text.configure(state="disabled")

    # ------------------------------------------------------------- plan actions

    def _fill_plan_names(self):
        cid = self._cid()
        names: list[str] = []
        if cid is not None:
            try:
                units, buildings, _doctrine, _game = economy._load_rules(cid)
                kind = self.plan_type_var.get()
                if kind == "unit":
                    names = sorted({u.get("generic_name") for u in units if u.get("generic_name")})
                elif kind == "building":
                    names = [b.get("name") for b in buildings if b.get("name")]
                else:
                    names = ["Infantry upgrade", "Industry research", "Defense doctrine"]
            except Exception:                 # noqa: BLE001
                names = []
        try:
            self.plan_name_box.configure(values=names)
        except tk.TclError:
            pass

    @staticmethod
    def _parse_costs(text: str) -> dict:
        costs: dict[str, float] = {}
        for part in (text or "").replace(";", ",").split(","):
            if "=" not in part and ":" not in part:
                continue
            key, raw = part.replace(":", "=").split("=", 1)
            key = key.strip().lower().replace(" ", "_")
            key = {"cash": "money", "warbonds": "war_bonds"}.get(key, key)
            try:
                value = float(raw.strip().replace(",", ""))
            except ValueError:
                continue
            if value > 0:
                costs[key] = value
        return costs

    def add_plan_item(self):
        name = self.plan_name_var.get().strip()
        if not name:
            self._write_planner("Enter a unit, building or research name first.")
            return
        item: dict = {"type": self.plan_type_var.get(), "name": name,
                      "quantity": self.plan_qty_var.get().strip() or "1"}
        level = self.plan_level_var.get().strip()
        if level:
            item["level"] = level
        costs = self._parse_costs(self.plan_costs_var.get())
        if costs:
            item["costs"] = costs
        time_text = self.plan_time_var.get().strip()
        if time_text:
            try:
                item["time_seconds"] = float(time_text.replace(",", "")) * 3600.0
            except ValueError:
                pass
        if self.plan_province_var.get().strip():
            item["province"] = self.plan_province_var.get().strip()
        self._plan_items.append(item)
        self._render_plan_items()
        self._write_planner("Plan item added. Press 'Evaluate plan' to test it. "
                            "Nothing is started in the game.")

    def _render_plan_items(self):
        for row in self.plan_tree.get_children():
            self.plan_tree.delete(row)
        for index, item in enumerate(self._plan_items, start=1):
            costs = ", ".join(f"{key}={value:g}" for key, value in (item.get("costs") or {}).items())
            time_value = item.get("time_seconds")
            self.plan_tree.insert("", "end", iid=str(index), values=(
                item.get("type"), item.get("name"), item.get("level", ""),
                item.get("quantity", "1"), costs or "from ruleset",
                f"{float(time_value) / 3600.0:.2f} h" if time_value is not None else "from ruleset",
                item.get("province", ""),
            ))

    def remove_plan_item(self):
        selection = self.plan_tree.selection()
        if selection:
            index = int(selection[0]) - 1
            if 0 <= index < len(self._plan_items):
                self._plan_items.pop(index)
        elif self._plan_items:
            self._plan_items.pop()
        self._render_plan_items()
        self._write_planner("Plan item removed.")

    def _write_planner(self, text: str):
        widgets.set_text(self.planner_text, text)
        self.planner_text.configure(state="disabled")

    def evaluate_plan(self):
        cid = self._cid()
        if cid is None:
            return
        if not self._plan_items:
            self._write_planner("Add at least one plan item (unit, building or research) first.")
            return
        try:
            result = economy.evaluate_plan(cid, self._plan_items,
                                           state=getattr(self.app, "state", None))
            self._last_evaluation = result
            self._write_planner(economy.plan_text(result))
        except Exception as exc:              # noqa: BLE001
            self._write_planner(f"Plan could not be evaluated: {exc}")

    def save_plan(self):
        if not self._plan_items:
            self._write_planner("Add plan items before saving a plan for comparison.")
            return
        name = f"Plan {len(self._saved_plans) + 1}"
        self._saved_plans.append({"name": name, "items": [dict(item) for item in self._plan_items]})
        self._write_planner(f"Saved {name} for comparison. Use 'Compare saved plans' to compare "
                            "all saved plans.")

    def clear_saved_plans(self):
        self._saved_plans.clear()
        self._write_planner("Saved plans cleared.")

    def compare_plans(self):
        cid = self._cid()
        if cid is None:
            return
        if len(self._saved_plans) < 2:
            if self._plan_items:
                name = f"Plan {len(self._saved_plans) + 1}"
                self._saved_plans.append({"name": name,
                                          "items": [dict(item) for item in self._plan_items]})
        if len(self._saved_plans) < 2:
            self._write_planner("Save at least two plans to compare them.")
            return
        try:
            result = economy.compare_plans(cid, self._saved_plans,
                                           state=getattr(self.app, "state", None))
            self._last_comparison = result
            self._write_planner(economy.compare_plans_text(result))
        except Exception as exc:              # noqa: BLE001
            self._write_planner(f"Plans could not be compared: {exc}")

    # -------------------------------------------------------- correction action

    def save_correction(self):
        cid = self._cid()
        if cid is None:
            return
        kind = self.corr_kind_var.get().strip()
        subject = self.corr_subject_var.get().strip()
        attribute = self.corr_attribute_var.get().strip()
        value = self.corr_value_var.get().strip()
        for identity, label in economy.IDENTITY_LABELS.items():
            if subject == label:
                subject = identity
                break
        if not subject or not value:
            self.correction_status.configure(
                text="Subject and value are required.", fg=widgets.RED)
            return
        try:
            economy.confirm_metric(cid, kind, subject, attribute, value,
                                   unit=self.corr_unit_var.get().strip(),
                                   note=self.corr_note_var.get().strip())
        except Exception as exc:              # noqa: BLE001
            self.correction_status.configure(text=f"Correction not saved: {exc}", fg=widgets.RED)
            return
        self.correction_status.configure(
            text=f"Saved player-confirmed correction: {kind} {subject} {attribute} = {value}. "
                 "Wrong OCR readings will open a conflict and cannot overwrite it.",
            fg=widgets.GREEN)
        self.refresh()
