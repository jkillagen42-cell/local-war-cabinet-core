"""Local War Cabinet - main desktop application.

Advisory only: this file reads a picture of a window that the user selected and
shows text. It never sends input to the game and never touches game memory.
"""
from __future__ import annotations

import json
import re
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from .. import advisor, analysis, campaign, capture, collect, combat, command, db, economy, intel, military, ocr, rules, strategy, vision
from .. import live as live_module
from ..config import GAMES, Settings
from ..ollama import Ollama, OllamaError
from . import widgets
from .briefing_center import BriefingCenter
from .command_center import CommandCenter
from .dropfiles import DropTarget
from .economy_center import EconomicIntelligence
from .intel_center import IntelCenter
from .military_center import MilitaryCenter
from .overlay import Overlay
from .strategic_map import StrategicMap
from .training_center import TrainingCenter
from .workspace import (BROWSER_IDS, BROWSER_LABELS, DEFAULT_BROWSER, GameWorkspace,
                        WorkspaceSidebar, detect_installed_browsers, normalize_browser)

GAME_LABELS = {"call_of_war": "Call of War", "supremacy_1914": "Supremacy 1914"}
DOCTRINES = ["Allies", "Axis", "Comintern", "Pan-Asian"]

ADVISOR_SYSTEM = """You are the analyst of a local war cabinet for the game Call of War.
Use only the facts in the briefing. Never invent units, provinces or numbers.
If a fact is missing, say it is not visible.
Answer in at most 110 words with these four short lines:
Observation: ...
Action: ...
Risk: ...
Confidence: ..."""


