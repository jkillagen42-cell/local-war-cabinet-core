"""Strategic Map UI: accumulated campaign geography, coverage and planning.

The map shows only recorded knowledge. Relative positions come from province
labels seen together in map views; raw screenshot coordinates are never used as
world coordinates. Advisory only: nothing is sent to the game.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import geography
from . import widgets

TERRITORY_COLOURS = {
    "friendly": "#2e7d32",
    "protected": "#1565c0",
    "neutral": "#6b7280",
    "hostile": "#b71c1c",
    "unknown": "#8a6d1f",
}
STATUS_OUTLINE = {
    "confirmed": ("#ffffff", 3, ()),
    "provisional": ("#ffd54f", 2, (4, 2)),
    "outdated": ("#9e9e9e", 2, (2, 2)),
}
SIDE_CHOICES = ["unknown", "friendly", "allied", "protected", "neutral", "hostile"]


class StrategicMap(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._state: dict | None = None
        self._selected_key: str | None = None
        self._form_key: str | None = None
        self._node_tags: dict[str, str] = {}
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
        tk.Label(top, text="STRATEGIC MAP", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(top, text="  Accumulated campaign knowledge. Relative positions only; "
                           "advisory and never sent to the game.",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=4)
        self.summary_label = tk.Label(self, text="", bg=widgets.BG, fg=widgets.FG,
                                      anchor="w", justify="left", wraplength=1250,
                                      font=("Segoe UI Semibold", 10))
        self.summary_label.pack(fill="x", pady=(0, 4))

        main = tk.PanedWindow(self, orient="horizontal", bg=widgets.BG, sashrelief="flat",
                              sashwidth=4)
        main.pack(fill="both", expand=True)
        left = tk.Frame(main, bg=widgets.BG)
        right = tk.Frame(main, bg=widgets.BG)
        main.add(left, minsize=520)
        main.add(right, minsize=300)

        self.canvas = tk.Canvas(left, bg="#101820", highlightthickness=1,
                                highlightbackground="#2a3a4a", height=430)
        self.canvas.pack(fill="both", expand=True, padx=(0, 4), pady=(0, 2))
        self.canvas.bind("<Configure>", lambda _event: self._draw_map())
        legend = tk.Frame(left, bg=widgets.BG)
        legend.pack(fill="x", padx=2, pady=(0, 2))
        for label, colour in (("Friendly", TERRITORY_COLOURS["friendly"]),
                              ("Protected", TERRITORY_COLOURS["protected"]),
                              ("Neutral", TERRITORY_COLOURS["neutral"]),
                              ("Hostile", TERRITORY_COLOURS["hostile"]),
                              ("Unknown", TERRITORY_COLOURS["unknown"])):
            tk.Label(legend, text="  ", bg=colour, fg=colour).pack(side="left", padx=(0, 2))
            tk.Label(legend, text=label, bg=widgets.BG, fg=widgets.FG_DIM,
                     font=("Segoe UI", 8)).pack(side="left", padx=(0, 8))
        tk.Label(legend, text="Outline: solid=confirmed  dashed=provisional  dotted=outdated",
                 bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 8)).pack(side="right")

        tk.Label(right, text="SELECTED PROVINCE", bg=widgets.BG, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 10)).pack(anchor="w", padx=4, pady=(0, 2))
        self.detail_text = widgets.text_block(right, height=15, bg=widgets.BG_CARD)
        self.detail_text.pack(fill="both", expand=True, padx=4, pady=(0, 4))
        widgets.set_text(self.detail_text,
                         "Select a province on the map or in the lists below. "
                         "Blank fields mean the information was not observed.")
        self.detail_text.configure(state="disabled")
        self.confirm_button = ttk.Button(right, text="Confirm selected province",
                                         command=self.confirm_selected)
        self.confirm_button.pack(anchor="w", padx=4, pady=(0, 4))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=False, pady=(4, 0))
        self._build_coverage(self._new_tab("Coverage & Guidance"))
        self._build_planning(self._new_tab("Strategic Planning"))
        self._build_sightings(self._new_tab("Sightings & Ownership Changes"))
        self._build_edit(self._new_tab("Confirm / Edit Province"))

    def _new_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f"  {title}  ")
        return frame

    def _build_coverage(self, parent):
        self.coverage_text = widgets.text_block(parent, height=12, bg=widgets.BG_CARD)
        self.coverage_text.pack(fill="both", expand=True, padx=4, pady=4)
        self.coverage_text.configure(state="disabled")

    def _build_planning(self, parent):
        self.planning_text = widgets.text_block(parent, height=12, bg=widgets.BG_CARD)
        self.planning_text.pack(fill="both", expand=True, padx=4, pady=4)
        self.planning_text.configure(state="disabled")

    def _build_sightings(self, parent):
        holder = tk.Frame(parent, bg=widgets.BG)
        holder.pack(fill="both", expand=True, padx=4, pady=4)
        tk.Label(holder, text="MILITARY SIGHTINGS (map counters and remembered armies)",
                 bg=widgets.BG, fg=widgets.ACCENT, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        columns = [("kind", "Kind", 85), ("name", "Name", 170), ("side", "Side", 70),
                   ("location", "Location", 110), ("count", "Count", 55),
                   ("freshness", "Freshness", 70), ("status", "Status", 75),
                   ("seen", "Last seen", 120), ("uncertainty", "Uncertainty", 230)]
        self.sightings_tree = self._tree(holder, columns, height=7)
        tk.Label(holder, text="OWNERSHIP / AFFILIATION CHANGES",
                 bg=widgets.BG, fg=widgets.ACCENT, font=("Segoe UI Semibold", 9)).pack(
            anchor="w", pady=(6, 0))
        history_columns = [("when", "Observed", 120), ("province", "Province", 120),
                           ("previous", "Previous owner / side", 170),
                           ("new", "New owner / side", 170), ("source", "Source", 140),
                           ("note", "Note", 180)]
        self.history_tree = self._tree(holder, history_columns, height=5)

    def _tree(self, parent, columns: list[tuple[str, str, int]], height: int = 6) -> ttk.Treeview:
        frame = tk.Frame(parent, bg=widgets.BG)
        frame.pack(fill="both", expand=True, pady=(2, 0))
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

    def _build_edit(self, parent):
        form = tk.Frame(parent, bg=widgets.BG)
        form.pack(fill="x", padx=6, pady=4)
        tk.Label(form, text="Only enter values you have seen in the game. Saved values are "
                            "player-confirmed and automatic reads cannot overwrite them.",
                 bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", justify="left",
                 wraplength=1100, font=("Segoe UI", 9)).grid(row=0, column=0, columnspan=4,
                                                             sticky="w", pady=(0, 4))
        self.edit_name_var = tk.StringVar()
        self.edit_owner_var = tk.StringVar()
        self.edit_coalition_var = tk.StringVar()
        self.edit_side_var = tk.StringVar(value="unknown")
        self.edit_vp_var = tk.StringVar()
        self.edit_resource_var = tk.StringVar()
        self.edit_production_var = tk.StringVar()
        self.edit_infrastructure_var = tk.StringVar()
        self.edit_fortifications_var = tk.StringVar()
        self.edit_city_var = tk.BooleanVar(value=False)
        self.edit_importance_var = tk.StringVar()
        self.edit_notes_var = tk.StringVar()
        fields = [
            ("Province:", self.edit_name_var, "combo"),
            ("Owner:", self.edit_owner_var, "entry"),
            ("Coalition:", self.edit_coalition_var, "entry"),
            ("Side:", self.edit_side_var, "side"),
            ("Victory points:", self.edit_vp_var, "entry"),
            ("Resource:", self.edit_resource_var, "entry"),
            ("Production (comma separated):", self.edit_production_var, "entry"),
            ("Infrastructure (comma separated):", self.edit_infrastructure_var, "entry"),
            ("Fortifications (level):", self.edit_fortifications_var, "entry"),
            ("Important city:", self.edit_city_var, "check"),
            ("Importance / objective note:", self.edit_importance_var, "entry"),
            ("Notes:", self.edit_notes_var, "entry"),
        ]
        for index, (label, var, kind) in enumerate(fields, start=1):
            row = (index - 1) // 2 + 1
            col = ((index - 1) % 2) * 2
            tk.Label(form, text=label, bg=widgets.BG, fg=widgets.FG, anchor="w").grid(
                row=row, column=col, sticky="w", padx=(0, 4), pady=2)
            if kind == "combo":
                self.edit_name_combo = ttk.Combobox(form, textvariable=var, width=28)
                self.edit_name_combo.grid(row=row, column=col + 1, sticky="w", pady=2)
                self.edit_name_combo.bind("<<ComboboxSelected>>", self._on_edit_name_selected)
            elif kind == "side":
                ttk.Combobox(form, textvariable=var, values=SIDE_CHOICES, state="readonly",
                             width=18).grid(row=row, column=col + 1, sticky="w", pady=2)
            elif kind == "check":
                tk.Checkbutton(form, variable=var, bg=widgets.BG, fg=widgets.FG,
                               activebackground=widgets.BG, selectcolor=widgets.BG_CARD).grid(
                    row=row, column=col + 1, sticky="w", pady=2)
            else:
                ttk.Entry(form, textvariable=var, width=32).grid(
                    row=row, column=col + 1, sticky="w", pady=2)
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", padx=6, pady=(0, 4))
        ttk.Button(bar, text="Save as confirmed", style="Accent.TButton",
                   command=self.save_province).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="Clear form", command=self._clear_form).pack(side="left", padx=4)
        self.edit_status = tk.Label(bar, text="", bg=widgets.BG, fg=widgets.BLUE,
                                    anchor="w", font=("Segoe UI", 9))
        self.edit_status.pack(side="left", padx=8)

    # --------------------------------------------------------------- refresh

    def refresh(self, force_profile: bool = False):
        cid = self._cid()
        if cid is None:
            self.summary_label.configure(text="No active campaign selected.")
            return
        try:
            state = geography.map_state(cid, state=getattr(self.app, "state", None))
        except Exception as exc:              # noqa: BLE001
            self.summary_label.configure(text=f"Strategic map could not be built: {exc}")
            return
        self._state = state
        summary = state.get("summary") or {}
        self.summary_label.configure(
            text=(summary.get("text") or "") +
                 "  |  Relative positions only; blank fields are not observed.")
        widgets.set_text(self.coverage_text,
                         geography.coverage_text(cid, data=state.get("coverage")))
        self.coverage_text.configure(state="disabled")
        widgets.set_text(self.planning_text,
                         geography.planning_text(cid, state=getattr(self.app, "state", None),
                                                 data=state.get("planning")))
        self.planning_text.configure(state="disabled")
        self._refresh_sightings(state)
        self._refresh_history(state)
        names = [p["name"] for p in state.get("provinces") or []]
        self.edit_name_combo.configure(values=names)
        self._draw_map()
        provinces = state.get("provinces") or []
        if self._selected_key and any(p["geo_key"] == self._selected_key for p in provinces):
            self._show_selected()
        elif provinces:
            first = next((p for p in provinces if p.get("placed")), provinces[0])
            self.select_province(first["geo_key"], fill_form=True)
        else:
            widgets.set_text(self.detail_text,
                             "No geographic knowledge yet. Observe the strategic map or open "
                             "Province Administration. Nothing is invented.")
            self.detail_text.configure(state="disabled")

    def _refresh_sightings(self, state: dict):
        self.sightings_tree.delete(*self.sightings_tree.get_children())
        for index, item in enumerate(state.get("sightings") or []):
            count = item.get("count")
            self.sightings_tree.insert("", "end", iid=f"s{index}", values=(
                item.get("kind") or "", item.get("name") or "", item.get("side") or "",
                item.get("province_name") or item.get("location") or "unlocated",
                f"{count:g}" if isinstance(count, (int, float)) else "",
                item.get("freshness") or "", item.get("status") or "",
                str(item.get("last_seen_at") or "")[:16].replace("T", " "),
                item.get("uncertainty") or ""))

    def _refresh_history(self, state: dict):
        self.history_tree.delete(*self.history_tree.get_children())
        for index, item in enumerate(state.get("history") or []):
            previous = " / ".join(part for part in (item.get("previous_owner"),
                                                    item.get("previous_side")) if part)
            new = " / ".join(part for part in (item.get("new_owner"),
                                               item.get("new_side")) if part)
            self.history_tree.insert("", "end", iid=f"h{index}", values=(
                str(item.get("observed_at") or "")[:16].replace("T", " "),
                item.get("province_name") or "", previous, new,
                item.get("source") or "", item.get("note") or ""))

    # ------------------------------------------------------------------- map

    def _draw_map(self):
        canvas = self.canvas
        canvas.delete("all")
        self._node_tags = {}
        state = self._state or {}
        provinces = state.get("provinces") or []
        width = max(200, canvas.winfo_width())
        height = max(200, canvas.winfo_height())
        if not provinces:
            canvas.create_text(width / 2, height / 2, fill="#c9d4df",
                               font=("Segoe UI", 11), justify="center",
                               text="No geographic knowledge yet.\n"
                                    "Observe the strategic map or open Province Administration.\n"
                                    "Nothing is invented.")
            return
        placed = [p for p in provinces if p.get("placed") and p.get("x") is not None]
        placed_keys = {p["geo_key"] for p in placed}
        unplaced = [p for p in provinces if p["geo_key"] not in placed_keys]
        band_height = 96 if unplaced else 0
        map_height = max(120, height - band_height)
        if placed:
            xs = [float(p["x"]) for p in placed]
            ys = [float(p["y"]) for p in placed]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            span_x = max(1.0, max_x - min_x)
            span_y = max(1.0, max_y - min_y)
            pad_x, pad_y = 70, 55
            scale = min((width - 2 * pad_x) / span_x, (map_height - 2 * pad_y) / span_y)
            scale = max(8.0, min(scale, 160.0))

            def project(province):
                if span_x < 0.01 and span_y < 0.01:
                    return width / 2, map_height / 2
                px = width / 2 + (float(province["x"]) - (min_x + max_x) / 2) * scale
                py = map_height / 2 + (float(province["y"]) - (min_y + max_y) / 2) * scale
                return px, py
        else:
            project = None
        positions = {p["geo_key"]: project(p) for p in placed} if project else {}
        # Relative links from co-visible labels.
        for relation in state.get("relations") or []:
            a, b = relation.get("from_key"), relation.get("to_key")
            if a in positions and b in positions:
                x1, y1 = positions[a]
                x2, y2 = positions[b]
                canvas.create_line(x1, y1, x2, y2, fill="#33475b", width=1)
        for province in placed:
            x, y = positions[province["geo_key"]]
            self._draw_node(province, x, y, radius=15)
        if unplaced:
            top = height - band_height
            canvas.create_line(10, top, width - 10, top, fill="#33475b")
            canvas.create_text(12, top + 12, anchor="w", fill="#c9d4df",
                               font=("Segoe UI Semibold", 8),
                               text="POSITION NOT ESTABLISHED (relative position unknown)")
            cols = max(1, int((width - 20) // 150))
            for index, province in enumerate(unplaced):
                col = index % cols
                row = index // cols
                x = 78 + col * 150
                y = top + 34 + row * 26
                if y > height - 8:
                    break
                self._draw_node(province, x, y, radius=9, compact=True)

    def _draw_node(self, province: dict, x: float, y: float, radius: int = 15,
                   compact: bool = False):
        canvas = self.canvas
        territory = province.get("territory") or "unknown"
        fill = TERRITORY_COLOURS.get(territory, TERRITORY_COLOURS["unknown"])
        outline, outline_width, dash = STATUS_OUTLINE.get(
            province.get("status") or "provisional", STATUS_OUTLINE["provisional"])
        tag = f"n{len(self._node_tags)}"
        self._node_tags[province["geo_key"]] = tag
        if province.get("geo_key") == self._selected_key:
            canvas.create_oval(x - radius - 5, y - radius - 5, x + radius + 5, y + radius + 5,
                               outline="#ffffff", width=1, dash=(1, 2))
        canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                           fill=fill, outline=outline, width=outline_width,
                           dash=dash if dash else "", tags=(tag,))
        markers = []
        if province.get("victory_points") is not None:
            markers.append(f"VP {province['victory_points']:g}")
        if province.get("city"):
            markers.append("city")
        if province.get("resource"):
            markers.append(str(province["resource"]))
        if province.get("fortifications") is not None:
            markers.append(f"fort {province['fortifications']:g}")
        if province.get("sightings"):
            markers.append(f"x{province['sightings']}")
        label = province.get("name") or ""
        if compact:
            canvas.create_text(x + radius + 6, y, anchor="w", fill="#e6edf3",
                               font=("Segoe UI", 8), text=label, tags=(tag,))
        else:
            canvas.create_text(x, y - radius - 10, anchor="s", fill="#e6edf3",
                               font=("Segoe UI Semibold", 9), text=label, tags=(tag,))
            if markers:
                canvas.create_text(x, y + radius + 4, anchor="n", fill="#b9c6d3",
                                   font=("Segoe UI", 7), text=" ".join(markers), tags=(tag,))
        canvas.tag_bind(tag, "<Button-1>", lambda _event, key=province["geo_key"]:
                        self.select_province(key, fill_form=True))

    # --------------------------------------------------------------- selection

    def select_province(self, geo_key: str, fill_form: bool = False):
        self._selected_key = geo_key
        self._show_selected()
        if fill_form:
            self._fill_form()
        self._draw_map()

    def _province_by_key(self, geo_key: str | None) -> dict | None:
        for province in (self._state or {}).get("provinces") or []:
            if province.get("geo_key") == geo_key:
                return province
        return None

    def _show_selected(self):
        province = self._province_by_key(self._selected_key)
        if province is None:
            return
        state = self._state or {}
        lines = [
            f"{province['name']}  [{province.get('status')}, {province.get('territory')}]",
            f"Kind: {province.get('kind') or 'province'}  |  Confirmed: "
            f"{'yes' if province.get('confirmed') else 'no'}  |  Confidence: "
            f"{float(province.get('confidence') or 0):.2f}",
            f"Owner: {province.get('owner') or 'not observed'}",
            f"Coalition: {province.get('coalition') or 'not observed'}",
            f"Side: {province.get('side') or 'unknown'}",
            f"Victory points: {province['victory_points']:g}" if province.get("victory_points") is not None
            else "Victory points: not observed",
            f"Resource: {province.get('resource') or 'not observed'}",
            "Production: " + (", ".join(f"{v:g}" for v in province.get("production") or [])
                              or "not observed"),
            "Infrastructure: " + (", ".join(province.get("infrastructure") or [])
                                  or "not observed"),
            f"Fortifications: {province['fortifications']:g}" if province.get("fortifications") is not None
            else "Fortifications: not observed",
            f"Important city: {'yes' if province.get('city') else 'not observed'}",
            f"Importance: {province.get('importance') or 'not recorded'}",
            f"Last observed: {str(province.get('last_observed_at') or '')[:16].replace('T', ' ')} "
            f"({province.get('freshness')}, age {province.get('age_hours')} h)",
            f"Position: {province.get('position_source')}  |  {province.get('position_uncertainty')}",
            f"Relative position: x={float(province.get('x')):.2f} "
            f"y={float(province.get('y')):.2f}"
            if province.get("placed") else "Relative position: not established",
            f"Military sightings at province: {province.get('sightings', 0)}",
        ]
        if province.get("notes"):
            lines.append(f"Notes: {province['notes']}")
        data = province.get("data") or {}
        if data.get("morale") is not None:
            lines.append(f"Morale: {data['morale']}%")
        if data.get("level") is not None:
            lines.append(f"Province level: {data['level']}")
        neighbors = []
        for relation in state.get("relations") or []:
            if relation.get("from_key") == province["geo_key"]:
                neighbors.append(relation.get("to_name") or relation.get("to_key"))
            elif relation.get("to_key") == province["geo_key"]:
                neighbors.append(relation.get("from_name") or relation.get("from_key"))
        lines.append("Co-visible neighbours: " + (", ".join(sorted(set(neighbors)))
                                                  if neighbors else "none recorded"))
        lines.append("")
        lines.append("Blank fields mean the information was not observed. No value is invented.")
        widgets.set_text(self.detail_text, "\n".join(lines))
        self.detail_text.configure(state="disabled")

    def _fill_form(self):
        province = self._province_by_key(self._selected_key)
        if province is None:
            return
        self._form_key = province["geo_key"]
        self.edit_name_var.set(province["name"])
        self.edit_owner_var.set(province.get("owner") or "")
        self.edit_coalition_var.set(province.get("coalition") or "")
        self.edit_side_var.set(province.get("side") or "unknown")
        self.edit_vp_var.set("" if province.get("victory_points") is None
                             else f"{province['victory_points']:g}")
        self.edit_resource_var.set(province.get("resource") or "")
        self.edit_production_var.set(", ".join(f"{v:g}" for v in province.get("production") or []))
        self.edit_infrastructure_var.set(", ".join(province.get("infrastructure") or []))
        self.edit_fortifications_var.set("" if province.get("fortifications") is None
                                         else f"{province['fortifications']:g}")
        self.edit_city_var.set(bool(province.get("city")))
        self.edit_importance_var.set(province.get("importance") or "")
        self.edit_notes_var.set(province.get("notes") or "")

    def _clear_form(self):
        self._form_key = None
        for var in (self.edit_name_var, self.edit_owner_var, self.edit_coalition_var,
                    self.edit_vp_var, self.edit_resource_var, self.edit_production_var,
                    self.edit_infrastructure_var, self.edit_fortifications_var,
                    self.edit_importance_var, self.edit_notes_var):
            var.set("")
        self.edit_side_var.set("unknown")
        self.edit_city_var.set(False)
        self.edit_status.configure(text="Form cleared.", fg=widgets.BLUE)

    def _on_edit_name_selected(self, _event=None):
        name = self.edit_name_var.get().strip()
        for province in (self._state or {}).get("provinces") or []:
            if province["name"].casefold() == name.casefold():
                self.select_province(province["geo_key"], fill_form=True)
                return

    # ------------------------------------------------------------------ actions

    def confirm_selected(self):
        cid = self._cid()
        if cid is None or not self._selected_key:
            return
        try:
            geography.confirm_province(cid, self._selected_key)
            self.edit_status.configure(text="Province confirmed by the player.", fg=widgets.GREEN)
            self.refresh()
        except Exception as exc:              # noqa: BLE001
            self.edit_status.configure(text=f"Could not confirm: {exc}", fg=widgets.RED)

    def save_province(self):
        cid = self._cid()
        name = self.edit_name_var.get().strip()
        if cid is None or not name:
            self.edit_status.configure(text="Select or type a province name first.", fg=widgets.RED)
            return
        fields = {
            "owner": self.edit_owner_var.get().strip(),
            "coalition": self.edit_coalition_var.get().strip(),
            "side": self.edit_side_var.get().strip() or "unknown",
            "resource": self.edit_resource_var.get().strip(),
            "importance": self.edit_importance_var.get().strip(),
            "notes": self.edit_notes_var.get().strip(),
            "city": bool(self.edit_city_var.get()),
        }
        for key, var in (("victory_points", self.edit_vp_var),
                         ("fortifications", self.edit_fortifications_var)):
            text = var.get().strip()
            if text:
                try:
                    fields[key] = float(text)
                except ValueError:
                    self.edit_status.configure(
                        text=f"{key.replace('_', ' ').capitalize()} must be a number.",
                        fg=widgets.RED)
                    return
        for key, var in (("production", self.edit_production_var),
                         ("infrastructure", self.edit_infrastructure_var)):
            text = var.get().strip()
            if text:
                fields[key] = text
        try:
            result = geography.update_province(cid, name, fields, confirmed=True)
            if not result.get("ok"):
                self.edit_status.configure(text=result.get("reason") or "Could not save.",
                                           fg=widgets.RED)
                return
            province = result.get("province") or {}
            self._selected_key = province.get("geo_key") or self._selected_key
            self._form_key = self._selected_key
            self.edit_status.configure(
                text="Saved as player-confirmed. Automatic reads cannot overwrite it.",
                fg=widgets.GREEN)
            self.refresh()
        except Exception as exc:              # noqa: BLE001
            self.edit_status.configure(text=f"Could not save: {exc}", fg=widgets.RED)
