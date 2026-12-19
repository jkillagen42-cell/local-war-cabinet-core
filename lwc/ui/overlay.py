"""Compact intelligence panel that sits over the game.

It is movable, resizable, can stay on top, and can be made partly transparent.
It cannot act on the game: it only shows text.
"""
from __future__ import annotations

import tkinter as tk

from . import widgets


class Overlay(tk.Toplevel):
    def __init__(self, master, app, width: int = 360, height: int = 430):
        super().__init__(master)
        self.app = app
        self.title("War Cabinet")
        self.configure(bg=widgets.BG)
        self.geometry(app.settings.overlay_geometry)
        self.minsize(250, 130)
        self.resizable(True, True)
        self.compact = bool(app.settings.overlay_compact)
        if app.settings.always_on_top:
            self.attributes("-topmost", True)
        self.attributes("-alpha", max(0.4, min(1.0, app.settings.overlay_alpha)))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._wrap()

    # ------------------------------------------------------------------ build

    def _build(self):
        header = tk.Frame(self, bg=widgets.BG_CARD)
        header.pack(fill="x")
        self.threat_bar = tk.Frame(self, bg=widgets.FG_DIM, height=4)
        self.threat_bar.pack(fill="x")
        tk.Label(header, text="WAR CABINET", bg=widgets.BG_CARD, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 10)).pack(side="left", padx=8, pady=5)
        self.status = tk.Label(header, text="idle", bg=widgets.BG_CARD, fg=widgets.FG_DIM,
                               font=("Segoe UI", 8))
        self.status.pack(side="right", padx=8)
        self.pin_button = tk.Button(header, text="pin", relief="flat", bg=widgets.BG_CARD,
                                    fg=widgets.ACCENT if self.app.settings.always_on_top else widgets.FG_DIM,
                                    font=("Segoe UI", 8), bd=0, command=self.toggle_topmost)
        self.pin_button.pack(side="right")
        self.size_button = tk.Button(header, text="-" if not self.compact else "+", relief="flat",
                                     bg=widgets.BG_CARD, fg=widgets.FG_DIM, font=("Segoe UI", 9, "bold"),
                                     bd=0, width=2, command=self.toggle_compact)
        self.size_button.pack(side="right")

        body = tk.Frame(self, bg=widgets.BG)
        body.pack(fill="both", expand=True, padx=9, pady=8)
        self.body = body
        self.priority = tk.Label(body, text="", bg=widgets.BG, fg=widgets.ACCENT,
                                 font=("Segoe UI Semibold", 10), anchor="w")
        self.priority.pack(fill="x")
        self.title_lbl = tk.Label(body, text="No analysis yet", bg=widgets.BG, fg=widgets.FG,
                                  font=("Segoe UI Semibold", 11), wraplength=320,
                                  justify="left", anchor="w")
        self.title_lbl.pack(fill="x", pady=(2, 6))
        self.detail = tk.Label(body, text="Select a game window, then press Analyze.",
                               bg=widgets.BG, fg=widgets.FG_DIM, font=("Segoe UI", 9),
                               wraplength=320, justify="left", anchor="nw")
        self.detail.pack(fill="both", expand=True)
        self.more = tk.Label(body, text="", bg=widgets.BG, fg=widgets.BLUE,
                             font=("Segoe UI", 8), wraplength=320, justify="left", anchor="w")
        self.more.pack(fill="x", pady=(6, 0))

        self.alpha_row = tk.Frame(self, bg=widgets.BG_CARD)
        self.alpha_row.pack(fill="x")
        tk.Label(self.alpha_row, text="see-through", bg=widgets.BG_CARD, fg=widgets.FG_DIM,
                 font=("Segoe UI", 7)).pack(side="left", padx=(8, 4))
        self.alpha_scale = tk.Scale(self.alpha_row, from_=40, to=100, orient="horizontal",
                                    showvalue=False, bg=widgets.BG_CARD, fg=widgets.FG,
                                    troughcolor=widgets.BG_ALT, highlightthickness=0, bd=0,
                                    sliderlength=14, command=self._change_alpha)
        self.alpha_scale.set(int(max(0.4, min(1.0, self.app.settings.overlay_alpha)) * 100))
        self.alpha_scale.pack(side="left", fill="x", expand=True, padx=(0, 8))

        footer = tk.Frame(self, bg=widgets.BG_CARD)
        footer.pack(fill="x")
        self.analyze_button = tk.Button(footer, text="Analyze", command=self.app.overlay_analyze,
                                        relief="flat", bd=0, bg=widgets.BG_ALT, fg=widgets.FG,
                                        activebackground="#2b3846", activeforeground=widgets.FG,
                                        font=("Segoe UI", 8), padx=8, pady=4)
        self.analyze_button.pack(side="left", padx=(6, 0), pady=5)
        self.monitor_button = tk.Button(footer, text="Monitor", command=self.app.toggle_monitor,
                                        relief="flat", bd=0, bg=widgets.BG_ALT, fg=widgets.FG,
                                        activebackground="#2b3846", activeforeground=widgets.FG,
                                        font=("Segoe UI", 8), padx=8, pady=4)
        self.monitor_button.pack(side="left", padx=(4, 0), pady=5)
        tk.Button(footer, text="Dashboard", command=self.app.show_dashboard, relief="flat", bd=0,
                  bg=widgets.BG_ALT, fg=widgets.FG, activebackground="#2b3846",
                  activeforeground=widgets.FG, font=("Segoe UI", 8), padx=8, pady=4).pack(
            side="left", padx=(4, 0), pady=5)
        tk.Button(footer, text="x", command=self.close, relief="flat", bd=0, bg=widgets.BG_CARD,
                  fg=widgets.FG_DIM, font=("Segoe UI", 8, "bold"), padx=6).pack(side="right", padx=4)

        self.bind("<Configure>", self._wrap)
        self.apply_compact()

    # ---------------------------------------------------------------- actions

    def _wrap(self, _event=None):
        try:
            if not self.winfo_exists():
                return
            width = max(200, self.winfo_width() - 40)
            for widget in (self.title_lbl, self.detail, self.more):
                widget.configure(wraplength=width)
        except tk.TclError:
            return          # the window was closed while it was being resized

    def _change_alpha(self, value):
        alpha = max(0.4, min(1.0, int(float(value)) / 100))
        try:
            self.attributes("-alpha", alpha)
        except tk.TclError:
            return
        self.app.settings.overlay_alpha = alpha
        self.app.settings.save()

    def toggle_topmost(self):
        current = bool(self.attributes("-topmost"))
        self.attributes("-topmost", not current)
        self.pin_button.configure(fg=widgets.ACCENT if not current else widgets.FG_DIM)
        self.app.settings.always_on_top = not current
        self.app.settings.save()

    def toggle_compact(self):
        self.compact = not self.compact
        self.size_button.configure(text="+" if self.compact else "-")
        self.app.settings.overlay_compact = self.compact
        self.app.settings.save()
        self.apply_compact()

    def apply_compact(self):
        if self.compact:
            self.detail.pack_forget()
            self.more.pack_forget()
            self.alpha_row.pack_forget()
            self.title_lbl.configure(font=("Segoe UI Semibold", 10))
        else:
            self.detail.pack(fill="both", expand=True)
            self.more.pack(fill="x", pady=(6, 0))
            self.alpha_row.pack(fill="x", after=self.body)
            self.title_lbl.configure(font=("Segoe UI Semibold", 11))

    # ---------------------------------------------------------------- display

    def set_busy(self, busy: bool, stage: str = ""):
        self.status.configure(text=stage if busy else "idle",
                              fg=widgets.ACCENT if busy else widgets.FG_DIM)
        self.analyze_button.configure(state="disabled" if busy else "normal",
                                      text="Working..." if busy else "Analyze")
        self.monitor_button.configure(text="Pause" if getattr(self.app, "monitoring", False) else "Monitor")

    def update_recommendation(self, recommendations: list[dict], extra: str = "", status: str = ""):
        try:
            self.winfo_exists()
        except tk.TclError:
            return
        if status:
            self.status.configure(text=status)
        if not recommendations:
            self.priority.configure(text="")
            self.title_lbl.configure(text="No recommendation yet")
            self.detail.configure(text=extra or "Analyse the game window to get a briefing.")
            self.more.configure(text="")
            self.threat_bar.configure(bg=widgets.FG_DIM)
            return
        top = recommendations[0]
        colour = widgets.PRIORITY_COLOURS.get(top["priority"], widgets.ACCENT)
        self.threat_bar.configure(bg=colour)
        self.priority.configure(text=f"{top['priority'].upper()} - {top['category']}", fg=colour)
        self.title_lbl.configure(text=top["title"])
        self.detail.configure(text=f"{top['action']}\n\nWhy: {top['evidence']}")
        rest = [f"{r['priority']}: {r['title']}" for r in recommendations[1:3]]
        self.more.configure(text=("Also: " + "; ".join(rest)) if rest else "")

    def close(self):
        self.app.settings.overlay_geometry = self.geometry()
        self.app.settings.save()
        self.destroy()
        self.app.overlay = None