class CabinetApp(tk.Tk):
    def __init__(self, settings: Settings | None = None):
        super().__init__()
        self.settings = settings or Settings.load()
        self.geometry("1240x820")
        self.minsize(1040, 680)
        self.configure(bg=widgets.BG)
        self.title("Local War Cabinet - advisory only")
        widgets.apply_theme(self)

        self.client = Ollama(self.settings.ollama_url)
        self.db_path = db.init_db()
        self.windows: list[capture.WindowInfo] = []
        self.selected_window: capture.WindowInfo | None = None
        self.preview_photo = None
        self.preview_image: Image.Image | None = None
        self.last_result: dict = {}
        self.last_ocr_text: str = ""
        self.state: dict = {}
        self.recommendations: list[dict] = []
        self.changes: list[str] = []
        self.busy = False
        self._closing = False
        self.monitoring = False
        self.monitor_job = None
        self.recon_engine = None
        self.capture_source = None
        self.last_fingerprint: bytes = b""
        self.overlay: Overlay | None = None
        self.queue: queue.Queue = queue.Queue()
        self.combat_rows: dict[str, list[dict]] = {"mine": [], "enemy": []}
        self.campaign_id: int | None = self.settings.active_campaign_id
        self.manual_resources: dict[str, float] = {}
        self.answer_thread: threading.Thread | None = None
        # Caching and change tracking (phase 2 and 9 of the work)
        self.cached_result: dict = {}
        self.last_fingerprint: bytes = b""
        self.last_analysis_time: float = 0.0
        self.last_full_image: Image.Image | None = None
        self.analysis_started: float = 0.0
        self.stage: str = "idle"
        self.model_stats: dict = {}
        self.visual_tile: int | None = None
        self.visual_text: str = ""

        self._load_ruleset()
        self._ensure_campaign()
        self.workspace = GameWorkspace(self)
        self._build_menu()
        self._build_layout()
        self._refresh_windows()
        self._refresh_history()
        self._refresh_campaign_list()
        self._render_completeness()
        self._render_shared_intel()
        try:
            self._refresh_command_center(evaluate=True)
        except Exception:                     # noqa: BLE001 - command center is optional
            pass
        backup = db.backup_database(self.settings.backup_keep)
        if backup:
            self.stage = f"backup written {backup.name}"
        self._drain_job = self.after(120, self._drain_queue)
        self.after(400, self._open_overlay_if_saved)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ setup

    def _load_ruleset(self):
        self.ruleset = db.active_ruleset(self.settings.game)
        if self.ruleset:
            self.units = db.units_for(self.ruleset["id"], "Allies")
            self.modifiers = {
                r["key"]: r["value"] for r in db.rules(self.ruleset["id"], "doctrine_modifiers")
            }
            self.game_rules = {r["key"]: r["value"] for r in db.rules(self.ruleset["id"])}
        else:
            self.units, self.modifiers, self.game_rules = [], {}, {}
        self._sync_doctrine_to_combat()

    def _ensure_campaign(self):
        if self.campaign_id:
            exists = any(c["id"] == self.campaign_id for c in db.campaigns())
            if exists:
                return
        rows = db.campaigns()
        if rows:
            self.campaign_id = rows[0]["id"]
        else:
            self.campaign_id = db.create_campaign(
                self.settings.campaign_name, self.settings.game, doctrine=self.settings.doctrine
            )
        self.settings.active_campaign_id = self.campaign_id
        self.settings.save()

    def _build_menu(self):
        menu = tk.Menu(self, tearoff=False, bg=widgets.BG_ALT, fg=widgets.FG,
                       activebackground="#2b3846", activeforeground=widgets.FG)
        self.configure(menu=menu)
        view = tk.Menu(menu, tearoff=False, bg=widgets.BG_ALT, fg=widgets.FG)
        view.add_command(label="Open game workspace", command=self.open_game_workspace)
        view.add_command(label="Collapse sidebar", command=lambda: self.workspace.collapse_sidebar())
        view.add_command(label="Fullscreen game", command=lambda: self.workspace.fullscreen_game())
        view.add_command(label="Restore sidebar", command=lambda: self.workspace.restore_sidebar())
        view.add_separator()
        view.add_command(label="Show overlay", command=self.show_overlay)
        view.add_command(label="Hide overlay", command=self._hide_overlay)
        view.add_command(label="Release GPU memory", command=self._unload_models)
        menu.add_cascade(label="View", menu=view)
        helpmenu = tk.Menu(menu, tearoff=False, bg=widgets.BG_ALT, fg=widgets.FG)
        helpmenu.add_command(label="Sources and rules", command=self._show_sources)
        menu.add_cascade(label="Help", menu=helpmenu)

    def _build_layout(self):
        header = tk.Frame(self, bg=widgets.BG_CARD)
        header.pack(fill="x")
        tk.Label(header, text="LOCAL WAR CABINET", bg=widgets.BG_CARD, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 14)).pack(side="left", padx=14, pady=8)
        tk.Label(header, text="advisory only - never controls the game", bg=widgets.BG_CARD,
                 fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        self.header_status = tk.Label(header, text="idle", bg=widgets.BG_CARD, fg=widgets.FG_DIM,
                                      font=("Segoe UI", 9))
        self.header_status.pack(side="right", padx=14)

        self.workspace_nav = tk.Frame(self, bg=widgets.BG_CARD)
        ttk.Button(self.workspace_nav, text="Sidebar",
                   command=lambda: self.notebook.select(self.workspace_sidebar_tab)).pack(
            side="left", padx=(6, 2), pady=4)
        self.workspace_tab_var = tk.StringVar()
        self.workspace_tab_box = ttk.Combobox(
            self.workspace_nav, textvariable=self.workspace_tab_var, state="readonly", width=11)
        self.workspace_tab_box.pack(side="left", padx=2, pady=4)
        self.workspace_tab_box.bind("<<ComboboxSelected>>", self._on_workspace_tab_selected)
        ttk.Button(self.workspace_nav, text="Restore",
                   command=lambda: self.workspace.restore_sidebar()).pack(
            side="right", padx=(4, 8), pady=4)
        ttk.Button(self.workspace_nav, text="Fullscreen",
                   command=lambda: self.workspace.fullscreen_game()).pack(
            side="right", padx=4, pady=4)
        ttk.Button(self.workspace_nav, text="Collapse",
                   command=lambda: self.workspace.collapse_sidebar()).pack(
            side="right", padx=4, pady=4)

        self._tab_titles = []
        self._tab_short_titles = ["Dash", "Intel", "Visual", "Advisor", "Combat", "Economy",
                                  "Diplo", "History", "Settings", "Sidebar", "Command",
                                  "Military", "Map", "Econ", "Brief", "Train"]
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=8)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_notebook_tab_changed)
        self._build_dashboard(self._add_tab("Dashboard"))
        self._build_intel_center(self._add_tab("Intelligence Center"))
        self._build_visual(self._add_tab("Visual Check"))
        self._build_intel(self._add_tab("Strategic Intelligence"))
        self._build_combat(self._add_tab("Combat Calculator"))
        self._build_economy(self._add_tab("Economy Advisor"))
        self._build_diplomacy(self._add_tab("Diplomatic Advisor"))
        self._build_history(self._add_tab("Campaign History"))
        self._build_settings(self._add_tab("Settings"))
        self._build_workspace_sidebar(self._add_tab("Game Sidebar"))
        self._build_command_center(self._add_tab("Campaign Command Center"))
        self._build_military_center(self._add_tab("Military Intelligence"))
        self._build_strategic_map(self._add_tab("Strategic Map"))
        self._build_economic_intelligence(self._add_tab("Economic Intelligence"))
        self._build_briefing_center(self._add_tab("Strategic Briefing"))
        self._build_training_center(self._add_tab("Training Academy"))
        self.workspace_tab_box.configure(values=self._tab_short_titles)

    def _build_intel_center(self, parent):
        self.intel_center = IntelCenter(parent, self)
        self.intel_center.pack(fill="both", expand=True)
        # Drag and drop of screenshot files onto the window (Windows only, optional).
        try:
            self.drop_target = DropTarget(self, self.intel_center.dropped)
        except Exception:                     # noqa: BLE001 - browse and paste still work
            self.drop_target = None

    def refresh_from_intel(self):
        """Rebuild advice and dashboard numbers after new intelligence arrives."""
        try:
            extra = advisor.advise(self.campaign_id)
        except Exception:                     # noqa: BLE001 - never break the UI on advice
            extra = []
        if extra:
            self.recommendations = extra + [rec for rec in self.recommendations
                                            if rec.get("title") not in {e["title"] for e in extra}]
            self._render_recommendations()
            if self.overlay:
                self.overlay.update_recommendation(self.recommendations, status="intelligence updated")
        self._render_completeness()
        self._render_shared_intel()
        self._refresh_command_center()
        self._refresh_economic_intelligence()

    def _render_shared_intel(self):
        """Show the same authoritative campaign records that the other tabs read."""
        if not hasattr(self, "shared_intel_text"):
            return
        try:
            rows = intel.records(self.campaign_id, include_stale=False, limit=400)
        except Exception:                     # noqa: BLE001
            rows = []
        wanted = [row for row in rows
                  if row.get("kind") in ("province", "counter", "resource", "army")]
        lines = []
        if not wanted:
            lines.append("No shared intelligence yet. Start live monitoring or analyse a screen.")
        else:
            for row in wanted[:12]:
                status = intel.display_status(row)
                lines.append(f"{row['kind']:<8} {row['subject']} {row.get('attribute') or ''} "
                             f"{row.get('value') or ''} [{status}, conf {row.get('confidence', 0):.2f}]")
            if len(wanted) > 12:
                lines.append(f"... and {len(wanted) - 12} more shared record(s).")
        widgets.set_text(self.shared_intel_text, "\n".join(lines))
        self.shared_intel_text.configure(state="disabled")

    def _refresh_shared_intel(self):
        self.refresh_from_intel()
        if hasattr(self, "intel_center"):
            try:
                self.intel_center.refresh_campaign()
            except Exception:                 # noqa: BLE001
                pass
        if hasattr(self, "workspace_sidebar"):
            try:
                self.workspace_sidebar.refresh()
            except Exception:                 # noqa: BLE001
                pass

    def _render_completeness(self):
        try:
            summary = intel.completeness(self.campaign_id)
        except Exception:                     # noqa: BLE001
            return
        if hasattr(self, "completeness_label"):
            self.completeness_label.configure(
                text=f"Intelligence coverage {summary['percent']}%  ({summary['basis']})")

    def _add_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.notebook, bg=widgets.BG)
        self.notebook.add(frame, text=f"  {title}  ")
        self._tab_titles.append(title)
        return frame

    def _on_workspace_tab_selected(self, _event=None):
        index = self.workspace_tab_box.current()
        if 0 <= index < len(self._tab_titles):
            try:
                self.notebook.select(index)
            except tk.TclError:
                pass

    def _on_notebook_tab_changed(self, _event=None):
        try:
            index = self.notebook.index("current")
            if 0 <= index < len(self._tab_short_titles):
                self.workspace_tab_var.set(self._tab_short_titles[index])
            if (hasattr(self, "military_center_tab")
                    and self.notebook.select() == str(self.military_center_tab)):
                self._refresh_military_center()
            if (hasattr(self, "strategic_map_tab")
                    and self.notebook.select() == str(self.strategic_map_tab)):
                self._refresh_strategic_map()
            if (hasattr(self, "economic_intelligence_tab")
                    and self.notebook.select() == str(self.economic_intelligence_tab)):
                self._refresh_economic_intelligence()
            if (hasattr(self, "briefing_center_tab")
                    and self.notebook.select() == str(self.briefing_center_tab)):
                self._refresh_briefing()
            if (hasattr(self, "training_center_tab")
                    and self.notebook.select() == str(self.training_center_tab)):
                self._refresh_training()
        except (tk.TclError, IndexError):
            pass

    def _set_workspace_mode(self, active: bool):
        """Keep the narrow sidebar readable while preserving access to every tab."""
        if not hasattr(self, "workspace_nav"):
            return
        try:
            if active:
                self.workspace_nav.pack(fill="x", padx=8, pady=(6, 0), before=self.notebook)
                hidden = {0, 2, 6, 7, 8}
                short = {1: " Intel ", 3: " Advisor ", 4: " Combat ", 5: " Economy ",
                         9: " Sidebar ", 10: " Command ", 11: " Military ", 12: " Map ",
                         13: " Econ ", 14: " Brief ", 15: " Train "}
                for index, title in enumerate(self._tab_titles):
                    if index in hidden:
                        self.notebook.tab(index, state="hidden")
                    else:
                        self.notebook.tab(index, state="normal",
                                          text=short.get(index, f"  {title}  "))
            else:
                self.workspace_nav.pack_forget()
                for index, title in enumerate(self._tab_titles):
                    self.notebook.tab(index, state="normal", text=f"  {title}  ")
        except tk.TclError:
            pass

    # -------------------------------------------------------------- dashboard

    def _build_workspace_sidebar(self, parent):
        self.workspace_sidebar_tab = parent
        self.workspace_sidebar = WorkspaceSidebar(parent, self)
        self.workspace_sidebar.pack(fill="both", expand=True)

    def _build_command_center(self, parent):
        self.command_center_tab = parent
        self.command_center = CommandCenter(parent, self)
        self.command_center.pack(fill="both", expand=True)

    def _build_military_center(self, parent):
        self.military_center_tab = parent
        self.military_center = MilitaryCenter(parent, self)
        self.military_center.pack(fill="both", expand=True)

    def _build_strategic_map(self, parent):
        self.strategic_map_tab = parent
        self.strategic_map = StrategicMap(parent, self)
        self.strategic_map.pack(fill="both", expand=True)

    def _build_economic_intelligence(self, parent):
        self.economic_intelligence_tab = parent
        self.economic_intelligence = EconomicIntelligence(parent, self)
        self.economic_intelligence.pack(fill="both", expand=True)

    def _build_briefing_center(self, parent):
        self.briefing_center_tab = parent
        self.briefing_center = BriefingCenter(parent, self)
        self.briefing_center.pack(fill="both", expand=True)

    def open_briefing(self, tab_index: int = 0):
        """Open the unified Strategic Briefing tab from the sidebar or other tabs."""
        try:
            self.notebook.select(self.briefing_center_tab)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.briefing_center.tabs.select(tab_index)
        except (tk.TclError, AttributeError):
            pass
        self._refresh_briefing(force_profile=True)

    def _refresh_briefing(self, force_profile: bool = False):
        if not hasattr(self, "briefing_center"):
            return
        try:
            visible = (hasattr(self, "briefing_center_tab")
                       and self.notebook.select() == str(self.briefing_center_tab))
            if not visible and not force_profile:
                return
            self.briefing_center.refresh(force_profile=force_profile)
        except Exception:                     # noqa: BLE001 - briefing must not break the UI
            pass

    def _build_training_center(self, parent):
        self.training_center_tab = parent
        self.training_center = TrainingCenter(parent, self)
        self.training_center.pack(fill="both", expand=True)

    def open_training(self, tab_index: int = 0):
        """Open the Training Academy tab from the sidebar or other tabs."""
        try:
            self.notebook.select(self.training_center_tab)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.training_center.tabs.select(tab_index)
        except (tk.TclError, AttributeError):
            pass
        self._refresh_training(force=True)

    def _refresh_training(self, force: bool = False):
        if not hasattr(self, "training_center"):
            return
        try:
            visible = (hasattr(self, "training_center_tab")
                       and self.notebook.select() == str(self.training_center_tab))
            if not visible and not force:
                return
            self.training_center.refresh()
        except Exception:                     # noqa: BLE001 - academy must not break the UI
            pass

    def open_advisor(self):
        """Focus the Ask advisor input from the unified briefing or sidebar."""
        try:
            self.notebook.select(3)
        except tk.TclError:
            pass
        entry = getattr(self, "ask_entry", None)
        if entry is not None:
            try:
                entry.focus_set()
            except tk.TclError:
                pass

    def open_economic_intelligence(self, tab_index: int = 0):
        """Open the Economic Intelligence tab from the sidebar or another tab."""
        try:
            self.notebook.select(self.economic_intelligence_tab)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.economic_intelligence.tabs.select(tab_index)
        except (tk.TclError, AttributeError):
            pass
        self._refresh_economic_intelligence(force_profile=True)

    def _refresh_economic_intelligence(self, force_profile: bool = False):
        if not hasattr(self, "economic_intelligence"):
            return
        try:
            visible = (hasattr(self, "economic_intelligence_tab")
                       and self.notebook.select() == str(self.economic_intelligence_tab))
            if not visible and not force_profile:
                return
            self.economic_intelligence.refresh(force_profile=force_profile)
        except Exception:                     # noqa: BLE001
            pass

    def open_strategic_map(self, tab_index: int = 0):
        """Open the Strategic Map tab from the sidebar or another tab."""
        try:
            self.notebook.select(self.strategic_map_tab)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.strategic_map.tabs.select(tab_index)
        except (tk.TclError, AttributeError):
            pass
        self._refresh_strategic_map()

    def _refresh_strategic_map(self, force_profile: bool = False):
        if not hasattr(self, "strategic_map"):
            return
        try:
            visible = (hasattr(self, "strategic_map_tab")
                       and self.notebook.select() == str(self.strategic_map_tab))
            if not visible and not force_profile:
                return
            self.strategic_map.refresh(force_profile=force_profile)
        except Exception:                     # noqa: BLE001
            pass

    def open_military(self, tab_index: int = 0):
        """Open Military Intelligence (or its Briefing tab) from the sidebar."""
        try:
            self.notebook.select(self.military_center_tab)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.military_center.open_tab(tab_index)
        except (tk.TclError, AttributeError):
            pass
        self._refresh_military_center()

    def _refresh_military_center(self, force_profile: bool = False):
        if not hasattr(self, "military_center"):
            return
        try:
            # Avoid rebuilding the briefing on every live frame while another
            # tab is open; force_profile covers campaign/command edits.
            visible = (hasattr(self, "military_center_tab")
                       and self.notebook.select() == str(self.military_center_tab))
            if not visible and not force_profile:
                return
            self.military_center.refresh(force_profile=force_profile)
        except Exception:                     # noqa: BLE001
            pass

    def open_command_center(self, tab_index: int = 0):
        """Open the Campaign Command Center from the compact sidebar."""
        try:
            self.notebook.select(self.command_center_tab)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.command_center.tabs.select(tab_index)
        except (tk.TclError, AttributeError):
            pass

    def _refresh_command_center(self, evaluate: bool = False):
        if evaluate:
            try:
                command.evaluate_alerts(self.campaign_id, state=self.state,
                                        recommendations=self.recommendations)
            except Exception:                 # noqa: BLE001
                pass
        if hasattr(self, "command_center"):
            try:
                self.command_center.refresh()
            except Exception:                 # noqa: BLE001
                pass
        if hasattr(self, "workspace_sidebar"):
            try:
                self.workspace_sidebar.refresh_command()
            except Exception:                 # noqa: BLE001
                pass
        self._refresh_military_center()
        self._refresh_strategic_map()
        self._refresh_economic_intelligence()

    def refresh_command_center(self):
        """Re-evaluate alerts and refresh the Command Center and sidebar."""
        self._refresh_command_center(evaluate=True)

    def command_changed(self, reason: str = "Campaign Command Center updated"):
        """Re-apply player intent to advice after an edit in the Command Center."""
        try:
            if self.last_result:
                self._recompute(reason)
            else:
                try:
                    self.recommendations = advisor.advise(self.campaign_id)
                except Exception:             # noqa: BLE001
                    pass
                self._render_recommendations()
            self.refresh_from_intel()
            self._render_economy()
            self._refresh_diplomacy()
            if hasattr(self, "intel_center"):
                try:
                    self.intel_center.refresh_campaign()
                except Exception:             # noqa: BLE001
                    pass
            self.status_label.configure(
                text=f"{reason}. Advice updated to respect your Command Center.")
        except Exception as exc:             # noqa: BLE001
            try:
                self.status_label.configure(
                    text=f"Command Center saved, but advice refresh had a problem: {exc}")
            except tk.TclError:
                pass
        finally:
            try:
                self._refresh_command_center()
            except Exception:                 # noqa: BLE001
                pass

    def open_game_workspace(self):
        """Open the selected browser and dock it beside the cabinet sidebar."""
        return self.workspace.open()

    def _build_dashboard(self, parent):
        ws_bar = tk.Frame(parent, bg=widgets.BG)
        ws_bar.pack(fill="x", pady=(4, 2))
        ttk.Button(ws_bar, text="Open Game Workspace", style="Accent.TButton",
                   command=self.open_game_workspace).pack(side="left")
        initial_browser = normalize_browser(getattr(self.settings, "workspace_browser",
                                                    DEFAULT_BROWSER))
        self.workspace_status_label = tk.Label(
            ws_bar, text=f"{BROWSER_LABELS[initial_browser]} workspace: closed.", bg=widgets.BG,
            fg=widgets.FG_DIM, anchor="w", font=("Segoe UI", 9))
        self.workspace_status_label.pack(side="left", padx=8)
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", pady=(4, 6))
        tk.Label(bar, text="Window:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.window_var = tk.StringVar()
        self.window_box = ttk.Combobox(bar, textvariable=self.window_var, width=52, state="readonly")
        self.window_box.pack(side="left", padx=6)
        self.window_box.bind("<<ComboboxSelected>>", self._on_window_selected)
        ttk.Button(bar, text="Refresh list", command=self._refresh_windows).pack(side="left")
        ttk.Button(bar, text="Analyze screen", style="Accent.TButton",
                   command=self.analyze_screen).pack(side="left", padx=6)
        self.monitor_button = ttk.Button(bar, text="Start monitoring", command=self.toggle_monitor)
        self.monitor_button.pack(side="left")
        ttk.Button(bar, text="Force re-read", command=lambda: self.analyze_screen(force=True)).pack(
            side="left", padx=6)
        ttk.Button(bar, text="Overlay", command=self.show_overlay).pack(side="left")

        body = tk.Frame(parent, bg=widgets.BG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3, uniform="dash")
        body.columnconfigure(1, weight=2, uniform="dash")
        body.rowconfigure(0, weight=1)
        body.rowconfigure(1, weight=0)

        preview_card = widgets.Card(body, "Captured window")
        preview_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.preview_label = tk.Label(preview_card, text="No capture yet.\nSelect the game window and press Analyze screen.",
                                      bg=widgets.BG_CARD, fg=widgets.FG_DIM, font=("Segoe UI", 10))
        self.preview_label.pack(fill="both", expand=True, padx=8, pady=8)

        right = tk.Frame(body, bg=widgets.BG)
        right.grid(row=0, column=1, sticky="nsew")
        evidence_card = widgets.Card(right, "Evidence")
        evidence_card.pack(fill="both", expand=True, pady=(0, 6))
        self.evidence_text = widgets.text_block(evidence_card, height=3)
        self.evidence_text.insert("1.0", "Nothing analysed yet.")
        self.evidence_text.configure(state="disabled")

        detect_card = widgets.Card(right, "Detected armies (double-click to correct)")
        detect_card.pack(fill="both", expand=True)
        columns = ("owner", "relation", "province", "units", "conf")
        self.detect_tree = ttk.Treeview(detect_card, columns=columns, show="headings", height=3)
        for column, label, width in (
            ("owner", "Owner", 90), ("relation", "Side", 60), ("province", "Province", 110),
            ("units", "Units", 220), ("conf", "Conf.", 50),
        ):
            self.detect_tree.heading(column, text=label)
            self.detect_tree.column(column, width=width, anchor="w")
        self.detect_tree.pack(fill="both", expand=True, padx=6, pady=6)
        self.detect_tree.bind("<Double-1>", self._edit_detection)

        shared_card = widgets.Card(right, "Shared campaign intelligence (all sources)")
        shared_card.pack(fill="x", pady=(6, 0))
        self.shared_intel_text = widgets.text_block(shared_card, height=5)
        widgets.set_text(self.shared_intel_text, "No shared intelligence yet.")
        self.shared_intel_text.configure(state="disabled")

        self.completeness_label = tk.Label(
            parent, text="Intelligence coverage: not collected yet.",
            bg=widgets.BG, fg=widgets.FG_DIM, anchor="w", font=("Segoe UI", 9))
        self.completeness_label.pack(fill="x", pady=(0, 2))

        self.status_label = tk.Label(parent, text="Ready. Nothing is sent anywhere: all models run locally.",
                                     bg=widgets.BG, fg=widgets.FG_DIM, anchor="w",
                                     font=("Segoe UI", 9))
        self.status_label.pack(fill="x", pady=4)

    def _refresh_windows(self):
        try:
            self.windows = capture.list_windows()
        except (RuntimeError, OSError):
            self.windows = []
        labels = [w.label() for w in self.windows]
        self.window_box.configure(values=labels)
        center = getattr(self, "intel_center", None)
        if center is not None and hasattr(center, "window_box"):
            center.windows = self.windows
            center.window_box.configure(values=labels)
        if self.selected_window is not None:
            self._sync_window_choice(self.selected_window)
        elif self.windows and not self.window_var.get():
            self._sync_window_choice(self.windows[0])

    def _sync_window_choice(self, window):
        """Use one selected game window in both interfaces."""
        self.selected_window = window
        label = window.label()
        labels = [w.label() for w in self.windows]
        try:
            self.window_box.configure(values=labels)
        except tk.TclError:
            pass
        center = getattr(self, "intel_center", None)
        if center is not None and hasattr(center, "window_box"):
            try:
                center.windows = self.windows
                center.window_box.configure(values=labels)
            except tk.TclError:
                pass
        try:
            self.window_var.set(label)
            if label in labels:
                self.window_box.current(labels.index(label))
                self.window_var.set(label)
        except tk.TclError:
            pass
        if center is not None and hasattr(center, "window_box"):
            try:
                center.window_var.set(label)
                if label in labels:
                    center.window_box.current(labels.index(label))
                    center.window_var.set(label)
            except tk.TclError:
                pass
        if (self.capture_source is not None
                and getattr(self.capture_source, "handle", None) != getattr(window, "handle", None)):
            self.capture_source = None
        engine = getattr(self, "recon_engine", None)
        if engine is not None and not engine.running:
            engine.window = self.capture_source or window

    def _on_window_selected(self, _event=None):
        index = self.window_box.current()
        if 0 <= index < len(self.windows):
            self._sync_window_choice(self.windows[index])

    # ------------------------------------------------------- visual check tab

    def _build_visual(self, parent):
        """Show the screen and what the app read from each part of it.

        Nine tiles. Click one to read it again with OCR, or send only that tile to
        the vision model. This is how you check a doubtful detection.
        """
        top = tk.Frame(parent, bg=widgets.BG)
        top.pack(fill="x", pady=4)
        tk.Label(top, text="Click a tile to check that part of the screen",
                 bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        ttk.Button(top, text="Read tile text", command=self._read_tile).pack(side="right")
        ttk.Button(top, text="Analyse this tile", style="Accent.TButton",
                   command=self._analyse_tile).pack(side="right", padx=6)

        body = tk.Frame(parent, bg=widgets.BG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        self.visual_canvas = tk.Canvas(body, bg=widgets.BG_CARD, highlightthickness=1,
                                       highlightbackground="#2c3846")
        self.visual_canvas.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.visual_canvas.bind("<Button-1>", self._click_tile)
        self.visual_canvas.bind("<Configure>", lambda e: self._draw_visual())

        side = tk.Frame(body, bg=widgets.BG)
        side.grid(row=0, column=1, sticky="nsew")
        self.visual_status = tk.Label(side, text="No capture yet.", bg=widgets.BG,
                                      fg=widgets.FG_DIM, anchor="w", justify="left",
                                      wraplength=380, font=("Segoe UI", 9))
        self.visual_status.pack(fill="x")
        tile_card = widgets.Card(side, "Text read in this tile")
        tile_card.pack(fill="both", expand=True, pady=6)
        self.visual_text_box = widgets.text_block(tile_card, height=8)
        self.visual_text_box.insert("1.0", "Select a tile on the left.")
        self.visual_text_box.configure(state="disabled")
        det_card = widgets.Card(side, "What the model detected (all tiles)")
        det_card.pack(fill="both", expand=True)
        self.visual_det_text = widgets.text_block(det_card, height=6)
        self.visual_det_text.insert("1.0", "Nothing yet.")
        self.visual_det_text.configure(state="disabled")

    def _draw_visual(self):
        canvas = getattr(self, "visual_canvas", None)
        if canvas is None:
            return
        canvas.delete("all")
        if self.preview_image is None:
            canvas.create_text(20, 20, anchor="nw", fill=widgets.FG_DIM,
                               text="No capture yet. Press Analyze screen.")
            return
        width = max(200, canvas.winfo_width())
        height = max(140, canvas.winfo_height())
        image = self.preview_image
        ratio = min(width / image.width, height / image.height)
        shown = image.resize((max(1, int(image.width * ratio)), max(1, int(image.height * ratio))),
                             Image.LANCZOS)
        self.visual_photo = ImageTk.PhotoImage(shown)
        offset_x = (width - shown.width) // 2
        offset_y = (height - shown.height) // 2
        canvas.create_image(offset_x, offset_y, anchor="nw", image=self.visual_photo)
        self._visual_rect = (offset_x, offset_y, shown.width, shown.height)
        for index in range(9):
            row, col = divmod(index, 3)
            x0 = offset_x + shown.width * col / 3
            y0 = offset_y + shown.height * row / 3
            x1 = offset_x + shown.width * (col + 1) / 3
            y1 = offset_y + shown.height * (row + 1) / 3
            selected = self.visual_tile == index
            canvas.create_rectangle(x0, y0, x1, y1,
                                    outline=widgets.ACCENT if selected else "#3a4a5c",
                                    width=2 if selected else 1)
            canvas.create_text(x0 + 6, y0 + 6, anchor="nw", fill="#8fa2b5",
                               font=("Segoe UI", 8), text=str(index + 1))

    def _click_tile(self, event):
        rect = getattr(self, "_visual_rect", None)
        if not rect or not self.preview_image:
            return
        offset_x, offset_y, width, height = rect
        if not (offset_x <= event.x <= offset_x + width and offset_y <= event.y <= offset_y + height):
            return
        col = int((event.x - offset_x) / width * 3)
        row = int((event.y - offset_y) / height * 3)
        self.visual_tile = min(8, row * 3 + col)
        self._draw_visual()
        self._read_tile()

    def _tile_box(self) -> tuple[int, int, int, int] | None:
        if self.preview_image is None or self.visual_tile is None:
            return None
        row, col = divmod(self.visual_tile, 3)
        width, height = self.preview_image.size
        return (int(width * col / 3), int(height * row / 3),
                int(width * (col + 1) / 3), int(height * (row + 1) / 3))

    def _read_tile(self):
        box = self._tile_box()
        if box is None or self.preview_image is None:
            self._set_visual_status("Select a tile first.")
            return
        crop = self.preview_image.crop(box)
        result = ocr.read(crop, self.settings.tesseract_cmd)
        text = result.text.strip() or "(no text recognised in this tile)"
        if not result.ok and result.error:
            text += f"\nOCR problem: {result.error}"
        widgets.set_text(self.visual_text_box, text)
        self.visual_text_box.configure(state="disabled")
        self._set_visual_status(
            f"Tile {self.visual_tile + 1}: {box[2] - box[0]}x{box[3] - box[1]} pixels, "
            f"{len(result.text)} characters read.")

    def _analyse_tile(self):
        box = self._tile_box()
        if box is None:
            self._set_visual_status("Select a tile first.")
            return
        if not self.selected_window:
            self._set_visual_status("Select the game window on the Dashboard first.")
            return
        self._set_visual_status(f"Sending tile {self.visual_tile + 1} to the vision model...")
        self.notebook.select(0)
        self.analyze_screen(reason="tile", force=True, focus_box=box)

    def _set_visual_status(self, text: str):
        if hasattr(self, "visual_status"):
            self.visual_status.configure(text=text)

    def _render_visual_detections(self):
        if not hasattr(self, "visual_det_text"):
            return
        armies = len(self.last_result.get("armies", []))
        provinces = len(self.last_result.get("provinces", []))
        self._set_visual_status(
            f"Last capture: {armies} armies, {provinces} provinces read. "
            "Click a tile to check what was read there, or analyse just that tile.")
        lines = []
        for army in self.last_result.get("armies", []):
            units = ", ".join(f"{u['type']} x{u['count']}" for u in army.get("units", []))
            lines.append(f"{army.get('owner')} ({army.get('relation')}) at "
                         f"{army.get('province') or 'unknown'}: {units}")
        for province in self.last_result.get("provinces", []):
            lines.append(f"{province.get('name')}: {province.get('relation')}, "
                         f"morale {province.get('morale')}, terrain {province.get('terrain')}")
        widgets.set_text(self.visual_det_text, "\n".join(lines) or "Nothing detected yet.")
        self.visual_det_text.configure(state="disabled")
        self._draw_visual()

    # ------------------------------------------------------------- intel tab

    def _build_intel(self, parent):
        top = tk.Frame(parent, bg=widgets.BG)
        top.pack(fill="x", pady=4)
        self.intel_summary = tk.Label(top, text="No briefing yet.", bg=widgets.BG, fg=widgets.FG,
                                      font=("Segoe UI Semibold", 11), anchor="w")
        self.intel_summary.pack(side="left")
        ttk.Button(top, text="Re-analyse", command=self.analyze_screen).pack(side="right")
        ttk.Button(top, text="Copy briefing", command=self._copy_briefing).pack(side="right", padx=6)

        self.intel_scroll = widgets.ScrollFrame(parent)
        self.intel_scroll.pack(fill="both", expand=True)

        ask = tk.Frame(parent, bg=widgets.BG)
        ask.pack(fill="x", pady=(6, 2))
        self.question_var = tk.StringVar(value="What is my best strategic move right now?")
        entry = ttk.Combobox(ask, textvariable=self.question_var, width=62, values=[
            "What is my best strategic move right now?",
            "Can this army win?",
            "Where is my weakest border?",
            "What should I produce next?",
            "Which enemy formation is the biggest threat?",
            "What changed since my last analysis?",
        ])
        entry.pack(side="left", padx=(0, 6))
        self.ask_entry = entry
        ttk.Button(ask, text="Ask", style="Accent.TButton", command=self.ask_question).pack(side="left")
        self.answer_label = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.BLUE, anchor="w",
                                     justify="left", wraplength=1120, font=("Segoe UI", 9))
        self.answer_label.pack(fill="x", pady=(4, 0))

    def _copy_briefing(self):
        lines = []
        for rec in self.recommendations:
            lines.append(f"[{rec['priority']}] {rec['title']}\n  Evidence: {rec['evidence']}\n"
                         f"  Action: {rec['action']}\n  Risk: {rec['risk']}\n  Confidence: {rec['confidence']}")
        self.clipboard_clear()
        self.clipboard_append("\n\n".join(lines) or "No briefing.")
        self.status_label.configure(text="Briefing copied to the clipboard.")

    def _render_recommendations(self):
        for child in self.intel_scroll.inner.winfo_children():
            child.destroy()
        if not self.recommendations:
            tk.Label(self.intel_scroll.inner, text="No recommendations. Analyse a screenshot first.",
                     bg=widgets.BG, fg=widgets.FG_DIM).pack(anchor="w", padx=6, pady=10)
            self.intel_summary.configure(text="No briefing yet.")
            return
        self.intel_summary.configure(
            text=f"{len(self.recommendations)} findings - top: {self.recommendations[0]['title']}")
        for rec in self.recommendations:
            colour = widgets.PRIORITY_COLOURS.get(rec["priority"], widgets.ACCENT)
            card = tk.Frame(self.intel_scroll.inner, bg=widgets.BG_CARD, highlightthickness=1,
                            highlightbackground="#2c3846")
            card.pack(fill="x", padx=2, pady=4)
            head = tk.Frame(card, bg=widgets.BG_CARD)
            head.pack(fill="x", padx=10, pady=(8, 2))
            tk.Label(head, text=rec["priority"].upper(), bg=widgets.BG_CARD, fg=colour,
                     font=("Segoe UI Semibold", 9)).pack(side="left")
            tk.Label(head, text=f"  {rec['category']}", bg=widgets.BG_CARD, fg=widgets.FG_DIM,
                     font=("Segoe UI", 9)).pack(side="left")
            tk.Label(head, text=f"Confidence: {rec['confidence']}", bg=widgets.BG_CARD,
                     fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="right")
            tk.Label(card, text=rec["title"], bg=widgets.BG_CARD, fg=widgets.FG,
                     font=("Segoe UI Semibold", 11), anchor="w", justify="left",
                     wraplength=1080).pack(fill="x", padx=10)
            if rec.get("command_note"):
                tk.Label(card, text=rec["command_note"], bg=widgets.BG_CARD, fg=widgets.ACCENT,
                         font=("Segoe UI Semibold", 8), anchor="w").pack(
                    fill="x", padx=10, pady=(0, 2))
            for label, value in (
                ("Observation", rec["evidence"]),
                ("Recommendation", rec["action"]),
                ("Expected benefit", rec.get("benefit", "")),
                ("Risks and uncertainty", rec.get("risk", "")),
            ):
                if not value:
                    continue
                row = tk.Frame(card, bg=widgets.BG_CARD)
                row.pack(fill="x", padx=10, pady=(3, 0))
                tk.Label(row, text=f"{label}: ", bg=widgets.BG_CARD, fg=widgets.ACCENT,
                         font=("Segoe UI Semibold", 9), anchor="nw").pack(side="left", anchor="n")
                tk.Label(row, text=value, bg=widgets.BG_CARD, fg=widgets.FG, font=("Segoe UI", 9),
                         anchor="w", justify="left", wraplength=980).pack(side="left", anchor="w")
            stats = rec.get("stats") or {}
            if stats.get("win_rate_pct") is not None:
                sim = stats.get("sim", {})
                tk.Label(card, text=(
                    f"Simulation: win {stats['win_rate_pct']:.0f}% of {sim.get('runs', 0)} runs, "
                    f"median {sim.get('rounds_median', '?')} rounds, your remaining hitpoints "
                    f"{sim.get('attacker_hp_pct_p10', 0):.0f}-{sim.get('attacker_hp_pct_p90', 0):.0f}%"
                ), bg=widgets.BG_CARD, fg=widgets.BLUE, font=("Segoe UI", 8), anchor="w").pack(
                    fill="x", padx=10, pady=(4, 0))
            tk.Frame(card, bg=widgets.BG_CARD, height=8).pack(fill="x")

    # ------------------------------------------------------------ combat tab

    def _build_combat(self, parent):
        controls = tk.Frame(parent, bg=widgets.BG)
        controls.pack(fill="x", pady=(4, 6))
        tk.Label(controls, text="Doctrine:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.doctrine_var = tk.StringVar(value=self.settings.doctrine)
        combo = ttk.Combobox(controls, textvariable=self.doctrine_var, values=DOCTRINES,
                             width=12, state="readonly")
        combo.pack(side="left", padx=6)
        combo.bind("<<ComboboxSelected>>", lambda e: self._sync_doctrine_to_combat())

        self.terrain_attack_var = tk.StringVar(value="plains")
        self.terrain_defence_var = tk.StringVar(value="plains")
        for label, var, field in (
            ("My terrain:", self.terrain_attack_var, "attack"),
            ("Enemy terrain:", self.terrain_defence_var, "defence"),
        ):
            tk.Label(controls, text=label, bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left", padx=(8, 0))
            box = ttk.Combobox(controls, textvariable=var, values=list(rules.TERRAINS),
                               width=12, state="readonly")
            box.pack(side="left", padx=4)
            box.bind("<<ComboboxSelected>>", lambda e, v=var, f=field: self._set_terrain(v, f))

        self.home_defence_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(controls, text="Enemy in core province (+15%)",
                        variable=self.home_defence_var).pack(side="left", padx=8)
        tk.Label(controls, text="Forts reduction %:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.protection_var = tk.StringVar(value="0")
        ttk.Entry(controls, textvariable=self.protection_var, width=5).pack(side="left", padx=4)

        panes = tk.Frame(parent, bg=widgets.BG)
        panes.pack(fill="both", expand=True)
        panes.columnconfigure(0, weight=1)
        panes.columnconfigure(1, weight=1)
        panes.rowconfigure(0, weight=1)
        self._build_side(panes, "mine", "My army (attacker)", 0)
        self._build_side(panes, "enemy", "Enemy army (defender)", 1)

        actions = tk.Frame(parent, bg=widgets.BG)
        actions.pack(fill="x", pady=6)
        ttk.Button(actions, text="Run battle", style="Accent.TButton",
                   command=self.run_battle).pack(side="left")
        self.sim_runs_var = tk.StringVar(value="200")
        tk.Label(actions, text="simulation runs:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left", padx=(10, 4))
        ttk.Entry(actions, textvariable=self.sim_runs_var, width=6).pack(side="left")

        self.combat_output = widgets.text_block(parent, height=12, bg=widgets.BG)
        self._add_combat_row("mine")
        self._add_combat_row("enemy")

    def _set_terrain(self, var, field):
        if field == "attack":
            self.terrain_attack_var.set(var.get())
        else:
            self.terrain_defence_var.set(var.get())

    def _build_side(self, parent, side: str, title: str, column: int):
        card = widgets.Card(parent, title)
        card.grid(row=0, column=column, sticky="nsew", padx=4)
        rows = tk.Frame(card, bg=widgets.BG_CARD)
        rows.pack(fill="both", expand=True, padx=6, pady=6)
        self.combat_rows[side + "_frame"] = rows
        ttk.Button(card, text="+ Add unit", command=lambda: self._add_combat_row(side)).pack(
            anchor="w", padx=6, pady=(0, 6))

    def _add_combat_row(self, side: str):
        frame = self.combat_rows.get(side + "_frame")
        if frame is None:
            return
        names = sorted({u["generic_name"] for u in self.units}) or ["(no data)"]
        default_unit = "Infantry" if "Infantry" in names else names[0]
        row = tk.Frame(frame, bg=widgets.BG_CARD)
        row.pack(fill="x", pady=2)
        unit_var = tk.StringVar(value=default_unit)
        level_var = tk.StringVar(value="1")
        count_var = tk.StringVar(value="10")
        hp_var = tk.StringVar(value="100")
        unit_box = ttk.Combobox(row, textvariable=unit_var, values=names, width=20, state="readonly")
        unit_box.pack(side="left")
        level_box = ttk.Combobox(row, textvariable=level_var, width=4, state="readonly")
        level_box.pack(side="left", padx=3)
        tk.Label(row, text="x", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(side="left")
        ttk.Entry(row, textvariable=count_var, width=6).pack(side="left", padx=3)
        tk.Label(row, text="HP%", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(side="left")
        ttk.Entry(row, textvariable=hp_var, width=5).pack(side="left", padx=3)
        entry = {"frame": row, "unit": unit_var, "level": level_var, "count": count_var, "hp": hp_var}
        tk.Button(row, text="x", command=lambda: self._remove_row(side, entry), bg=widgets.BG_ALT,
                  fg=widgets.FG_DIM, bd=0, font=("Segoe UI", 8), padx=5).pack(side="left", padx=2)
        self.combat_rows[side].append(entry)

        def update_levels(_event=None):
            levels = [str(u["level"]) for u in self.units if u["generic_name"] == unit_var.get()]
            level_box.configure(values=sorted(set(levels)) or ["1"])
            if level_var.get() not in (levels or ["1"]):
                level_var.set(sorted(levels)[0] if levels else "1")

        unit_box.bind("<<ComboboxSelected>>", update_levels)
        entry["update_levels"] = update_levels
        update_levels()

    def _remove_row(self, side: str, entry: dict):
        entry["frame"].destroy()
        self.combat_rows[side].remove(entry)

    def load_army_into_combat(self, record_id: int, side: str = "mine") -> dict:
        """Copy a remembered army's verified unit table into the Combat Calculator."""
        if side not in ("mine", "enemy"):
            raise ValueError("side must be 'mine' or 'enemy'")
        record = military.get_army(int(record_id))
        if not record:
            raise ValueError("Army record not found.")
        entries = record.get("unit_types") or []
        if not entries:
            raise ValueError("This army has no visible composition yet.")
        index = analysis.unit_index(self.units)
        mapped = []
        skipped = []
        for unit_entry in entries:
            name = str(unit_entry.get("type") or "").strip()
            count = int(float(unit_entry.get("count") or 0))
            level = unit_entry.get("level")
            if not name or count <= 0:
                skipped.append(name or "unknown unit")
                continue
            key = re.sub(r"[^a-z0-9]+", "", name.casefold())
            candidates = [u for u in self.units
                          if re.sub(r"[^a-z0-9]+", "", str(u.get("generic_name") or "").casefold()) == key
                          or re.sub(r"[^a-z0-9]+", "", str(u.get("unit_name") or "").casefold()) == key]
            if not candidates:
                found = analysis.find_unit(name, self.units, index)
                if found is not None:
                    candidates = [u for u in self.units
                                  if u.get("generic_name") == found.get("generic_name")]
            if not candidates:
                skipped.append(name)
                continue
            if level is not None:
                exact = [u for u in candidates if int(u.get("level") or 0) == int(level)]
                chosen = exact[0] if exact else candidates[0]
                if not exact:
                    skipped.append(f"{name} L{level} (used L{chosen.get('level')})")
            else:
                chosen = sorted(candidates, key=lambda u: int(u.get("level") or 0))[0]
                skipped.append(f"{name} (level not visible; used L{chosen.get('level')})")
            mapped.append((chosen, count))
        if not mapped:
            raise ValueError("None of this army's units match the local unit table.")
        hp_pct = record.get("health_percent")
        if hp_pct is None and record.get("health_current") is not None and record.get("health_max"):
            hp_pct = round(100.0 * float(record["health_current"]) / float(record["health_max"]), 1)
        hp_pct = 100.0 if hp_pct is None else max(0.1, min(100.0, float(hp_pct)))
        for entry in list(self.combat_rows[side]):
            entry["frame"].destroy()
        self.combat_rows[side].clear()
        for unit, count in mapped:
            self._add_combat_row(side)
            entry = self.combat_rows[side][-1]
            entry["unit"].set(unit.get("generic_name"))
            update = entry.get("update_levels")
            if callable(update):
                update()
            entry["level"].set(str(unit.get("level")))
            entry["count"].set(str(count))
            entry["hp"].set(f"{hp_pct:g}")
        terrain = record.get("terrain")
        if terrain in rules.TERRAINS:
            if side == "mine":
                self.terrain_attack_var.set(terrain)
            else:
                self.terrain_defence_var.set(terrain)
        title = record.get("display_name") or f"record #{record_id}"
        note = (f"Loaded {title} into the Combat Calculator ({side}) from army memory: "
                f"{len(mapped)} unit row(s).")
        if skipped:
            note += " Notes: " + "; ".join(skipped[:4]) + "."
        self._write_combat(note)
        try:
            self.notebook.select(self._tab_titles.index("Combat Calculator"))
        except (tk.TclError, ValueError):
            pass
        return {"loaded": len(mapped), "skipped": skipped, "record_id": int(record_id)}

    def _sync_doctrine_to_combat(self):
        var = getattr(self, "doctrine_var", None)
        if var is not None:
            var.set(self.settings.doctrine if self.settings.doctrine in DOCTRINES else "Allies")

    def _stacks_from_rows(self, side: str, terrain_key: str) -> list:
        stacks = []
        doctrine = self.doctrine_var.get() if hasattr(self, "doctrine_var") else self.settings.doctrine
        index = analysis.unit_index(self.units)
        for entry in self.combat_rows[side]:
            unit = next(
                (u for u in self.units
                 if u["generic_name"] == entry["unit"].get() and str(u["level"]) == entry["level"].get()),
                None,
            )
            if unit is None:
                unit = analysis.find_unit(entry["unit"].get(), self.units, index)
            if unit is None:
                continue
            tuned = rules.apply_doctrine(unit, doctrine, self.modifiers)
            try:
                count = int(float(entry["count"].get()))
                hp = float(entry["hp"].get())
            except ValueError:
                continue
            if count <= 0:
                continue
            stacks.append(combat.render_stack(tuned, tuned["level"], count, hp, terrain_key))
        return stacks

    def run_battle(self):
        attacker = self._stacks_from_rows("mine", self.terrain_attack_var.get())
        defender = self._stacks_from_rows("enemy", self.terrain_defence_var.get())
        if not attacker or not defender:
            self._write_combat("Add at least one unit on each side.")
            return
        try:
            protection = float(self.protection_var.get() or 0)
            runs = int(float(self.sim_runs_var.get() or 200))
        except ValueError:
            self._write_combat("Protection and runs must be numbers.")
            return
        home = self.home_defence_var.get()
        single = combat.simulate_battle(
            attacker, defender,
            terrain_attack=self.terrain_attack_var.get(),
            terrain_defence=self.terrain_defence_var.get(),
            defender_home=home,
            defender_reduction_pct=protection,
        )
        sim = combat.monte_carlo(
            attacker, defender, runs=runs,
            terrain_attack=self.terrain_attack_var.get(),
            terrain_defence=self.terrain_defence_var.get(),
            defender_home=home,
            defender_reduction_pct=protection,
        )
        lines = [
            "CALL OF WAR COMBAT CALCULATION",
            "",
            "Rules used (all cited):",
            "  - damage potential = base damage x count x terrain strength x home defence x efficiency",
            "  - only the 10 strongest values per armour class count (efficiency = top10 / all)",
            "  - efficiency from hitpoints = 20% + 80% x remaining hitpoint fraction",
            "  - each round rolls a random factor between -20% and +20%",
            "  - received damage is split by the receiver's armour class composition",
            "  - a unit type can only lose units at or below 50% of its hitpoints",
            "  - one round is 30 minutes of game time",
            "  Source: wiki.callofwar.com/wiki/COMBAT (verified 2026-12-13);"
            " unit values from the MIT-licensed cow-calc dataset.",
            "",
            f"Doctrine: {self.doctrine_var.get()}"
            + ("  (doctrine bonuses are estimated - the wiki publishes them as images)"
               if self.doctrine_var.get() != "Allies" else "  (baseline values)"),
            f"My terrain: {self.terrain_attack_var.get()}   Enemy terrain: {self.terrain_defence_var.get()}"
            f"   Enemy home defence: {'yes' if home else 'no'}   Forts reduction: {protection:g}%",
            "",
            "Expected single battle (average roll):",
            f"  outcome: {single['outcome']}",
            f"  rounds (30 min each): {single['rounds']}",
            f"  my hitpoints left: {single['attacker_hp_remaining_pct']:.1f}%   "
            f"enemy hitpoints left: {single['defender_hp_remaining_pct']:.1f}%",
            f"  my surviving units: {single['attacker_survivors']}   enemy surviving units: {single['defender_survivors']}",
            "",
            f"Random-factor simulation over {sim['runs']} battles:",
            f"  you win {sim['win_rate_pct']:.0f}%   you lose {sim['loss_rate_pct']:.0f}%   "
            f"unresolved {sim['inconclusive_pct']:.0f}%",
            f"  median length: {sim['rounds_median']} rounds",
            f"  your hitpoints when you win: {sim['attacker_hp_pct_p10']:.0f}% to {sim['attacker_hp_pct_p90']:.0f}%",
            "",
            "First rounds in detail:",
        ]
        for round_data in single["detail"][:6]:
            lines.append(
                f"  round {round_data['round']}: your potential "
                + ", ".join(f"{k} {v:.1f}" for k, v in round_data["attacker_potential"].items() if v > 0)
                + " | enemy potential "
                + ", ".join(f"{k} {v:.1f}" for k, v in round_data["defender_potential"].items() if v > 0)
            )
            if round_data["defender_destroyed"]:
                lines.append("    enemy loses " + ", ".join(f"{u} x{c}" for u, c in round_data["defender_destroyed"]))
            if round_data["attacker_destroyed"]:
                lines.append("    you lose " + ", ".join(f"{u} x{c}" for u, c in round_data["attacker_destroyed"]))
        if not self.units:
            lines.append("")
            lines.append("No unit data for this game. Enter the values from the in-game unit panel.")
        self._write_combat("\n".join(lines))

    def _write_combat(self, text: str):
        widgets.set_text(self.combat_output, text)

    # ----------------------------------------------------------- economy tab

    def _build_economy(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", pady=4)
        tk.Label(bar, text="Resources from the last capture (edit if OCR missed them):",
                 bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        ttk.Button(bar, text="Apply and re-analyse", command=self._apply_manual_resources).pack(side="right")
        grid = tk.Frame(parent, bg=widgets.BG)
        grid.pack(fill="x", pady=6)
        self.resource_vars = {}
        for index, key in enumerate(("food", "goods", "metal", "oil", "rare", "money", "manpower")):
            tk.Label(grid, text=key.capitalize(), bg=widgets.BG, fg=widgets.FG).grid(
                row=index // 4, column=(index % 4) * 2, sticky="e", padx=(8, 4), pady=3)
            var = tk.StringVar()
            ttk.Entry(grid, textvariable=var, width=12).grid(
                row=index // 4, column=(index % 4) * 2 + 1, sticky="w")
            self.resource_vars[key] = var
        self.economy_text = widgets.text_block(parent, height=18, bg=widgets.BG)
        self._write_economy("Analyse a screenshot to read resources, production and the enemy composition.")

    def _write_economy(self, text: str):
        widgets.set_text(self.economy_text, text)

    def _apply_manual_resources(self):
        for key, var in self.resource_vars.items():
            raw = var.get().strip()
            if not raw:
                self.manual_resources.pop(key, None)
                continue
            try:
                self.manual_resources[key] = float(raw.replace(",", ""))
            except ValueError:
                continue
        if self.last_result:
            self.last_result["resources"] = {**self.last_result.get("resources", {}), **self.manual_resources}
            self._recompute("resources corrected by hand")
        else:
            self.status_label.configure(text="Resources stored. Analyse a screenshot to use them.")

    # --------------------------------------------------------- diplomacy tab

    def _build_diplomacy(self, parent):
        top = tk.Frame(parent, bg=widgets.BG)
        top.pack(fill="x", pady=4)
        tk.Label(top, text="Diplomatic relations seen in the last capture", bg=widgets.BG,
                 fg=widgets.FG_DIM).pack(side="left")
        ttk.Button(top, text="Refresh", command=self._refresh_diplomacy).pack(side="right")
        columns = ("nation", "relation", "confidence")
        self.diplo_tree = ttk.Treeview(parent, columns=columns, show="headings", height=8)
        for column, label, width in (("nation", "Nation", 200), ("relation", "Relation", 140),
                                     ("confidence", "Confidence", 90)):
            self.diplo_tree.heading(column, text=label)
            self.diplo_tree.column(column, width=width, anchor="w")
        self.diplo_tree.pack(fill="x", pady=4)
        self.diplo_text = widgets.text_block(parent, height=16, bg=widgets.BG)
        self._diplo_text = self.diplo_text

    def _refresh_diplomacy(self):
        for item in self.diplo_tree.get_children():
            self.diplo_tree.delete(item)
        relations = self.last_result.get("diplomacy", []) if self.last_result else []
        for entry in relations:
            self.diplo_tree.insert("", "end", values=(
                entry.get("nation"), entry.get("relation"), f"{entry.get('confidence', 0):.2f}"))
        lines = []
        for rec in [r for r in self.recommendations if r["category"] == "Diplomacy"]:
            lines.append(f"[{rec['priority']}] {rec['title']}\n  Evidence: {rec['evidence']}\n"
                         f"  Action: {rec['action']}\n  Risk: {rec['risk']}\n  Confidence: {rec['confidence']}\n")
        if not relations:
            lines.append("No diplomatic information in the last capture. Open the diplomacy screen "
                         "in the game and analyse again.")
        lines.append("")
        try:
            lines.extend(command.diplomacy_lines(self.campaign_id))
        except Exception:                     # noqa: BLE001
            pass
        widgets.set_text(self.diplo_text, "\n".join(lines) or "No diplomatic findings.")

    # ----------------------------------------------------------- history tab

    def _build_history(self, parent):
        toolbar = tk.Frame(parent, bg=widgets.BG)
        toolbar.pack(fill="x", pady=4)
        tk.Label(toolbar, text="Campaign:", bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.history_campaign_var = tk.StringVar()
        self.history_campaign_box = ttk.Combobox(toolbar, textvariable=self.history_campaign_var,
                                                 width=40, state="readonly")
        self.history_campaign_box.pack(side="left", padx=6)
        ttk.Button(toolbar, text="Load", command=self._load_selected_campaign).pack(side="left")
        ttk.Button(toolbar, text="Refresh", command=self._refresh_history).pack(side="left", padx=6)
        self.history_campaign_box.bind("<<ComboboxSelected>>", lambda e: self._refresh_history())

        panes = tk.Frame(parent, bg=widgets.BG)
        panes.pack(fill="both", expand=True)
        panes.rowconfigure(0, weight=1)
        panes.rowconfigure(1, weight=1)
        panes.columnconfigure(0, weight=1)
        panes.columnconfigure(1, weight=1)

        intel_card = widgets.Card(panes, "Intelligence memory (fresh and old)")
        intel_card.grid(row=0, column=0, sticky="nsew", padx=(0, 4), pady=4)
        self.intel_tree = ttk.Treeview(
            intel_card,
            columns=("last", "kind", "label", "owner", "qty", "province", "state"),
            show="headings", height=8)
        for column, label, width in (
            ("last", "Last seen", 110), ("kind", "Kind", 60), ("label", "Label", 120),
            ("owner", "Owner", 90), ("qty", "Qty", 45), ("province", "Province", 100),
            ("state", "State", 70),
        ):
            self.intel_tree.heading(column, text=label)
            self.intel_tree.column(column, width=width, anchor="w")
        self.intel_tree.pack(fill="both", expand=True, padx=6, pady=6)

        rec_card = widgets.Card(panes, "Recommendations and outcomes")
        rec_card.grid(row=0, column=1, sticky="nsew", padx=(4, 0), pady=4)
        self.rec_tree = ttk.Treeview(
            rec_card, columns=("when", "priority", "title", "outcome"), show="headings", height=8)
        for column, label, width in (
            ("when", "Time", 100), ("priority", "Priority", 70),
            ("title", "Recommendation", 320), ("outcome", "Outcome", 90),
        ):
            self.rec_tree.heading(column, text=label)
            self.rec_tree.column(column, width=width, anchor="w")
        self.rec_tree.pack(fill="both", expand=True, padx=6, pady=6)
        outcome_bar = tk.Frame(rec_card, bg=widgets.BG_CARD)
        outcome_bar.pack(fill="x", padx=6, pady=(0, 6))
        for label in ("Success", "Partial", "Failed", "Unknown"):
            tk.Button(outcome_bar, text=f"Mark {label}",
                      command=lambda l=label: self._mark_outcome(l),
                      bg=widgets.BG_ALT, fg=widgets.FG, bd=0, font=("Segoe UI", 8),
                      padx=6, pady=3).pack(side="left", padx=(0, 4))

        obs_card = widgets.Card(panes, "Observations, changes and events")
        obs_card.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=0, pady=4)
        self.obs_text = widgets.text_block(obs_card, height=10)
        self._write_obs("No campaign history yet.")

    def _write_obs(self, text: str):
        widgets.set_text(self.obs_text, text)

    def _refresh_campaign_list(self):
        rows = db.campaigns()
        self.campaigns = rows
        labels = [f"#{r['id']}  {r['name']}  ({GAME_LABELS.get(r['game'], r['game'])})" for r in rows]
        if hasattr(self, "history_campaign_box"):
            self.history_campaign_box.configure(values=labels)
            current = next((l for l, r in zip(labels, rows) if r["id"] == self.campaign_id), None)
            if current:
                self.history_campaign_var.set(current)
            try:
                self.campaign_box.configure(values=labels)
                current_index = next((i for i, r in enumerate(rows) if r["id"] == self.campaign_id), None)
                if current_index is not None:
                    self.campaign_box.current(current_index)
            except tk.TclError:
                pass

    def _load_selected_campaign(self):
        index = self.history_campaign_box.current()
        if 0 <= index < len(self.campaigns):
            self.campaign_id = self.campaigns[index]["id"]
            self.settings.active_campaign_id = self.campaign_id
            self.settings.save()
            self._on_campaign_changed()
            self._refresh_history()
            self.status_label.configure(text=f"Loaded campaign #{self.campaign_id}.")

    def _refresh_history(self):
        if not hasattr(self, "intel_tree"):
            return
        for tree in (self.intel_tree, self.rec_tree):
            for item in tree.get_children():
                tree.delete(item)
        for row in db.intel_items(self.campaign_id):
            self.intel_tree.insert("", "end", values=(
                campaign.age_text(row["last_seen"]), row["kind"], row["label"],
                row["owner"] or "-", f"{row['quantity']:.0f}" if row["quantity"] is not None else "-",
                row["province"] or "-", "OLD" if row["stale"] else "current"))
        for rec in db.recommendations(self.campaign_id):
            self.rec_tree.insert("", "end", values=(
                campaign.age_text(rec["created_at"]), rec["priority"], rec["title"],
                rec["outcome"] or "-"))
        lines = []
        for obs in db.observations(self.campaign_id, limit=12):
            payload = json.loads(obs["payload"])
            lines.append(f"{campaign.age_text(obs['observed_at'])}  [{obs['source']}]  "
                         f"{vision.summarise(payload)}")
            if obs["capture_path"]:
                lines.append(f"    image: {obs['capture_path']}")
        for event in db.events(self.campaign_id, limit=12):
            lines.append(f"{campaign.age_text(event['happened_at'])}  event: {event['description']}")
        self._write_obs("\n".join(lines) or "No campaign history yet.")
        self._refresh_diplomacy()
        self._populate_resources()

    def _populate_resources(self):
        resources = self.last_result.get("resources", {}) if self.last_result else {}
        for key, var in getattr(self, "resource_vars", {}).items():
            value = resources.get(key)
            if value is not None and not var.get():
                var.set(f"{value:g}")

    def _mark_outcome(self, label: str):
        selection = self.rec_tree.selection()
        if not selection:
            self.status_label.configure(text="Select a recommendation first.")
            return
        values = self.rec_tree.item(selection[0], "values")
        match = next((r for r in db.recommendations(self.campaign_id) if r["title"] == values[2]), None)
        if match:
            db.set_recommendation_outcome(match["id"], label)
            db.add_event(self.campaign_id, "outcome", f"Recommendation '{match['title']}' marked {label}.")
            self._refresh_history()

    # ----------------------------------------------------------- settings tab

    def _build_settings(self, parent):
        scroll = widgets.ScrollFrame(parent)
        scroll.pack(fill="both", expand=True)
        inner = scroll.inner

        def section(title):
            card = widgets.Card(inner, title)
            card.pack(fill="x", padx=4, pady=5)
            body = tk.Frame(card, bg=widgets.BG_CARD)
            body.pack(fill="x", padx=10, pady=8)
            return body

        general = section("Game and campaign")
        tk.Label(general, text="Game:", bg=widgets.BG_CARD, fg=widgets.FG).grid(row=0, column=0, sticky="w")
        self.game_var = tk.StringVar(value=GAME_LABELS.get(self.settings.game, "Call of War"))
        game_box = ttk.Combobox(general, textvariable=self.game_var,
                                values=list(GAME_LABELS.values()), width=22, state="readonly")
        game_box.grid(row=0, column=1, sticky="w", padx=6, pady=3)
        game_box.bind("<<ComboboxSelected>>", lambda e: self._save_settings(reload=True))
        tk.Label(general, text="Doctrine:", bg=widgets.BG_CARD, fg=widgets.FG).grid(row=0, column=2, sticky="w")
        self.doctrine_setting_var = tk.StringVar(value=self.settings.doctrine)
        ttk.Combobox(general, textvariable=self.doctrine_setting_var, values=DOCTRINES,
                     width=12, state="readonly").grid(row=0, column=3, sticky="w", padx=6)

        tk.Label(general, text="Active campaign:", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=1, column=0, sticky="w")
        self.campaign_setting_var = tk.StringVar()
        self.campaign_box = ttk.Combobox(general, textvariable=self.campaign_setting_var,
                                         width=40, state="readonly")
        self.campaign_box.grid(row=1, column=1, columnspan=2, sticky="w", padx=6, pady=3)
        ttk.Button(general, text="Use", command=self._use_selected_campaign).grid(row=1, column=3, sticky="w")
        ttk.Button(general, text="New campaign", command=self._new_campaign).grid(
            row=1, column=4, sticky="w", padx=6)

        models = section("Local models (Ollama on this PC)")
        tk.Label(models, text="Vision model:", bg=widgets.BG_CARD, fg=widgets.FG).grid(row=0, column=0, sticky="w")
        self.vision_model_var = tk.StringVar(value=self.settings.vision_model)
        self.vision_model_box = ttk.Combobox(models, textvariable=self.vision_model_var, width=32)
        self.vision_model_box.grid(row=0, column=1, sticky="w", padx=6, pady=3)
        tk.Label(models, text="Text model:", bg=widgets.BG_CARD, fg=widgets.FG).grid(row=1, column=0, sticky="w")
        self.text_model_var = tk.StringVar(value=self.settings.text_model)
        self.text_model_box = ttk.Combobox(models, textvariable=self.text_model_var, width=32)
        self.text_model_box.grid(row=1, column=1, sticky="w", padx=6, pady=3)
        ttk.Button(models, text="Detect installed models", command=self._detect_models).grid(
            row=0, column=2, rowspan=2, padx=6)
        self.vision_check = tk.BooleanVar(value=self.settings.vision_enabled)
        ttk.Checkbutton(models, text="Use the vision model", variable=self.vision_check).grid(
            row=2, column=1, sticky="w")
        self.keep_loaded_var = tk.BooleanVar(value=self.settings.keep_model_loaded)
        ttk.Checkbutton(models, text="Keep model in GPU memory between analyses",
                        variable=self.keep_loaded_var).grid(row=3, column=1, sticky="w")
        tk.Label(models, text="Vision context (tokens):", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=2, column=0, sticky="w")
        self.num_ctx_var = tk.StringVar(value=str(self.settings.vision_num_ctx))
        ttk.Entry(models, textvariable=self.num_ctx_var, width=10).grid(
            row=2, column=1, sticky="w", padx=6, pady=3)
        tk.Label(models, text="4096 is enough for one screenshot and fits in 8 GB. Raise it only if you "
                              "see cut-off answers.", bg=widgets.BG_CARD, fg=widgets.FG_DIM,
                 font=("Segoe UI", 8), wraplength=520, justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w")
        ttk.Button(models, text="Release GPU memory now", command=self._unload_models).grid(
            row=3, column=2, padx=6)

        reading = section("Screen reading")
        self.ocr_check = tk.BooleanVar(value=self.settings.ocr_enabled)
        ttk.Checkbutton(reading, text="Use Tesseract OCR", variable=self.ocr_check).grid(
            row=0, column=0, columnspan=2, sticky="w")
        tk.Label(reading, text="Tesseract command:", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=1, column=0, sticky="w")
        self.tesseract_var = tk.StringVar(value=self.settings.tesseract_cmd)
        ttk.Entry(reading, textvariable=self.tesseract_var, width=32).grid(
            row=1, column=1, sticky="w", padx=6, pady=3)
        ttk.Button(reading, text="Test OCR", command=self._test_ocr).grid(row=1, column=2, padx=6)

        workspace = section("Game workspace")
        tk.Label(workspace, text="Browser:", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=0, column=0, sticky="w")
        current_browser = normalize_browser(getattr(self.settings, "workspace_browser",
                                                   DEFAULT_BROWSER))
        detected = detect_installed_browsers()
        browser_ids = [b for b in BROWSER_IDS if detected.get(b)]
        if current_browser not in browser_ids:
            browser_ids.append(current_browser)
        self.workspace_browser_var = tk.StringVar(
            value=BROWSER_LABELS.get(current_browser, current_browser))
        self.workspace_browser_box = ttk.Combobox(
            workspace, textvariable=self.workspace_browser_var,
            values=[BROWSER_LABELS[b] for b in browser_ids], width=20, state="readonly")
        self.workspace_browser_box.grid(row=0, column=1, sticky="w", padx=6, pady=3)
        self.workspace_browser_box.bind("<<ComboboxSelected>>",
                                        lambda e: self._save_workspace_browser())
        ttk.Button(workspace, text="Detect browsers", command=self._refresh_workspace_browsers).grid(
            row=0, column=2, padx=6)
        self.workspace_browsers_detected = tk.Label(
            workspace,
            text="Detected: " + (", ".join(BROWSER_LABELS[b] for b in BROWSER_IDS
                                           if detected.get(b)) or "none found"),
            bg=widgets.BG_CARD, fg=widgets.FG_DIM, font=("Segoe UI", 8), anchor="w")
        self.workspace_browsers_detected.grid(row=1, column=0, columnspan=3, sticky="w")
        tk.Label(workspace,
                 text="Chrome is the default. Edge and Steam stay available. The normal browser "
                      "profile is used, so existing logins stay in place.",
                 bg=widgets.BG_CARD, fg=widgets.FG_DIM, font=("Segoe UI", 8),
                 wraplength=520, justify="left").grid(
            row=2, column=0, columnspan=3, sticky="w")

        monitor = section("Monitoring")
        tk.Label(monitor, text="Interval (seconds):", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=0, column=0, sticky="w")
        self.interval_var = tk.StringVar(value=str(self.settings.monitor_interval_s))
        ttk.Entry(monitor, textvariable=self.interval_var, width=8).grid(row=0, column=1, sticky="w", padx=6)
        tk.Label(monitor, text="Change threshold:", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=1, column=0, sticky="w")
        self.threshold_var = tk.StringVar(value=str(self.settings.change_threshold))
        ttk.Entry(monitor, textvariable=self.threshold_var, width=8).grid(row=1, column=1, sticky="w", padx=6)
        tk.Label(monitor, text="A higher threshold means fewer model calls (0 = analyse every time).",
                 bg=widgets.BG_CARD, fg=widgets.FG_DIM, font=("Segoe UI", 8)).grid(
            row=2, column=0, columnspan=3, sticky="w")

        self.only_changes_var = tk.BooleanVar(value=self.settings.analyse_only_changes)
        ttk.Checkbutton(monitor, text="Monitor: read only the changed part of the screen when it is small",
                        variable=self.only_changes_var).grid(row=3, column=0, columnspan=3, sticky="w")
        tk.Label(monitor, text="Reuse last result within (seconds):", bg=widgets.BG_CARD,
                 fg=widgets.FG).grid(row=4, column=0, sticky="w")
        self.reuse_var = tk.StringVar(value=str(self.settings.reuse_cached_seconds))
        ttk.Entry(monitor, textvariable=self.reuse_var, width=8).grid(row=4, column=1, sticky="w", padx=6)
        tk.Label(monitor, text="Backups kept:", bg=widgets.BG_CARD, fg=widgets.FG).grid(
            row=5, column=0, sticky="w")
        self.backup_var = tk.StringVar(value=str(self.settings.backup_keep))
        ttk.Entry(monitor, textvariable=self.backup_var, width=8).grid(row=5, column=1, sticky="w", padx=6)

        overlay = section("Overlay and data")
        self.topmost_var = tk.BooleanVar(value=self.settings.always_on_top)
        ttk.Checkbutton(overlay, text="Overlay on top of the game", variable=self.topmost_var).grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.raw_json_var = tk.BooleanVar(value=self.settings.show_raw_json)
        ttk.Checkbutton(overlay, text="Show raw model JSON in the evidence panel",
                        variable=self.raw_json_var).grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Button(overlay, text="Open data folder", command=self._open_data_folder).grid(
            row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Button(overlay, text="Reseed game database", command=self._reseed_db).grid(
            row=2, column=1, sticky="w", pady=(6, 0))
        ttk.Button(overlay, text="Export campaign report", command=self._export_report).grid(
            row=2, column=2, sticky="w", pady=(6, 0))

        ttk.Button(inner, text="Save settings", style="Accent.TButton",
                   command=lambda: self._save_settings(reload=False)).pack(anchor="w", padx=6, pady=8)
        self._detect_models(silent=True)

    def _detect_models(self, silent: bool = False):
        try:
            models = self.client.models()
        except OllamaError as exc:
            if not silent:
                messagebox.showerror("Ollama", str(exc))
            return
        vision_models = [m["name"] for m in models if "vision" in m["capabilities"]]
        text_models = [m["name"] for m in models if "completion" in m["capabilities"]]
        self.vision_model_box.configure(values=vision_models)
        self.text_model_box.configure(values=text_models)
        if not silent:
            self.status_label.configure(
                text=f"{len(models)} local models found, {len(vision_models)} with vision.")

    def _workspace_browser_from_var(self) -> str:
        label = self.workspace_browser_var.get() if hasattr(self, "workspace_browser_var") else ""
        return next((browser for browser, name in BROWSER_LABELS.items() if name == label),
                    normalize_browser(getattr(self.settings, "workspace_browser", DEFAULT_BROWSER)))

    def _refresh_workspace_browsers(self):
        """Detect installed browsers again and update the selector."""
        detected = detect_installed_browsers()
        current = self._workspace_browser_from_var()
        browser_ids = [b for b in BROWSER_IDS if detected.get(b)]
        if current not in browser_ids:
            browser_ids.append(current)
        try:
            self.workspace_browser_box.configure(
                values=[BROWSER_LABELS[b] for b in browser_ids])
            self.workspace_browser_var.set(BROWSER_LABELS.get(current, current))
            self.workspace_browsers_detected.configure(
                text="Detected: " + (", ".join(BROWSER_LABELS[b] for b in BROWSER_IDS
                                               if detected.get(b)) or "none found"))
        except (tk.TclError, AttributeError):
            pass
        return detected

    def _save_workspace_browser(self):
        browser = self._workspace_browser_from_var()
        self.settings.workspace_browser = browser
        self.settings.save()
        label = BROWSER_LABELS.get(browser, browser)
        try:
            self.workspace_status_label.configure(text=f"{label} workspace: closed.")
            if hasattr(self, "workspace_sidebar"):
                self.workspace_sidebar.set_browser(label)
            if hasattr(self, "status_label"):
                self.status_label.configure(text=f"Workspace browser set to {label}.")
        except tk.TclError:
            pass

    def _save_settings(self, reload: bool = False):
        game = next((k for k, v in GAME_LABELS.items() if v == self.game_var.get()), self.settings.game)
        if hasattr(self, "workspace_browser_var"):
            self.settings.workspace_browser = self._workspace_browser_from_var()
        self.settings.game = game
        self.settings.doctrine = self.doctrine_setting_var.get()
        self.settings.vision_model = self.vision_model_var.get()
        try:
            self.settings.vision_num_ctx = max(1024, min(32768, int(self.num_ctx_var.get())))
        except (ValueError, AttributeError):
            pass
        self.settings.text_model = self.text_model_var.get()
        self.settings.vision_enabled = bool(self.vision_check.get())
        self.settings.ocr_enabled = bool(self.ocr_check.get())
        self.settings.tesseract_cmd = self.tesseract_var.get().strip() or "tesseract"
        self.settings.keep_model_loaded = bool(self.keep_loaded_var.get())
        try:
            self.settings.monitor_interval_s = max(5, int(self.interval_var.get()))
            self.settings.change_threshold = max(0, int(self.threshold_var.get()))
            self.settings.reuse_cached_seconds = max(5, int(self.reuse_var.get()))
            self.settings.backup_keep = max(1, int(self.backup_var.get()))
        except (ValueError, AttributeError):
            pass
        self.settings.analyse_only_changes = bool(self.only_changes_var.get())
        self.settings.always_on_top = bool(self.topmost_var.get())
        self.settings.show_raw_json = bool(self.raw_json_var.get())
        self.settings.save()
        if self.overlay:
            self.overlay.attributes("-topmost", self.settings.always_on_top)
        if reload:
            self._load_ruleset()
            self.status_label.configure(
                text=f"Game set to {GAME_LABELS[game]}. Ruleset loaded: "
                     f"{self.ruleset['name'] if self.ruleset else 'none'}.")
        else:
            self.status_label.configure(text="Settings saved.")

    def _test_ocr(self):
        if ocr.available(self.tesseract_var.get()):
            version = ocr.configure(self.tesseract_var.get())
            self.status_label.configure(text=f"Tesseract is available: {version}")
        else:
            messagebox.showerror("OCR", "Tesseract was not found. Set the full path to tesseract.exe.")

    def _unload_models(self):
        self.client.unload()
        self.status_label.configure(text="Asked Ollama to release GPU memory.")

    def _open_data_folder(self):
        import os
        os.startfile(self.db_path.parent)  # noqa: S606 - opens the user's own data folder

    def _reseed_db(self):
        if messagebox.askyesno("Reseed", "Reload the game rules from the data files?"):
            db.init_db(reseed=True)
            self._load_ruleset()
            self.status_label.configure(text="Game database reseeded from the local data files.")
            self._refresh_history()

    def _export_report(self):
        path = filedialog.asksaveasfilename(defaultextension=".md",
                                            filetypes=[("Markdown", "*.md"), ("All files", "*.*")])
        if not path:
            return
        campaign_row = next((c for c in db.campaigns() if c["id"] == self.campaign_id), None)
        lines = [f"# War Cabinet report - campaign {campaign_row['name'] if campaign_row else self.campaign_id}",
                 ""]
        for rec in db.recommendations(self.campaign_id, limit=200):
            lines += [f"## [{rec['priority']}] {rec['title']}", rec["evidence"], "",
                      f"**Action:** {rec['action']}", f"**Risk:** {rec['risk']}",
                      f"**Confidence:** {rec['confidence']}",
                      f"**Outcome:** {rec['outcome'] or 'not recorded'}", ""]
        for item in db.intel_items(self.campaign_id):
            lines.append(f"- {item['kind']}: {item['label']} owner {item['owner']} "
                         f"(last seen {item['last_seen']}, {'old' if item['stale'] else 'current'})")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        self.status_label.configure(text=f"Report written to {path}")

    def _use_selected_campaign(self):
        index = self.campaign_box.current()
        if 0 <= index < len(self.campaigns):
            self.campaign_id = self.campaigns[index]["id"]
            self.settings.active_campaign_id = self.campaign_id
            self.settings.save()
            self._on_campaign_changed()
            self._refresh_history()
            self.status_label.configure(text=f"Active campaign: #{self.campaign_id}")

    def _new_campaign(self):
        name = simpledialog.askstring("New campaign", "Campaign name (for example: Europe map 42):")
        if not name:
            return
        self.campaign_id = db.create_campaign(name.strip(), self.settings.game,
                                              doctrine=self.settings.doctrine)
        self.settings.active_campaign_id = self.campaign_id
        self.settings.save()
        self._on_campaign_changed()
        self._refresh_campaign_list()
        self._refresh_history()
        self.status_label.configure(text=f"Created campaign '{name}'.")

    # ------------------------------------------------------------- analysis

    def analyze_screen(self, reason: str = "manual", force: bool = False, focus_box=None):
        if self.busy:
            self.status_label.configure(text="An analysis is already running. Wait for it to finish.")
            return
        if not self.selected_window:
            self._refresh_windows()
        if not self.selected_window:
            messagebox.showinfo("Select a window", "Select the game window first.")
            return
        self.busy = True
        self.analysis_started = time.time()
        self.stage = "capturing"
        self._set_header("0s - capturing")
        self.status_label.configure(text="Capturing the selected window...")
        self._tick_elapsed()
        if self.overlay:
            self.overlay.set_busy(True, "working")
        threading.Thread(target=self._analyze_worker,
                         args=(self.selected_window, reason, force, focus_box),
                         daemon=True).start()

    def _tick_elapsed(self):
        """Show that the app is alive while the model works. The UI never blocks."""
        if not self.busy or self._closing:
            return
        elapsed = time.time() - self.analysis_started
        self._set_header(f"working {elapsed:.0f}s - {self.stage}")
        try:
            if self.winfo_exists():
                self.after(500, self._tick_elapsed)
        except tk.TclError:
            return

    def _analyze_worker(self, window, reason: str, force: bool = False, focus_box=None):
        payload = {"error": "", "reason": reason, "focus": bool(focus_box)}
        try:
            image, method = capture.capture_window(window)
            path = capture.save_capture(image)
            payload.update({"image": str(path), "method": method})
            self.queue.put({"kind": "capture_ready", **payload})
            fingerprint = capture.fingerprint(image)

            # 1. Same picture and a fresh result: answer from cache, no model call.
            if (not force and not focus_box and self.cached_result
                    and capture.should_reuse_cache(self.last_fingerprint, fingerprint,
                                                   self.settings.change_threshold,
                                                   time.time() - self.last_analysis_time,
                                                   self.settings.reuse_cached_seconds)):
                self.last_full_image = image
                self.queue.put({"kind": "reused", "image": str(path), "result": self.cached_result,
                                "method": method})
                return

            # 2. Monitoring: read only the changed part when it is a small part of the screen.
            if (focus_box is None and reason == "monitor" and self.settings.analyse_only_changes
                    and self.last_full_image is not None):
                box = capture.changed_box(self.last_full_image, image)
                if box:
                    area = (box[2] - box[0]) * (box[3] - box[1])
                    if area < 0.6 * image.width * image.height:
                        focus_box = box
                        payload["focus"] = True
                        payload["focus_box"] = box

            reading = image.crop(focus_box) if focus_box else image
            payload["read_size"] = f"{reading.width}x{reading.height}"

            self.stage = "reading text (OCR)"
            self.queue.put({"kind": "status", "text": "Reading text with OCR..."})
            ocr_result = None
            if self.settings.ocr_enabled:
                ocr_result = ocr.read(reading, self.settings.tesseract_cmd)
                payload["ocr"] = {
                    "ok": ocr_result.ok, "error": ocr_result.error,
                    "text": ocr_result.text, "day": ocr_result.day,
                    "percentages": ocr_result.percentages,
                    "resources": ocr_result.resource_candidates,
                }

            result, raw, vision_error = {}, "", ""
            if self.settings.vision_enabled:
                self.stage = "vision model" + (" (changed area)" if focus_box else " (full screen)")
                self.queue.put({"kind": "status",
                                "text": f"Analyse with the local vision model - {self.stage}..."})
                result, raw, vision_error = vision.analyse(
                    self.client, self.settings.vision_model, str(path), self.settings.game,
                    ocr_result.text if ocr_result else "",
                    extra=f"Game: {GAME_LABELS.get(self.settings.game)}. Doctrine: {self.settings.doctrine}.",
                    keep_loaded=self.settings.keep_model_loaded,
                    detail="focus" if focus_box else "full",
                    focus_box=focus_box,
                    num_ctx=self.settings.vision_num_ctx,
                )
            else:
                vision_error = "Vision analysis is switched off in Settings."

            if not result:
                result = {
                    "game": self.settings.game, "screen": "screen (no vision result)", "day":
                        ocr_result.day if ocr_result else None,
                    "resources": ocr_result.resource_candidates if ocr_result else {},
                    "selection": {}, "armies": [], "provinces": [], "diplomacy": [],
                    "visible_enemy_movement": [],
                    "notes": (vision_error or "No vision result.") + " Only OCR text is available.",
                }
            elif focus_box and self.cached_result:
                result = vision.merge(self.cached_result, result)
            result["observed_at"] = db.now_iso()
            payload.update({"result": result, "raw": raw, "vision_error": vision_error,
                            "image": str(path), "fingerprint": fingerprint,
                            "model_stats": dict(self.client.last_stats)})
            self.queue.put({"kind": "analysis", **payload})
        except Exception as exc:                                  # noqa: BLE001
            self.queue.put({"kind": "error", "text": f"Analysis failed: {exc}"})
        finally:
            self.busy = False

    def _drain_queue(self):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            while True:
                message = self.queue.get_nowait()
                kind = message.get("kind")
                if kind == "status":
                    self.status_label.configure(text=message["text"])
                    self._set_header(message["text"])
                elif kind == "capture_ready":
                    self._show_preview(message["image"])
                    self.status_label.configure(text=f"Captured with {message['method']}.")
                elif kind == "analysis":
                    self._apply_analysis(message)
                    if self.overlay:
                        self.overlay.set_busy(False)
                elif kind == "reused":
                    self._show_preview(message["image"])
                    self.last_analysis_time = time.time()
                    self.status_label.configure(
                        text="Screen did not change since the last reading. Showing the cached "
                             "analysis - no model call, no GPU work.")
                    self._set_header("cached analysis")
                    if self.overlay:
                        self.overlay.set_busy(False)
                        self.overlay.update_recommendation(self.recommendations, status="cached")
                elif kind == "error":
                    self.status_label.configure(text=message["text"])
                    self._set_header("error")
                    if self.overlay:
                        self.overlay.set_busy(False)
                elif kind == "answer":
                    self.answer_label.configure(text=message["text"])
                    if hasattr(self, "workspace_sidebar"):
                        self.workspace_sidebar.set_answer(message["text"])
                elif kind == "workspace_hotkey":
                    self.workspace.restore_sidebar()
                elif kind == "live_event":
                    self._apply_live_event(message["event"])
        except queue.Empty:
            pass
        try:
            if self.winfo_exists():
                self._drain_job = self.after(150, self._drain_queue)
        except tk.TclError:
            return

    def _apply_analysis(self, message: dict):
        if not message["result"].get("observed_at"):
            message["result"]["observed_at"] = db.now_iso()
        self.last_result = message["result"]
        ocr_payload = message.get("ocr") or {}
        self.last_ocr_text = ocr_payload.get("text", "")
        self.manual_resources = {}
        self._show_preview(message["image"])
        if not self.settings.keep_model_loaded:
            self.client.unload()
        record = campaign.record_analysis(self.campaign_id, self.last_result, message["image"])
        # The same observation goes into the shared campaign store as provisional
        # data. add_live never overwrites confirmed records; a disagreement opens
        # a conflict. The old local name shadowed the intel module and made this
        # write fail silently before.
        observed_at = self.last_result.get("observed_at") or db.now_iso()
        screen_name = self.last_result.get("screen") or "live"
        method = "vision+ocr"
        provenance = {
            "session": "manual-analysis-" + observed_at[:10],
            "screenshot": message["image"],
            "observed_at": observed_at,
            "screen": screen_name,
            "reader": method,
            "vision_model": self.settings.vision_model,
            "method": method,
            "ocr_ok": bool(ocr_payload.get("ok")),
            "confirmed_by": None,
        }
        rows = collect.records_from_state(self.last_result, source=message["image"],
                                          screen=screen_name)
        for row in rows:
            row["method"] = method
            row["screen"] = screen_name
            row["observed_at"] = observed_at
            row["source"] = message["image"]
            row["provenance"] = provenance
        try:
            intel.add_live(self.campaign_id, rows,
                           session=provenance["session"], source=message["image"],
                           method=method, provenance=provenance)
        except Exception as exc:             # noqa: BLE001 - never block an analysis
            self.status_label.configure(text=f"Analysis shown, but shared store write failed: {exc}")
        self.changes = record["changes"]
        intel_rows = campaign.intel_with_units(self.campaign_id)
        self.state = analysis.build_state(self.last_result, intel_rows)
        if self.manual_resources:
            self.state["resources"] = {**self.state.get("resources", {}), **self.manual_resources}
        self.recommendations = analysis.analyser(
            self.state, self.units, self.settings.doctrine, self.modifiers,
            changes=self.changes, campaign_id=self.campaign_id)
        self.cached_result = self.last_result
        self.last_analysis_time = time.time()
        try:
            with Image.open(message["image"]) as fresh:
                self.last_full_image = fresh.copy()
            self.last_fingerprint = message.get("fingerprint") or capture.fingerprint(
                self.last_full_image)
        except (OSError, KeyError):
            self.last_fingerprint = message.get("fingerprint") or self.last_fingerprint
        db.backup_database(self.settings.backup_keep)
        for item in self.recommendations[:12]:
            db.add_recommendation(self.campaign_id, item)
        self._render_recommendations()
        self._render_evidence(message, ocr_payload)
        self._render_detections()
        self._render_visual_detections()
        self._draw_visual()
        self._refresh_history()
        self._render_economy()
        if hasattr(self, "intel_center"):
            self.intel_center.refresh_campaign()
        self.refresh_from_intel()
        summary = analysis.summary_line(self.recommendations)
        if self.overlay:
            self.overlay.update_recommendation(self.recommendations, extra="; ".join(self.changes[:2]),
                                               status="analysis done")
        self._set_header("analysis ready")
        self.status_label.configure(text=f"Analysis finished. {summary}")
        if message.get("vision_error"):
            self.status_label.configure(text=f"Vision problem: {message['vision_error']}")

    def _render_evidence(self, message: dict, ocr_payload: dict):
        result = message["result"]
        lines = []
        lines.append(f"Screen: {result.get('screen') or 'unknown'}   "
                     f"Day: {result.get('day') or 'unknown'}")
        lines.append("")
        lines.append("OBSERVED (visible in the capture)")
        observed = [a for a in result.get("armies", []) if a.get("evidence_class") == "observed"]
        for army in observed:
            units = ", ".join(f"{u['type']} x{u['count']} (L{u.get('level')})" for u in army["units"])
            lines.append(f"  - {army['owner']} ({army['relation']}) at {army['province'] or 'unknown'}: {units} "
                         f"[confidence {army['confidence']:.2f}]")
        if not observed:
            lines.append("  - no army was read with high confidence")
        lines.append("")
        lines.append("INFERRED (conclusion from visible information)")
        inferred = [a for a in result.get("armies", []) if a.get("evidence_class") == "inferred"]
        for army in inferred:
            lines.append(f"  - {army['owner']} at {army['province'] or 'unknown'}: {army.get('note') or 'inferred'}")
        if not inferred:
            lines.append("  - none")
        lines.append("")
        lines.append("UNKNOWN / NOT VISIBLE")
        lines.append(f"  - {result.get('notes') or 'no note from the model'}")
        lines.append(f"  - hidden enemy forces: not knowable from a screenshot")
        lines.append("")
        resources = result.get("resources") or {}
        shown = ", ".join(f"{k}={v:g}" for k, v in resources.items() if v is not None)
        lines.append(f"Resources read: {shown or 'none'}")
        lines.append("Confidence values are the model's own estimate for each item, not a calibrated "
                     "probability. Ranges in the combat simulation come from the documented -20%..+20% roll.")
        if ocr_payload:
            lines.append(f"OCR: {'ok' if ocr_payload.get('ok') else 'failed'}"
                         + (f" ({ocr_payload['error']})" if ocr_payload.get("error") else "")
                         + f", day {ocr_payload.get('day')}, {len(ocr_payload.get('text', ''))} characters")
            ocr_day = ocr_payload.get("day")
            vision_day = result.get("day")
            if ocr_day is not None and vision_day is not None and int(ocr_day) != int(vision_day):
                lines.append(f"  WARNING: OCR read day {ocr_day} but the vision model read day "
                             f"{int(vision_day)}. Check the day and correct it if it matters.")
        if self.changes:
            lines.append("")
            lines.append("CHANGES SINCE THE PREVIOUS OBSERVATION")
            lines += [f"  - {change}" for change in self.changes]
        if self.settings.show_raw_json and message.get("raw"):
            lines.append("")
            lines.append("RAW MODEL OUTPUT")
            lines.append(message["raw"][:3000])
        widgets.set_text(self.evidence_text, "\n".join(lines))
        self.evidence_text.configure(state="disabled")

    def _show_preview(self, path: str):
        try:
            image = Image.open(path)
        except OSError:
            return
        self.preview_image = image
        width = max(320, self.preview_label.winfo_width() - 20)
        height = max(200, self.preview_label.winfo_height() - 20)
        ratio = min(width / image.width, height / image.height, 1.0)
        resized = image.resize((max(1, int(image.width * ratio)), max(1, int(image.height * ratio))),
                               Image.LANCZOS)
        self.preview_photo = ImageTk.PhotoImage(resized)
        self.preview_label.configure(image=self.preview_photo, text="")

    def _render_detections(self):
        for item in self.detect_tree.get_children():
            self.detect_tree.delete(item)
        for index, army in enumerate(self.last_result.get("armies", [])):
            units = ", ".join(f"{u['type']} x{u['count']} @{u.get('hp_percent') or 100:g}%"
                              for u in army["units"])
            self.detect_tree.insert("", "end", iid=str(index), values=(
                army.get("owner"), army.get("relation"), army.get("province") or "-",
                units, f"{army.get('confidence', 0):.2f}"))

    def _edit_detection(self, _event=None):
        selection = self.detect_tree.selection()
        if not selection:
            return
        index = int(selection[0])
        armies = self.last_result.get("armies", [])
        if index >= len(armies):
            return
        army = armies[index]
        dialog = tk.Toplevel(self)
        dialog.title("Correct this detection")
        dialog.configure(bg=widgets.BG)
        dialog.transient(self)
        fields = {}
        rows = [("Owner", "owner", army.get("owner") or ""),
                ("Side (self/enemy/ally/neutral)", "relation", army.get("relation") or "enemy"),
                ("Province", "province", army.get("province") or "")]
        for row_index, (label, key, value) in enumerate(rows):
            tk.Label(dialog, text=label, bg=widgets.BG, fg=widgets.FG).grid(
                row=row_index, column=0, sticky="w", padx=8, pady=4)
            var = tk.StringVar(value=value)
            ttk.Entry(dialog, textvariable=var, width=44).grid(
                row=row_index, column=1, padx=8, pady=4)
            fields[key] = var
        tk.Label(dialog, text="Units (Type xCount @Hp%, comma separated):", bg=widgets.BG,
                 fg=widgets.FG).grid(row=3, column=0, columnspan=2, sticky="w", padx=8)
        units_text = tk.StringVar(value=", ".join(
            f"{u['type']} x{u['count']} @{u.get('hp_percent') or 100:g}%" for u in army["units"]))
        ttk.Entry(dialog, textvariable=units_text, width=60).grid(row=4, column=0, columnspan=2,
                                                                  padx=8, pady=4)

        def save():
            army["owner"] = fields["owner"].get()
            army["relation"] = fields["relation"].get() if fields["relation"].get() in (
                "self", "enemy", "ally", "neutral", "unknown") else "unknown"
            army["province"] = fields["province"].get() or None
            army["units"] = _parse_units(units_text.get())
            army["confidence"] = 1.0
            army["evidence_class"] = "observed"
            army["note"] = "corrected by the user"
            dialog.destroy()
            self._recompute("detection corrected by hand")

        ttk.Button(dialog, text="Save correction", style="Accent.TButton", command=save).grid(
            row=5, column=1, sticky="e", padx=8, pady=8)

    def _recompute(self, reason: str):
        intel = campaign.intel_with_units(self.campaign_id)
        self.state = analysis.build_state(self.last_result, intel)
        self.state["resources"] = {**self.state.get("resources", {}), **self.manual_resources}
        self.recommendations = analysis.analyser(
            self.state, self.units, self.settings.doctrine, self.modifiers,
            changes=self.changes, campaign_id=self.campaign_id)
        self._render_recommendations()
        self._render_detections()
        self._render_visual_detections()
        self._render_evidence({"result": self.last_result, "raw": ""}, {})
        self._render_economy()
        db.add_event(self.campaign_id, "correction", f"Intelligence picture updated: {reason}.")
        if self.overlay:
            self.overlay.update_recommendation(self.recommendations, status="updated")
        self.status_label.configure(text=f"Recommendations updated after {reason}.")
        self._refresh_command_center()
        self._refresh_economic_intelligence(force_profile=True)

    def _render_economy(self):
        resources = self.state.get("resources", {}) or {}
        lines = ["ECONOMY PICTURE", ""]
        if resources:
            for key, value in resources.items():
                if value is not None:
                    lines.append(f"  {key:<10} {value:,.0f}")
        else:
            lines.append("  No resource values in the last capture.")
        lines.append("")
        lines.append("ECONOMY RECOMMENDATIONS")
        economy = [r for r in self.recommendations if r["category"] == "Economy"]
        if not economy:
            lines.append("  None at the moment.")
        for rec in economy:
            lines += [f"  [{rec['priority']}] {rec['title']}", f"    Evidence: {rec['evidence']}",
                      f"    Action: {rec['action']}", f"    Risk: {rec['risk']}",
                      f"    Confidence: {rec['confidence']}", ""]
        lines.append("PRODUCTION SUGGESTIONS (from the enemy composition)")
        for rec in self.recommendations:
            if "counter" in rec["title"].lower():
                lines.append(f"  {rec['action']}")
        lines.append("")
        lines.append("Unit costs are from the local ruleset (Call of War unit panels). "
                     "Income per hour is not shown on a normal screenshot, so no income estimate is given.")
        lines.append("")
        try:
            lines.extend(command.economy_lines(self.campaign_id))
        except Exception:                     # noqa: BLE001
            pass
        self._write_economy("\n".join(lines))

    def _set_header(self, text: str):
        self.header_status.configure(text=f"{text}  |  campaign #{self.campaign_id}")
        if self.overlay and self.busy:
            self.overlay.status.configure(text=text[:48], fg=widgets.ACCENT)

    # ------------------------------------------------------ shared live engine

    def _ensure_recon_engine(self, window=None, interval=None):
        """Return the one LiveRecon engine used by both interfaces."""
        settings = self.settings
        if window is not None:
            self.selected_window = window
            if (self.capture_source is not None
                    and getattr(self.capture_source, "handle", None) != getattr(window, "handle", None)):
                self.capture_source = None
        source = self.capture_source or self.selected_window
        try:
            interval = min(10.0, max(0.5, float(
                interval if interval is not None else (settings.live_capture_interval_s or 1.0))))
        except (TypeError, ValueError):
            interval = 1.0
        settings.live_capture_interval_s = interval
        engine = self.recon_engine
        if engine is None:
            engine = live_module.LiveRecon(
                self.campaign_id, source, interval=interval,
                settle_seconds=settings.live_settle_seconds,
                min_confidence=settings.live_min_confidence,
                auto_pause_minimized=settings.live_auto_pause_minimized,
                tesseract_cmd=settings.tesseract_cmd,
                on_event=self._on_recon_event,
                max_review=settings.live_max_review_items,
                map_recognition=True)
            self.recon_engine = engine
        elif not engine.running:
            engine.campaign_id = self.campaign_id
            if source is not None:
                engine.window = source
            engine.interval = interval
            engine.settle_seconds = settings.live_settle_seconds
            engine.min_confidence = settings.live_min_confidence
            engine.auto_pause_minimized = settings.live_auto_pause_minimized
            engine.tesseract_cmd = settings.tesseract_cmd
            engine.map_recognition = True
        return engine

    def live_snapshot(self) -> dict:
        engine = self.recon_engine
        if engine is not None:
            try:
                return engine.snapshot()
            except Exception:                 # noqa: BLE001
                pass
        try:
            provisional = intel.provisional_count(self.campaign_id)
            conflicts = intel.open_conflict_count(self.campaign_id)
        except Exception:                     # noqa: BLE001
            provisional = conflicts = 0
        return {"state": "off", "running": False, "session": "", "screen": "unknown",
                "screen_label": "-", "last_observation": "", "last_success": "",
                "last_success_at": None, "provisional": provisional, "conflicts": conflicts,
                "review_count": 0, "last_read_seconds": None, "vision_active": False,
                "queue_depth": 0, "dropped": 0, "frames_seen": 0, "analyzed": 0,
                "errors": 0, "updates": [], "review_items": [], "elapsed": 0.0}

    def start_live_monitoring(self, window=None, interval=None) -> bool:
        if window is not None:
            self.selected_window = window
            if (self.capture_source is not None
                    and getattr(self.capture_source, "handle", None) != getattr(window, "handle", None)):
                self.capture_source = None
        if not self.selected_window:
            self._refresh_windows()
        if not self.selected_window:
            messagebox.showinfo("Select a window", "Select the game window first.")
            return False
        source = self.capture_source or self.selected_window
        engine = self._ensure_recon_engine(window=self.selected_window, interval=interval)
        try:
            if engine.running:
                if engine.user_paused:
                    engine.resume()
            else:
                engine.campaign_id = self.campaign_id
                engine.window = source
                engine.start(source)
        except Exception as exc:              # noqa: BLE001
            messagebox.showerror("Live reconnaissance", str(exc))
            return False
        self._sync_live_controls()
        return True

    def pause_live_monitoring(self) -> bool:
        engine = self.recon_engine
        if engine is not None and engine.pause():
            self._sync_live_controls()
            return True
        return False

    def resume_live_monitoring(self) -> bool:
        engine = self.recon_engine
        if engine is not None and engine.resume():
            self._sync_live_controls()
            return True
        return False

    def stop_live_monitoring(self, silent: bool = False):
        engine = self.recon_engine
        if engine is None:
            return None
        summary = engine.stop()
        if not silent:
            self._sync_live_controls()
            self.status_label.configure(
                text=f"Live reconnaissance stopped. {summary.get('analyzed', 0)} frame(s) analysed, "
                     f"{summary.get('provisional_added', 0)} new provisional record(s), "
                     f"{summary.get('conflicts', 0)} conflict(s).")
            self._refresh_shared_intel()
        return summary

    def shutdown_live_monitoring(self):
        engine = self.recon_engine
        if engine is not None and engine.running:
            try:
                engine.stop(timeout=1.5)
            except Exception:                 # noqa: BLE001
                pass
        self.recon_engine = None

    def toggle_monitor(self):
        state = self.live_snapshot().get("state", "off")
        if state in ("observing", "game minimized"):
            self.pause_live_monitoring()
        elif state == "paused":
            self.resume_live_monitoring()
        else:
            self.start_live_monitoring()

    def _on_recon_event(self, event: dict):
        # Called from the live worker thread: only put a message on the Tk queue.
        try:
            self.queue.put({"kind": "live_event", "event": event})
        except Exception:                     # noqa: BLE001
            pass

    def _apply_live_event(self, event: dict):
        kind = event.get("kind")
        self._sync_live_controls()
        if kind == "observation":
            path = event.get("path")
            if path:
                self._show_preview(path)
            if event.get("text"):
                self.status_label.configure(text=event["text"])
            self._set_header(f"live: {event.get('status', '')}")
            if event.get("added") or event.get("matched") or event.get("conflicts"):
                self._refresh_shared_intel()
        elif kind == "error":
            self.status_label.configure(text=f"Live reader error: {event.get('text', 'unknown')}")
        elif kind == "stopped":
            self._refresh_shared_intel()

    def _sync_live_controls(self, snapshot=None):
        snap = snapshot or self.live_snapshot()
        state = snap.get("state", "off")
        self.monitoring = state in ("observing", "game minimized")
        if hasattr(self, "monitor_button"):
            label = ("Pause monitoring" if state in ("observing", "game minimized")
                     else "Resume monitoring" if state == "paused" else "Start monitoring")
            self.monitor_button.configure(text=label)
        if state == "observing":
            self._set_header("live reconnaissance")
            self.status_label.configure(
                text=f"Live reconnaissance observing. Capture check every "
                     f"{self.settings.live_capture_interval_s:g}s; reads with OCR; AI vision is off.")
        elif state == "game minimized":
            self.status_label.configure(text="Live reconnaissance paused: the game window is minimized.")
        elif state == "paused":
            self._set_header("live reconnaissance paused")
            self.status_label.configure(text="Live monitoring paused. The analysis already in progress will finish.")
        if hasattr(self, "intel_center"):
            try:
                self.intel_center.sync_live(snap)
            except Exception:                 # noqa: BLE001
                pass
        if hasattr(self, "workspace_sidebar"):
            try:
                self.workspace_sidebar.sync_live(snap)
            except Exception:                 # noqa: BLE001
                pass

    def _on_campaign_changed(self):
        """Keep the shared engine on the active campaign."""
        engine = self.recon_engine
        if engine is not None and engine.running:
            was_paused = engine.user_paused
            window = self.selected_window
            try:
                engine.stop(timeout=2.0)
            except Exception:                 # noqa: BLE001
                pass
            self.recon_engine = None
            if window is not None:
                self.start_live_monitoring(window=window)
                if was_paused:
                    self.pause_live_monitoring()
        elif engine is not None:
            engine.campaign_id = self.campaign_id
        self._sync_live_controls()
        self._refresh_shared_intel()
        try:
            if hasattr(self, "command_center"):
                self.command_center.refresh(force_profile=True)
        except Exception:                     # noqa: BLE001
            pass
        self._refresh_military_center(force_profile=True)
        self._refresh_economic_intelligence(force_profile=True)
        self._refresh_briefing(force_profile=True)
        self._refresh_training(force=True)

    # --------------------------------------------------------------- overlay

    def show_overlay(self):
        self.settings.overlay_expanded = True
        self.settings.save()
        if self.overlay is None:
            self.overlay = Overlay(self, self)
            self.overlay.update_recommendation(self.recommendations)
        else:
            self.overlay.deiconify()
            self.overlay.lift()

    def _hide_overlay(self):
        self.settings.overlay_expanded = False
        self.settings.save()
        if self.overlay:
            self.overlay.close()

    def _open_overlay_if_saved(self):
        if self.settings.overlay_expanded:
            self.show_overlay()

    def overlay_analyze(self):
        self.analyze_screen(reason="overlay")

    def show_dashboard(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    # -------------------------------------------------------------- questions

    def ask_question(self):
        question = self.question_var.get().strip()
        if not question:
            return
        has_command = False
        try:
            has_command = (command.profile_has_content(command.get_profile(self.campaign_id))
                           or bool(command.agreements(self.campaign_id)))
        except Exception:                     # noqa: BLE001
            has_command = False
        if not self.last_result and not intel.records(self.campaign_id, limit=1) and not has_command:
            self.answer_label.configure(
                text="Collect intelligence first: use the Intelligence Center (record or upload "
                     "screenshots) or analyse the game window.")
            return
        if self.answer_thread and self.answer_thread.is_alive():
            self.answer_label.configure(text="Still thinking about the previous question...")
            return
        self.answer_label.configure(text="Thinking with the local text model...")
        self._pending_question = question
        context = self._question_context()
        self.answer_thread = threading.Thread(
            target=self._answer_worker, args=(question, context), daemon=True)
        self.answer_thread.start()

    def _question_context(self) -> str:
        lines = [f"Game: {GAME_LABELS.get(self.settings.game)}. Doctrine: {self.settings.doctrine}."]
        try:
            stored = strategy.advisor_context(
                self.campaign_id, getattr(self, "_pending_question", ""), state=self.state)
            if stored and ("CAMPAIGN COMMAND CENTER" in stored
                           or "UNIFIED STRATEGIC ASSESSMENT" in stored
                           or "no records yet" not in stored):
                if "CAMPAIGN COMMAND CENTER" in stored:
                    lines.append(stored)
                else:
                    lines.append("CAMPAIGN INTELLIGENCE STORE")
                    lines.append(stored)
        except Exception:                     # noqa: BLE001
            pass
        resources = self.state.get("resources", {})
        shown = ", ".join(f"{k}={v:g}" for k, v in resources.items() if v is not None)
        lines.append(f"Resources: {shown or 'not visible'}.")
        lines.append("Visible armies:")
        for army in self.state.get("armies", []):
            units = ", ".join(f"{u['type']} x{u['count']}" for u in army.get("units", []))
            lines.append(f"  {army.get('owner')} ({army.get('relation')}) at "
                         f"{army.get('province') or 'unknown'}: {units or 'no units read'}")
        lines.append("Provinces:")
        for province in self.state.get("provinces", []):
            lines.append(f"  {province.get('name')} side={province.get('relation')} "
                         f"morale={province.get('morale')} terrain={province.get('terrain')}")
        lines.append("Recommendations from the calculation engine:")
        for rec in self.recommendations[:6]:
            lines.append(f"  [{rec['priority']}] {rec['title']}: {rec['evidence']} -> {rec['action']}")
        if self.changes:
            lines.append("Changes since the previous look: " + "; ".join(self.changes))
        return "\n".join(lines)

    def _answer_worker(self, question: str, context: str):
        from ..advisor import CHAT_SYSTEM
        prompt = f"BRIEFING\n{context}\n\nQUESTION\n{question}"
        system = (CHAT_SYSTEM if ("CAMPAIGN INTELLIGENCE STORE" in context
                                  or "CAMPAIGN COMMAND CENTER" in context) else ADVISOR_SYSTEM)
        try:
            reply = self.client.generate(
                self.settings.text_model, prompt, system=system,
                num_predict=350, temperature=0.3,
                keep_loaded=self.settings.keep_model_loaded,
            )
            text = reply.strip() or analysis.resolve_answer(question, self.state, self.recommendations)
        except OllamaError as exc:
            text = (analysis.resolve_answer(question, self.state, self.recommendations)
                    + f"\n\n(The text model is not available: {exc})")
        self.queue.put({"kind": "answer", "text": text})

    # ------------------------------------------------------------------ misc

    def _show_sources(self):
        window = tk.Toplevel(self)
        window.title("Sources")
        window.configure(bg=widgets.BG)
        window.geometry("760x460")
        text = widgets.text_block(window, height=20, bg=widgets.BG)
        text.insert("1.0", SOURCES_TEXT)
        text.configure(state="disabled")

    def _on_close(self):
        self._closing = True
        self.monitoring = False
        try:
            self.workspace.shutdown()
        except Exception:                        # noqa: BLE001 - closing must always finish
            pass
        try:
            self.shutdown_live_monitoring()
        except Exception:                        # noqa: BLE001 - closing must always finish
            pass
        try:
            self.intel_center.shutdown_live()
        except Exception:                        # noqa: BLE001 - closing must always finish
            pass
        try:
            if hasattr(self, "training_center"):
                self.training_center.shutdown()
        except Exception:                        # noqa: BLE001 - closing must always finish
            pass
        for job in (self.monitor_job, getattr(self, "_drain_job", None)):
            if job:
                try:
                    self.after_cancel(job)
                except (tk.TclError, ValueError):
                    pass
        if self.overlay:
            self.settings.overlay_geometry = self.overlay.geometry()
        self.settings.save()
        self.destroy()


def _parse_units(spec: str) -> list[dict]:
    """Parse `Infantry x20 @85%, Artillery x5` into unit dictionaries."""
    units = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        name = chunk.split("x")[0].strip()
        count = 1
        hp = 100.0
        if "x" in chunk:
            rest = chunk.split("x", 1)[1]
            numbers = rest.split("@")
            try:
                count = int(float(numbers[0].strip()))
            except ValueError:
                count = 1
            if len(numbers) > 1:
                raw = numbers[1].replace("%", "").strip()
                try:
                    hp = float(raw)
                except ValueError:
                    hp = 100.0
        if name:
            units.append({"type": name, "count": count, "level": 1, "hp_percent": hp})
    return units


SOURCES_TEXT = """RESEARCH RECORD (verified 2026-12-13)

Call of War rules
  https://wiki.callofwar.com/wiki/COMBAT            combat phases, damage potential,
                                                    top-10 efficiency, hitpoint efficiency,
                                                    +/-20% random factor, home defence,
                                                    damage distribution, 50% kill threshold
  https://wiki.callofwar.com/wiki/DOCTRINES         doctrine bonuses (published as images)
  https://wiki.callofwar.com/wiki/MORALE_%26_UPRISINGS  morale, uprising thresholds
  https://wiki.callofwar.com/wiki/BUILDINGS         building effects
  https://dxcalc.com/share/cow.info.html            unit ranges, distance and targeting rules

Unit values
  https://github.com/agokule/cow-calc  (MIT)        unit statistics and terrain values that
                                                    match the in-game unit panels. Only the
                                                    data files were read; no code was executed.

Supremacy 1914
  https://forum.supremacy1914.com/index.php?article%2F17-size-factors%2F  size factors
  Official manual mirror: one combat tick per hour, morale scaling to a 55% floor,
  terrain strength penalties. Per-unit damage values are not published as text, so this
  application does not invent them: the calculator asks for values from the game panel.

Reviewed and rejected
  https://github.com/Pixel-Agents/supremacy1914-mcp  exists (MIT, Playwright). It drives a
      browser session and can issue orders. That breaks the advisory-only rule and the
      game's terms, so it was not used.
  https://github.com/callahan-44/civ_ai_assistant   exists (MIT, Tkinter overlay for
      Civilization VI). Log-file based; only its overlay layout idea was considered.
  https://github.com/DanielProano/Call_of_War       exists (GPL-3.0). Not used: no code or
      data copied, licence differs from this project.

Compliance
  No game modification, no memory reading, no input automation, no anti-cheat bypass,
  no network calls except loopback to Ollama (127.0.0.1:11434). Screenshots stay on disk
  under %LOCALAPPDATA%\\LocalWarCabinet.
"""


def main():  # pragma: no cover - entry point
    import sys

    app = CabinetApp()
    if "--demo" in sys.argv:
        index = sys.argv.index("--demo")
        result_path, image_path = sys.argv[index + 1], sys.argv[index + 2]

        def inject():
            try:
                payload = json.loads(open(result_path, encoding="utf-8").read())
                result = payload.get("result", payload)
                app._apply_analysis({
                    "result": result, "raw": payload.get("raw", ""), "image": image_path,
                    "ocr": {"ok": True, "text": "", "day": result.get("day"),
                            "percentages": [], "resources": {}},
                    "vision_error": "",
                })
            except Exception as exc:                      # noqa: BLE001
                print(f"demo injection failed: {exc}")

        app.after(700, inject)
    if "--demo-battle" in sys.argv:
        def fill_and_fight():
            armies = app.last_result.get("armies", [])
            mine = next((a for a in armies if a.get("relation") == "self"), None)
            foe = next((a for a in armies if a.get("relation") == "enemy"), None)
            for side, army in (("mine", mine), ("enemy", foe)):
                if not army:
                    continue
                for entry in list(app.combat_rows[side]):
                    app._remove_row(side, entry)
                for unit in army.get("units", []):
                    app._add_combat_row(side)
                    row = app.combat_rows[side][-1]
                    row["unit"].set(unit.get("type", "Infantry"))
                    row["level"].set(str(unit.get("level") or 1))
                    row["count"].set(str(unit.get("count") or 1))
                    row["hp"].set(f"{unit.get('hp_percent') or 100:g}")
            app.home_defence_var.set(True)
            app.run_battle()

        app.after(1400, fill_and_fight)
    if "--tab" in sys.argv:
        tab_index = sys.argv.index("--tab")
        try:
            app.after(900, lambda: app.notebook.select(int(sys.argv[tab_index + 1])))
        except (ValueError, IndexError):
            pass
    if "--selftest" in sys.argv:
        out = sys.argv[sys.argv.index("--selftest") + 1] if len(sys.argv) > sys.argv.index("--selftest") + 1 else ""

        def shoot():
            try:
                from .. import capture as cap
                target_window = app
                if "--overlay-shot" in sys.argv:
                    app.show_overlay()
                    app.update()
                    target_window = app.overlay or app
                info = cap.WindowInfo(int(target_window.winfo_id()), target_window.title(),
                                      "LocalWarCabinet", (
                    target_window.winfo_rootx(), target_window.winfo_rooty(),
                    target_window.winfo_rootx() + target_window.winfo_width(),
                    target_window.winfo_rooty() + target_window.winfo_height()))
                image, method = cap.capture_window(info)
                target = out or "selftest.png"
                image.save(target)
                print(f"selftest screenshot written: {target} ({method})")
            except Exception as exc:                          # noqa: BLE001
                print(f"selftest capture failed: {exc}")
            finally:
                app._on_close()

        app.after(1800, shoot)
    app.mainloop()


if __name__ == "__main__":
    main()
