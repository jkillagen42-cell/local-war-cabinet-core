"""The Intelligence Center tab.

One page for collecting, reviewing and browsing campaign intelligence:
upload or paste screenshots, capture the game window, or record a play session.
Collected screens are read after collection, turned into records, and shown for
review before they enter the campaign database.
"""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageGrab, ImageTk

from .. import capture, classify, collect, evidence, intel, live as live_module, mapread, m1score, ocr, retention
from ..paths import user_dir
from ..recorder import Recorder, human_bytes
from . import widgets

IMAGE_TYPES = [("Screenshots", "*.png *.jpg *.jpeg *.bmp *.webp"), ("All files", "*.*")]
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def recordings_dir() -> Path:
    path = user_dir() / "recordings"
    path.mkdir(parents=True, exist_ok=True)
    return path


def merge_items(items: list[dict]) -> dict:
    """Combine related pending items into one review item.

    All source images stay as separate files with their own frame numbers.
    Exact duplicate records are kept once. Nothing is confirmed here.
    """
    items = [item for item in items if item]
    if not items:
        return {}
    first = items[0]
    sources: list[dict] = []
    records: list[dict] = []
    seen_records: set[tuple] = set()
    texts: list[str] = []
    for item in items:
        item_sources = item.get("source_paths")
        if item_sources:
            for entry in item_sources:
                if isinstance(entry, dict):
                    sources.append({"path": entry.get("path") or entry.get("file"),
                                    "frame": entry.get("frame")})
                else:
                    sources.append({"path": entry, "frame": item.get("frame")})
        elif item.get("path"):
            sources.append({"path": item["path"], "frame": item.get("frame")})
        for record in item.get("records") or []:
            key = (record.get("kind"), record.get("subject"), record.get("attribute"),
                   record.get("value"))
            if key in seen_records:
                continue
            seen_records.add(key)
            records.append(record)
        if item.get("text"):
            texts.append(str(item["text"]))
    if len(items) == 1 and len(sources) <= 1:
        return first
    label = first.get("label") or classify.label_for(first.get("screen", "unknown"))
    group = dict(first)
    group.update({
        "path": sources[0]["path"] if sources else first.get("path"),
        "source_paths": [entry for entry in sources if entry.get("path")],
        "records": records,
        "grouped": len(sources) > 1,
        "group_size": len(sources),
        "frame": first.get("frame"),
        "text": f"Grouped {len(sources)} screens of {label}."
                + (" " + " | ".join(texts)[:360] if texts else ""),
    })
    return group


def group_related_items(items: list[dict]) -> list[dict]:
    """Group consecutive pending items that show the same screen type.

    For example two frames of a scrolled table become one review item with two
    source images. Items are never confirmed automatically.
    """
    out: list[dict] = []
    run: list[dict] = []
    for item in items:
        screen = item.get("screen") or "unknown"
        if run and screen != (run[0].get("screen") or "unknown"):
            out.append(run[0] if len(run) == 1 else merge_items(run))
            run = []
        run.append(item)
    if run:
        out.append(run[0] if len(run) == 1 else merge_items(run))
    return out


def item_images(item: dict) -> list[dict]:
    """Every source image of a pending item, in display order."""
    images: list[dict] = []
    sources = item.get("source_paths")
    if sources:
        for entry in sources:
            if isinstance(entry, dict):
                path = entry.get("path") or entry.get("file")
                frame = entry.get("frame")
            else:
                path, frame = entry, item.get("frame")
            if path:
                images.append({"path": path, "frame": frame})
    elif item.get("path"):
        images.append({"path": item["path"], "frame": item.get("frame")})
    return images


class IntelCenter(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.recorder: Recorder | None = None
        self.processing = False
        self.cancel_event = threading.Event()
        self.pending: list[dict] = []
        self.selected_item: dict | None = None
        self.queue: queue.Queue = queue.Queue()
        self.preview_photo = None
        self._photo_refs: list = []
        self._busy_thread: threading.Thread | None = None
        self._jobs: list[str] = []
        self._live_refresh_at = 0.0
        self.conflict_tree = None
        self._conflict_rows: dict = {}
        self._m1_busy = False
        self._build()
        self._jobs.append(self.after(200, self._drain))
        self._jobs.append(self.after(700, self._tick))
        self.bind("<Destroy>", self._on_destroy)

    # ------------------------------------------------------------------ layout

    def _build(self):
        toolbar = tk.Frame(self, bg=widgets.BG_CARD)
        toolbar.pack(fill="x", pady=(0, 6))
        row1 = tk.Frame(toolbar, bg=widgets.BG_CARD)
        row1.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(row1, text="Intelligence Center", bg=widgets.BG_CARD, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 12)).pack(side="left")
        tk.Label(row1, text="  upload, record, review - all local", bg=widgets.BG_CARD,
                 fg=widgets.FG_DIM, font=("Segoe UI", 9)).pack(side="left")
        ttk.Button(row1, text="Upload screenshots", command=self.upload).pack(side="right", padx=3)
        ttk.Button(row1, text="Paste image", command=self.paste).pack(side="right", padx=3)
        ttk.Button(row1, text="Capture current screen", command=self.capture_screen).pack(
            side="right", padx=3)
        self.m1_button = ttk.Button(row1, text="M1 accuracy report",
                                    command=self.generate_m1_report)
        self.m1_button.pack(side="right", padx=3)
        self.cleanup_button = ttk.Button(row1, text="Clean up recordings",
                                         command=self.preview_cleanup)
        self.cleanup_button.pack(side="right", padx=3)

        row2 = tk.Frame(toolbar, bg=widgets.BG_CARD)
        row2.pack(fill="x", padx=8, pady=(2, 4))
        tk.Label(row2, text="Window:", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(side="left")
        self.window_var = tk.StringVar()
        self.window_box = ttk.Combobox(row2, textvariable=self.window_var, width=46, state="readonly")
        self.window_box.pack(side="left", padx=5)
        self.window_box.bind("<<ComboboxSelected>>", self._on_window_chosen)
        ttk.Button(row2, text="Refresh list", command=self.refresh_windows).pack(side="left")
        self.record_button = ttk.Button(row2, text="Start Intelligence Recording",
                                        style="Accent.TButton", command=self.toggle_recording)
        self.record_button.pack(side="left", padx=(10, 4))
        self.stop_button = ttk.Button(row2, text="Stop & Analyze", command=self.stop_and_analyze,
                                      state="disabled")
        self.stop_button.pack(side="left", padx=3)
        self.cancel_button = ttk.Button(row2, text="Cancel", command=self.cancel_all,
                                        state="disabled")
        self.cancel_button.pack(side="left", padx=3)
        tk.Label(row2, text="every", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(side="left", padx=(8, 2))
        self.interval_var = tk.StringVar(value="1.0")
        ttk.Spinbox(row2, from_=0.5, to=10.0, increment=0.5, width=4,
                    textvariable=self.interval_var).pack(side="left")
        tk.Label(row2, text="s", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(side="left")

        self.record_status = tk.Label(toolbar, text="Recording is off. Drag screenshots onto the "
                                                   "window, or use the buttons above.",
                                      bg=widgets.BG_CARD, fg=widgets.FG_DIM, anchor="w",
                                      font=("Segoe UI", 9))
        self.record_status.pack(fill="x", padx=8, pady=(0, 6))

        live_bar = tk.Frame(self, bg=widgets.BG_CARD)
        live_bar.pack(fill="x", pady=(0, 4))
        live_row = tk.Frame(live_bar, bg=widgets.BG_CARD)
        live_row.pack(fill="x", padx=8, pady=(4, 1))
        tk.Label(live_row, text="Live reconnaissance", bg=widgets.BG_CARD, fg=widgets.ACCENT,
                 font=("Segoe UI Semibold", 10)).pack(side="left")
        self.live_start_button = ttk.Button(live_row, text="Start live", style="Accent.TButton",
                                            command=self.start_live)
        self.live_start_button.pack(side="left", padx=(8, 3))
        self.live_pause_button = ttk.Button(live_row, text="Pause", command=self.pause_live,
                                            state="disabled")
        self.live_pause_button.pack(side="left", padx=3)
        self.live_resume_button = ttk.Button(live_row, text="Resume", command=self.resume_live,
                                             state="disabled")
        self.live_resume_button.pack(side="left", padx=3)
        self.live_stop_button = ttk.Button(live_row, text="Stop live", command=self.stop_live,
                                           state="disabled")
        self.live_stop_button.pack(side="left", padx=3)
        tk.Label(live_row, text="every", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(
            side="left", padx=(8, 2))
        self.live_interval_var = tk.StringVar(
            value=f"{self.app.settings.live_capture_interval_s:g}")
        self.live_interval_box = ttk.Spinbox(live_row, from_=0.5, to=10.0, increment=0.5, width=4,
                                             textvariable=self.live_interval_var)
        self.live_interval_box.pack(side="left")
        tk.Label(live_row, text="s", bg=widgets.BG_CARD, fg=widgets.FG_DIM).pack(side="left")
        self.live_conflicts_button = ttk.Button(live_row, text="Review conflicts (0)",
                                                command=self.show_conflicts)
        self.live_conflicts_button.pack(side="right")
        self.live_review_button = ttk.Button(live_row, text="Screens for review (0)",
                                             command=self.show_live_review)
        self.live_review_button.pack(side="right", padx=(0, 4))
        self.live_status = tk.Label(live_bar, text="Live recon is off. No screen is captured.",
                                    bg=widgets.BG_CARD, fg=widgets.FG_DIM, anchor="w",
                                    font=("Segoe UI", 9))
        self.live_status.pack(fill="x", padx=8)
        self.live_last = tk.Label(live_bar, text="Last observation: none yet",
                                  bg=widgets.BG_CARD, fg=widgets.FG_DIM, anchor="w",
                                  font=("Segoe UI", 9))
        self.live_last.pack(fill="x", padx=8, pady=(0, 4))

        panes = tk.Frame(self, bg=widgets.BG)
        panes.pack(fill="both", expand=True)
        left = tk.Frame(panes, bg=widgets.BG)
        left.pack(side="left", fill="both", expand=True)
        right = tk.Frame(panes, bg=widgets.BG, width=520)
        right.pack(side="right", fill="both", padx=(6, 0))
        right.pack_propagate(False)

        self.tabs = ttk.Notebook(left)
        self.tabs.pack(fill="both", expand=True)
        self._build_pending(self._tab("Pending review (0)"))
        self._build_campaign(self._tab("Campaign intelligence"))
        self._build_history(self._tab("Collection history"))
        self._build_missing(self._tab("Missing intelligence"))

        preview_card = widgets.Card(right, "Selected screen")
        preview_card.pack(fill="both", expand=True, pady=(0, 6))
        self.preview = tk.Label(preview_card, text="Select an item to see the screenshot.",
                                bg=widgets.BG_CARD, fg=widgets.FG_DIM)
        self.preview.pack(fill="both", expand=True, padx=6, pady=6)

        records_card = widgets.Card(right, "Extracted information (double-click to correct)")
        records_card.pack(fill="both", expand=True)
        self.record_tree = ttk.Treeview(records_card,
                                        columns=("kind", "subject", "value", "conf"),
                                        show="headings", height=7)
        for column, title, width in (("kind", "Kind", 80), ("subject", "Subject", 130),
                                     ("value", "Value", 190), ("conf", "Conf.", 45)):
            self.record_tree.heading(column, text=title)
            self.record_tree.column(column, width=width, anchor="w")
        self.record_tree.pack(fill="both", expand=True, padx=6, pady=(4, 2))
        self.record_tree.bind("<Double-1>", self._edit_record)
        buttons = tk.Frame(right, bg=widgets.BG)
        buttons.pack(fill="x", pady=6)
        row_a = tk.Frame(buttons, bg=widgets.BG)
        row_a.pack(fill="x")
        ttk.Button(row_a, text="Approve and save", style="Accent.TButton",
                   command=self.approve_selected).pack(side="left")
        ttk.Button(row_a, text="Approve all", command=self.approve_all).pack(side="left", padx=4)
        ttk.Button(row_a, text="Discard", command=self.discard_selected).pack(side="left", padx=4)
        row_b = tk.Frame(buttons, bg=widgets.BG)
        row_b.pack(fill="x", pady=(4, 0))
        ttk.Button(row_b, text="Read with AI", command=self.analyse_with_ai).pack(side="left")
        ttk.Button(row_b, text="Group selected", command=self.group_selected).pack(
            side="left", padx=4)
        ttk.Button(row_b, text="Save as test case", command=self.save_test_case).pack(
            side="left", padx=4)

        raw_card = widgets.Card(right, "What the reader saw (raw text, read only)")
        raw_card.pack(fill="x", pady=(0, 4))
        raw_box = tk.Frame(raw_card, bg=widgets.BG_CARD)
        raw_box.pack(fill="x", padx=6, pady=(4, 6))
        self.raw_text = tk.Text(raw_box, height=4, wrap="word", bg=widgets.BG_CARD,
                                fg=widgets.FG_DIM, relief="flat", font=("Consolas", 8),
                                highlightthickness=0, state="disabled")
        self.raw_scroll = ttk.Scrollbar(raw_box, orient="vertical", command=self.raw_text.yview)
        self.raw_text.configure(yscrollcommand=self.raw_scroll.set)
        self.raw_text.pack(side="left", fill="x", expand=True)
        self.raw_scroll.pack(side="right", fill="y")
        self.review_status = tk.Label(right, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                      anchor="w", justify="left", wraplength=500,
                                      font=("Segoe UI", 9))
        self.review_status.pack(fill="x")

        self.refresh_windows()
        self.refresh_campaign()

    def _tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.tabs, bg=widgets.BG)
        self.tabs.add(frame, text=f" {title} ")
        return frame

    def _build_pending(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", pady=2)
        tk.Label(bar, text="Waiting for your approval. Hold Ctrl to select related screens, "
                           "then Group selected. Nothing is saved until you press Approve.",
                 bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        self.pending_tree = ttk.Treeview(parent, columns=("screen", "records", "status"),
                                         show="headings", height=12, selectmode="extended")
        for column, title, width in (("screen", "Screen", 240), ("records", "Records", 70),
                                     ("status", "Status", 140)):
            self.pending_tree.heading(column, text=title)
            self.pending_tree.column(column, width=width, anchor="w")
        self.pending_tree.pack(fill="both", expand=True)
        self.pending_tree.bind("<<TreeviewSelect>>", self._select_pending)
        self.pending_tree.bind("<Double-1>", lambda _e: self.approve_selected())

    def _build_campaign(self, parent):
        bar = tk.Frame(parent, bg=widgets.BG)
        bar.pack(fill="x", pady=2)
        tk.Label(bar, text="Everything approved for this campaign. Historical rows stay visible.",
                 bg=widgets.BG, fg=widgets.FG_DIM).pack(side="left")
        ttk.Button(bar, text="History of selected", command=self.show_history).pack(side="right")
        ttk.Button(bar, text="Mark old as stale", command=self.mark_stale).pack(side="right", padx=4)
        self.campaign_tree = ttk.Treeview(
            parent, columns=("kind", "subject", "value", "conf", "seen", "state"),
            show="headings", height=12)
        for column, title, width in (("kind", "Kind", 90), ("subject", "Subject", 130),
                                     ("value", "Value", 150), ("conf", "Conf.", 45),
                                     ("seen", "Last seen", 110), ("state", "State", 80)):
            self.campaign_tree.heading(column, text=title)
            self.campaign_tree.column(column, width=width, anchor="w")
        self.campaign_tree.pack(fill="both", expand=True)

    def _build_history(self, parent):
        self.history_tree = ttk.Treeview(parent, columns=("session", "started", "records", "screens"),
                                         show="headings", height=12)
        for column, title, width in (("session", "Session", 160), ("started", "Started", 160),
                                     ("records", "Records", 70), ("screens", "Screens", 70)):
            self.history_tree.heading(column, text=title)
            self.history_tree.column(column, width=width, anchor="w")
        self.history_tree.pack(fill="both", expand=True)

    def _build_missing(self, parent):
        tk.Label(parent, text="What to collect next. Use Start Intelligence Recording, open these "
                             "screens in the game, then press Stop & Analyze.",
                 bg=widgets.BG, fg=widgets.FG_DIM, wraplength=620, justify="left").pack(
            fill="x", pady=3)
        self.missing_tree = ttk.Treeview(parent, columns=("need", "state", "how"),
                                         show="headings", height=12)
        for column, title, width in (("need", "Information", 200), ("state", "State", 80),
                                     ("how", "How to collect it", 300)):
            self.missing_tree.heading(column, text=title)
            self.missing_tree.column(column, width=width, anchor="w")
        self.missing_tree.pack(fill="both", expand=True)
        self.completeness = tk.Label(parent, text="", bg=widgets.BG, fg=widgets.FG_DIM,
                                     anchor="w", justify="left", wraplength=620)
        self.completeness.pack(fill="x", pady=4)

    # -------------------------------------------------------------- collection

    def refresh_windows(self):
        self.app._refresh_windows()
        self.windows = self.app.windows
        self.window_box.configure(values=[w.label() for w in self.windows])
        if getattr(self.app, "selected_window", None) is not None:
            self.app._sync_window_choice(self.app.selected_window)
            return
        if self.windows and not self.window_var.get():
            self.app._sync_window_choice(self.windows[0])

    def _on_window_chosen(self, _event=None):
        index = self.window_box.current()
        if 0 <= index < len(self.windows):
            self.app._sync_window_choice(self.windows[index])

    def _chosen_window(self):
        index = self.window_box.current()
        if 0 <= index < len(self.windows):
            window = self.windows[index]
            if hasattr(self.app, "_sync_window_choice"):
                self.app._sync_window_choice(window)
            else:
                self.app.selected_window = window
            return window
        if self.app.selected_window:
            return self.app.selected_window
        messagebox.showinfo("Select a window", "Choose the game window in the list first.")
        return None

    def toggle_recording(self):
        if self.recorder and self.recorder.running:
            self.stop_and_analyze()
            return
        window = self._chosen_window()
        if window is None:
            return
        try:
            interval = max(0.5, float(self.interval_var.get() or 1.0))
        except ValueError:
            interval = 1.0
        self.recorder = Recorder(window, recordings_dir(), interval=interval)
        self.recorder.start()
        self.record_button.configure(text="Stop recording (analyse)")
        self.stop_button.configure(state="normal")
        self.cancel_button.configure(state="normal")
        self.review_status.configure(text="")
        self.record_status.configure(
            text=f"Recording from {window.label()}. Navigate in the game. No clicks are sent.")

    def stop_and_analyze(self):
        if not self.recorder:
            return
        recorder = self.recorder
        self.recorder = None
        summary = recorder.stop()
        self.record_button.configure(text="Start Intelligence Recording")
        self.stop_button.configure(state="disabled")
        if not summary["frames"]:
            self.cancel_button.configure(state="disabled")
            messagebox.showinfo("Nothing recorded",
                                "The screen did not change while recording. Nothing to analyse.")
            return
        self.record_status.configure(
            text=f"Recorded {summary['frames']} frames in {summary['elapsed']:.0f}s "
                 f"({human_bytes(summary['bytes'])}). Reading them now, one at a time.")
        self._start_processing(summary["frames"], summary["session"], summary)

    def cancel_all(self):
        if self.recorder and self.recorder.running:
            summary = self.recorder.cancel()
            self.recorder = None
            self.record_button.configure(text="Start Intelligence Recording")
            self.stop_button.configure(state="disabled")
            self.record_status.configure(
                text=f"Recording cancelled. {summary.get('kept', 0)} frames deleted.")
            return
        if self.processing:
            self.cancel_event.set()
            self.review_status.configure(text="Stopping after the current screen...")

    def _start_processing(self, frames: list[dict], session: str, summary: dict):
        if self.processing:
            return
        self.processing = True
        self.cancel_event.clear()
        self.cancel_button.configure(state="normal")
        self.review_status.configure(text="Reading screens. You can cancel at any time.")
        self._busy_thread = threading.Thread(
            target=self._process_frames, args=(frames, session, summary), daemon=True)
        self._busy_thread.start()

    def _process_frames(self, frames: list[dict], session: str, summary: dict):
        settings = self.app.settings
        espionage_texts: list[str] = []
        espionage_sources: list[dict] = []
        plain_items: list[dict] = []
        seen_hashes: dict[str, str] = {}
        done = 0
        total = len(frames)
        for frame in frames:
            if self.cancel_event.is_set():
                break
            done += 1
            path = frame["path"]
            try:
                digest = evidence.file_sha256(path)
            except OSError:
                digest = None
            if digest and digest in seen_hashes:
                self.queue.put({"kind": "progress", "text":
                                f"Skipped duplicate capture {Path(path).name} "
                                f"(same as {seen_hashes[digest]})"})
                continue
            if digest:
                seen_hashes[digest] = Path(path).name
            try:
                item = collect.read_screen(path, settings.tesseract_cmd)
            except Exception as exc:                         # noqa: BLE001
                item = {"path": path, "screen": "unknown", "label": "Unreadable",
                        "error": str(exc), "records": [], "text": "", "confidence": 0}
            item["session"] = session
            item["frame"] = frame.get("index", done)
            if item.get("screen") == "espionage":
                espionage_texts.append(item.get("text", ""))
                espionage_sources.append({"path": path, "frame": item["frame"]})
                records: list[dict] = []
            else:
                records = item.get("records") or collect.records_from(item)
            item["records"] = records
            self.queue.put({"kind": "progress", "text":
                            f"Reading screen {done}/{total}: {collect.status_line(item)}"})
            if item.get("screen") != "espionage":
                plain_items.append(item)
        if espionage_texts and not self.cancel_event.is_set():
            from .. import reports
            merged = reports.reconstruct_espionage(espionage_texts)
            source = espionage_sources[0]["path"] if espionage_sources else ""
            records = collect.espionage_records(merged, source=source)
            partial = sum(1 for report in merged if report.get("partial"))
            plain_items.append({
                "path": source, "screen": "espionage", "label": "Espionage Reports",
                "confidence": 0.6, "records": records, "session": session,
                "source_paths": espionage_sources,
                "grouped": len(espionage_sources) > 1,
                "group_size": len(espionage_sources),
                "frame": espionage_sources[0]["frame"] if espionage_sources else None,
                "text": f"{len(merged)} reports from {len(espionage_texts)} screens; "
                        f"{partial} incomplete at the panel edge.",
                "reports": merged,
            })
        for item in group_related_items(plain_items):
            if item.get("records") or item.get("screen") != "espionage":
                self.queue.put({"kind": "item", "item": item})
        self.queue.put({"kind": "done", "text":
                        f"Finished reading {done} frame(s). Review the items, then approve."
                        + (" Cancelled early." if self.cancel_event.is_set() else ""),
                        "summary": summary})

    def upload(self):
        paths = filedialog.askopenfilenames(title="Add screenshots", filetypes=IMAGE_TYPES)
        self._add_files(list(paths))

    def paste(self):
        try:
            image = ImageGrab.grabclipboard()
        except Exception as exc:                             # noqa: BLE001
            messagebox.showerror("Clipboard", f"Cannot read the clipboard: {exc}")
            return
        if isinstance(image, list):
            self._add_files([p for p in image if str(p).lower().endswith(tuple(IMAGE_SUFFIXES))])
            return
        if image is None:
            messagebox.showinfo("Clipboard", "The clipboard has no image. Copy a screenshot first.")
            return
        folder = user_dir() / "captures"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"paste-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
        image.save(path)
        self._add_files([str(path)])

    def dropped(self, paths: list[str]):
        self._add_files([p for p in paths if Path(p).suffix.lower() in IMAGE_SUFFIXES])

    def capture_screen(self):
        window = self._chosen_window()
        if window is None:
            return
        try:
            image, method = capture.capture_window(window)
        except Exception as exc:                             # noqa: BLE001
            messagebox.showerror("Capture failed", str(exc))
            return
        folder = user_dir() / "captures"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"capture-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
        image.save(path)
        self.record_status.configure(text=f"Captured the window with {method}. Reading it now.")
        frames = [{"path": str(path), "index": 1, "hash": 0}]
        self._start_processing(frames, "capture-" + datetime.now().strftime("%Y%m%d-%H%M%S"), {})

    def _add_files(self, paths: list[str]):
        if not paths:
            return
        frames = [{"path": path, "index": index + 1, "hash": 0}
                  for index, path in enumerate(paths)]
        self.record_status.configure(text=f"Added {len(paths)} screenshot(s). Reading them now.")
        self._start_processing(frames, "upload-" + datetime.now().strftime("%Y%m%d-%H%M%S"), {})

    # ------------------------------------------------------------------ review

    def _add_item(self, item: dict):
        item["status"] = "pending" if item.get("records") else "needs AI"
        self.pending.append(item)
        self._render_pending()

    def _render_pending(self):
        self.pending_tree.delete(*self.pending_tree.get_children())
        for index, item in enumerate(self.pending):
            label = item.get("label") or classify.label_for(item.get("screen", "unknown"))
            group_size = int(item.get("group_size") or len(item.get("source_paths") or []) or 1)
            if group_size > 1:
                label = f"{label} [x{group_size}]"
            count = len(item.get("records", []))
            state = item.get("status", "pending")
            case = item.get("test_case")
            if case:
                state = f"{state} / {case.get('status', 'draft')}"
            self.pending_tree.insert("", "end", iid=str(index),
                                     values=(f"{label}  ({Path(item.get('path','')).name[:30]})",
                                             count, state))
        self.tabs.tab(0, text=f" Pending review ({len(self.pending)}) ")
        self.review_status.configure(
            text=f"{len(self.pending)} screen(s) waiting. Approve the ones you trust.")

    def _select_pending(self, _event=None):
        selection = self.pending_tree.selection()
        if not selection:
            return
        try:
            item = self.pending[int(selection[0])]
        except (ValueError, IndexError):
            return
        self.selected_item = item
        self._show_preview(item.get("path"))
        self.record_tree.delete(*self.record_tree.get_children())
        for index, record in enumerate(item.get("records", [])):
            self.record_tree.insert("", "end", iid=str(index), values=(
                record.get("kind"), record.get("subject"), record.get("value"),
                f"{record.get('confidence', 0.5):.0%}"))
        self._set_raw_text(item)
        self.review_status.configure(text=self._short_status(item))

    def _set_raw_text(self, item: dict) -> None:
        """Show raw OCR text in its own fixed-height scrolling box."""
        parts: list[str] = []
        if item.get("text"):
            parts.append(str(item["text"]))
        if item.get("error"):
            parts.append(f"[reader error] {item['error']}")
        raw = "\n".join(parts)
        self.raw_text.configure(state="normal")
        self.raw_text.delete("1.0", "end")
        self.raw_text.insert("1.0", raw[:8000])
        self.raw_text.configure(state="disabled")

    def _short_status(self, item: dict) -> str:
        """One short status line for the review panel. Never raw OCR text."""
        label = item.get("label") or classify.label_for(item.get("screen", "unknown"))
        records = len(item.get("records") or [])
        text = f"{label}: {records} record(s)"
        group_size = int(item.get("group_size") or len(item.get("source_paths") or []) or 1)
        if group_size > 1:
            text = f"{label} [x{group_size}]: {records} record(s)"
        table = item.get("table") or {}
        if item.get("unreadable") or table.get("status") == "unreadable":
            text += " - table not readable, nothing saved"
        elif item.get("error"):
            text += f" - {item['error']}"
        elif table.get("status") == "read":
            text += f" - {table.get('rows', 0)} row(s) read"
        elif item.get("note"):
            text += f" - {item['note']}"
        return " ".join(text.split())[:170]

    def preview_cleanup(self):
        """Show a preview of old recordings; delete only after explicit confirmation."""
        settings = self.app.settings
        try:
            plan = retention.plan_cleanup(keep_days=settings.recording_keep_days,
                                          keep_mb=settings.recording_keep_mb)
        except Exception as exc:                         # noqa: BLE001
            messagebox.showerror("Recording cleanup", str(exc), parent=self)
            return
        window = tk.Toplevel(self)
        window.title("Recording cleanup preview")
        window.geometry("680x460")
        window.configure(bg=widgets.BG)
        text = tk.Text(window, bg=widgets.BG_CARD, fg=widgets.FG, wrap="word",
                       font=("Consolas", 9))
        text.pack(fill="both", expand=True, padx=8, pady=8)
        text.insert("end", retention.summary_text(plan))
        text.configure(state="disabled")
        bar = tk.Frame(window, bg=widgets.BG)
        bar.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(bar, text="Close", command=window.destroy).pack(side="right")
        count = len(plan.get("candidates") or [])
        if count:
            def apply_plan():
                if not messagebox.askokcancel(
                        "Delete recordings",
                        f"Delete {count} old recording session(s)?\n"
                        f"This frees about {plan['would_free_megabytes']:.2f} MB.\n"
                        "Protected sessions are skipped.", parent=window):
                    return
                result = retention.apply_cleanup(plan, confirm=True)
                self.record_status.configure(
                    text=f"Deleted {len(result['deleted'])} old session(s), freed "
                         f"{result['freed_megabytes']:.2f} MB.")
                window.destroy()
            ttk.Button(bar, text=f"Delete {count} session(s)", command=apply_plan).pack(
                side="right", padx=6)
        self.review_status.configure(
            text=f"Cleanup preview: {count} old session(s) can be removed safely.")

    def _show_preview(self, path: str | None):
        if not path or not Path(path).exists():
            self.preview.configure(text="No screenshot for this item.", image="")
            self.preview_photo = None
            return
        try:
            with Image.open(path) as image:
                copy = image.convert("RGB")
            copy.thumbnail((470, 420))
            photo = ImageTk.PhotoImage(copy)
            self.preview_photo = photo
            self.preview.configure(image=photo, text="")
        except OSError as exc:
            self.preview.configure(text=f"Cannot show the image: {exc}", image="")

    def _edit_record(self, _event=None):
        selection = self.record_tree.selection()
        if not selection or not self.selected_item:
            return
        try:
            record = self.selected_item["records"][int(selection[0])]
        except (ValueError, IndexError):
            return
        value = simpledialog.askstring("Correct value",
                                       f"{record.get('subject')} {record.get('attribute')}:",
                                       initialvalue=record.get("value") or "", parent=self)
        if value is None:
            return
        record["value"] = value
        record["evidence_class"] = "manual"
        record["confidence"] = 1.0
        record["confirmed"] = 1
        self.record_tree.item(selection[0], values=(record.get("kind"), record.get("subject"),
                                                    value, "100%"))

    def group_selected(self):
        """Combine the selected pending screens into one review item.

        The screens must have the same type. Every source image stays separate
        with its own timestamp. The group stays unconfirmed until the user saves
        it as confirmed ground truth.
        """
        indexes: list[int] = []
        for iid in self.pending_tree.selection():
            try:
                indexes.append(int(iid))
            except ValueError:
                continue
        items = [self.pending[index] for index in sorted(set(indexes))
                 if 0 <= index < len(self.pending)]
        if len(items) < 2:
            messagebox.showinfo(
                "Group selected",
                "Select two or more related screens in the list first. "
                "Hold Ctrl while clicking to select more than one.")
            return
        screens = {item.get("screen") or "unknown" for item in items}
        if len(screens) > 1:
            messagebox.showinfo(
                "Group selected",
                "Select screens of the same type. The selection has: "
                + ", ".join(classify.label_for(screen) for screen in sorted(screens)))
            return
        merged = merge_items(items)
        merged["status"] = "pending" if merged.get("records") else "needs AI"
        drop = {id(item) for item in items}
        remaining = [item for item in self.pending if id(item) not in drop]
        insert_at = min(min(indexes), len(remaining))
        remaining.insert(insert_at, merged)
        self.pending = remaining
        self.selected_item = merged
        self._render_pending()
        position = self.pending.index(merged)
        self.pending_tree.selection_set(str(position))
        self._select_pending()
        self.review_status.configure(
            text=f"Grouped {merged.get('group_size', len(items))} screens into one review item. "
                 "Check the values, then press Save as test case.")

    def save_test_case(self):
        """Save the selected screen set and its reviewed values as an M1 test case.

        The user chooses between confirmed ground truth and an unverified draft.
        The same image set is never stored twice; saving again updates that case.
        Grouped items keep all of their images and each image time.
        """
        item = self.selected_item
        if not item:
            messagebox.showinfo("Nothing selected", "Select a screen in the pending list first.")
            return
        images = item_images(item)
        if not images:
            messagebox.showerror("Screenshot missing",
                                 "The screenshot file for this item is not on disk.")
            return
        missing = [entry["path"] for entry in images if not Path(entry["path"]).exists()]
        if missing:
            messagebox.showerror("Screenshot missing",
                                 "These screenshot files are not on disk:\n" + "\n".join(missing[:5]))
            return
        try:
            existing = evidence.find_duplicate_for_images(images)
        except OSError as exc:
            messagebox.showerror("Cannot read screenshot", str(exc))
            return
        screen = item.get("screen") or "unknown"
        records = item.get("records") or []
        count = len(images)
        if existing:
            title = "Update test case"
            subject = "This screenshot is" if count == 1 else f"These {count} screenshots are"
            text = (f"{subject} already saved as test case {existing.get('case_id')} "
                    f"({existing.get('status', 'draft')}).\n\n"
                    "Save the values shown now and replace the saved expected values?\n\n"
                    "Yes = confirmed ground truth (you checked every value against the screenshot)\n"
                    "No = unverified draft\n"
                    "Cancel = change nothing")
        else:
            title = "Save as test case"
            what = "this screenshot" if count == 1 else f"these {count} related screenshots"
            text = (f"Save {what} and the extracted values as one M1 test case?\n\n"
                    "The extracted values are a draft until you confirm them.\n"
                    "Yes = confirmed ground truth (you checked every value against the screenshot)\n"
                    "No = unverified draft\n"
                    "Cancel = do not save\n\n"
                    f"Screen: {classify.label_for(screen)}    Screenshots: {count}    "
                    f"Records: {len(records)}")
        answer = messagebox.askyesnocancel(title, text, parent=self)
        if answer is None:
            return
        confirmed = bool(answer)
        try:
            result = evidence.save_test_case(
                images=images, screen=screen, records=records, confirmed=confirmed,
                source=f"{item.get('session') or 'upload'} frame {item.get('frame') or '-'}",
                allow_update=True)
        except Exception as exc:                         # noqa: BLE001
            messagebox.showerror("Test case not saved", str(exc))
            return
        case = result["case"]
        item["test_case"] = {"case_id": case["case_id"], "status": case["status"],
                             "images": count}
        self._render_pending()
        if case["status"] == evidence.CONFIRMED:
            state_text = "confirmed ground truth"
        else:
            state_text = "unverified draft"
        action = "Updated" if result.get("duplicate") else "Saved"
        shot_text = "1 screenshot" if count == 1 else f"{count} screenshots"
        self.review_status.configure(
            text=f"{action} test case {case['case_id']} ({state_text}, {shot_text}) "
                 f"in {evidence.evidence_dir()}")

    def generate_m1_report(self):
        """Score confirmed M1 test cases without AI and show the report."""
        if self._m1_busy:
            return
        self._m1_busy = True
        self.m1_button.configure(state="disabled")
        self.review_status.configure(text="Scoring confirmed M1 test cases (no AI)...")
        self.record_status.configure(text="Scoring saved M1 test cases. Only confirmed cases count.")
        threading.Thread(target=self._m1_worker, daemon=True).start()

    def _m1_worker(self):
        try:
            result = m1score.score_cases()
            paths_written = m1score.write_report(result)
            self.queue.put({"kind": "m1-report", "result": result, "paths": paths_written})
        except Exception as exc:                         # noqa: BLE001
            self.queue.put({"kind": "m1-error", "text": f"{type(exc).__name__}: {exc}"})

    def _show_m1_report(self, result: dict, paths_written: dict):
        window = tk.Toplevel(self)
        window.title("M1 accuracy report")
        window.geometry("780x560")
        window.configure(bg=widgets.BG)
        text = tk.Text(window, bg=widgets.BG_CARD, fg=widgets.FG, wrap="word",
                       font=("Consolas", 9))
        text.pack(fill="both", expand=True, padx=8, pady=8)
        text.insert("end", m1score.summary_text(result))
        text.insert("end", f"\n\nSaved report:\n  {paths_written['md']}\n  {paths_written['json']}\n")
        text.configure(state="disabled")

    def approve_selected(self):
        if not self.selected_item:
            messagebox.showinfo("Nothing selected", "Select a screen in the pending list first.")
            return
        self._approve([self.selected_item])

    def approve_all(self):
        items = [item for item in self.pending if item.get("records")]
        if not items:
            messagebox.showinfo("Nothing to save", "No pending screen has records yet.")
            return
        self._approve(items)

    def _approve(self, items: list[dict]):
        total = {"added": 0, "updated": 0, "stale": 0}
        for item in items:
            result = intel.add(self.app.campaign_id, item.get("records", []),
                               session=item.get("session", ""), source=item.get("path", ""))
            for key in total:
                total[key] += result[key]
            item["status"] = "saved"
        self.pending = [item for item in self.pending if item.get("status") != "saved"]
        self.selected_item = None
        self.record_tree.delete(*self.record_tree.get_children())
        self._render_pending()
        self.refresh_campaign()
        self.app.refresh_from_intel()
        self.review_status.configure(
            text=f"Saved {total['added']} new records, updated {total['updated']}, "
                 f"marked {total['stale']} older value(s) stale.")

    def discard_selected(self):
        if not self.selected_item:
            return
        self.pending = [item for item in self.pending if item is not self.selected_item]
        self.selected_item = None
        self._render_pending()
        self.record_tree.delete(*self.record_tree.get_children())
        self.preview.configure(image="", text="Select an item to see the screenshot.")

    def analyse_with_ai(self):
        if not self.selected_item:
            messagebox.showinfo("Nothing selected", "Select a screen first.")
            return
        item = self.selected_item
        if item.get("analysing"):
            return
        item["analysing"] = True
        settings = self.app.settings

        def work():
            try:
                result = collect.vision_records(
                    item, self.app.client, settings.vision_model,
                    num_ctx=settings.vision_num_ctx,
                    keep_loaded=settings.keep_model_loaded,
                    image_width=settings.vision_image_width)
                item["records"] = (item.get("records") or []) + result["records"]
                item["status"] = "pending" if item["records"] else "nothing readable"
                text = f"AI read {len(result['records'])} record(s)."
                if result.get("error"):
                    text += f" {result['error']}"
                self.queue.put({"kind": "progress", "text": text})
                self.queue.put({"kind": "refresh-item", "item": item})
            except Exception as exc:                         # noqa: BLE001
                self.queue.put({"kind": "progress", "text": f"AI read failed: {exc}"})
            finally:
                item["analysing"] = False

        threading.Thread(target=work, daemon=True).start()
        self.review_status.configure(text="The local vision model is reading this screen...")

    # ------------------------------------------------------------ live recon

    @property
    def live(self):
        """The one shared LiveRecon engine owned by the main application."""
        override = getattr(self, "_live_override", None)
        if override is not None:
            return override
        return getattr(self.app, "recon_engine", None)

    @live.setter
    def live(self, value):
        # Only tests and legacy callers assign this directly; normal operation
        # always uses app.recon_engine.
        self._live_override = value

    def start_live(self):
        window = self._chosen_window()
        if window is None:
            return
        try:
            interval = min(10.0, max(0.5, float(self.live_interval_var.get() or 1.0)))
        except ValueError:
            interval = 1.0
        ok = self.app.start_live_monitoring(window=window, interval=interval)
        if not ok:
            return
        self.record_status.configure(
            text="Live reconnaissance started. It reads screens and saves provisional records. "
                 "No clicks are sent.")
        self.sync_live()

    def pause_live(self):
        if self.app.pause_live_monitoring():
            self.record_status.configure(
                text="Live reconnaissance paused. The analysis already in progress will finish.")
            self.sync_live()

    def resume_live(self):
        if self.app.resume_live_monitoring():
            self.record_status.configure(text="Live reconnaissance resumed.")
            self.sync_live()

    def stop_live(self, silent: bool = False):
        summary = self.app.stop_live_monitoring(silent=silent)
        if summary is not None and not silent:
            self.record_status.configure(
                text=f"Live reconnaissance stopped. {summary.get('analyzed', 0)} frame(s) "
                     f"analysed, {summary.get('provisional_added', 0)} new provisional "
                     f"record(s), {summary.get('conflicts', 0)} conflict(s).")
        if self._alive():
            self.sync_live()
        return summary

    def shutdown_live(self):
        if hasattr(self.app, "shutdown_live_monitoring"):
            self.app.shutdown_live_monitoring()
            return
        if self.live is not None and self.live.running:
            try:
                self.live.stop(timeout=1.5)
            except Exception:                            # noqa: BLE001
                pass

    def _update_live_controls(self, state: str):
        active = state != "off"
        self.live_start_button.configure(state="disabled" if active else "normal")
        self.live_pause_button.configure(state="normal" if state == "observing" else "disabled")
        self.live_resume_button.configure(state="normal" if state == "paused" else "disabled")
        self.live_stop_button.configure(state="normal" if active else "disabled")

    def _on_live_event(self, event: dict):
        # Kept for compatibility; the shared engine reports events to the app.
        self.queue.put({"kind": "live-event", "event": event})

    def sync_live(self, snapshot: dict | None = None):
        """Refresh live controls and labels from the shared engine state."""
        if not self._alive():
            return
        self._refresh_live_panel(snapshot or self._live_snapshot())

    def _live_snapshot(self) -> dict:
        override = getattr(self, "_live_override", None)
        if override is not None:
            try:
                return override.snapshot()
            except Exception:                            # noqa: BLE001
                pass
        if hasattr(self.app, "live_snapshot"):
            try:
                return self.app.live_snapshot()
            except Exception:                            # noqa: BLE001
                pass
        try:
            provisional = intel.provisional_count(self.app.campaign_id)
            conflicts = intel.open_conflict_count(self.app.campaign_id)
        except Exception:                                # noqa: BLE001
            provisional = conflicts = 0
        return {"state": "off", "running": False, "session": "", "screen": "unknown",
                "screen_label": "-", "last_observation": "", "last_success": "",
                "last_success_at": None, "provisional": provisional, "conflicts": conflicts,
                "review_count": 0, "last_read_seconds": None, "vision_active": False,
                "queue_depth": 0, "dropped": 0, "frames_seen": 0, "analyzed": 0,
                "errors": 0, "updates": [], "review_items": [], "elapsed": 0.0}

    def _refresh_live_panel(self, snapshot: dict | None = None):
        snap = snapshot or self._live_snapshot()
        state = snap.get("state", "off")
        state_text = {"off": "Off", "observing": "Observing", "paused": "Paused",
                      "game minimized": "Paused (game minimized)"}.get(state, state)
        screen = snap.get("screen_label") or "-"
        last_read = snap.get("last_read_seconds")
        read_text = f"{last_read:.2f} s" if isinstance(last_read, (int, float)) else "-"
        vision = "on" if snap.get("vision_active") else "off (manual only)"
        self.live_status.configure(
            text=f"{state_text}  |  Screen: {screen}  |  Provisional: {snap.get('provisional', 0)}  "
                 f"|  Conflicts: {snap.get('conflicts', 0)}  |  Review: {snap.get('review_count', 0)}  "
                 f"|  Last read: {read_text}  |  AI vision: {vision}")
        if snap.get("last_success"):
            when = (snap.get("last_success_at") or "")[11:19]
            last = f"{snap['last_success']} at {when}"
        else:
            last = "none yet"
        self.live_last.configure(
            text=f"Last observation: {last}  |  Session: {snap.get('session') or '-'}  "
                 f"|  Frames seen: {snap.get('frames_seen', 0)}  Analysed: {snap.get('analyzed', 0)}  "
                 f"Dropped: {snap.get('dropped', 0)}")
        self.live_conflicts_button.configure(text=f"Review conflicts ({snap.get('conflicts', 0)})")
        self.live_review_button.configure(text=f"Screens for review ({snap.get('review_count', 0)})")
        self._update_live_controls(state)

    def show_live_review(self):
        snap = self._live_snapshot()
        window = tk.Toplevel(self)
        window.title("Screens for review")
        window.geometry("760x380")
        window.configure(bg=widgets.BG)
        text = tk.Text(window, bg=widgets.BG_CARD, fg=widgets.FG, wrap="word",
                       font=("Consolas", 9))
        text.pack(fill="both", expand=True, padx=8, pady=8)
        items = snap.get("review_items") or []
        if not items:
            text.insert("end", "No screens need review. Unreadable panels and low-confidence "
                               "readings appear here.\n")
        else:
            for item in reversed(items[-20:]):
                when = (datetime.fromtimestamp(item.get("at") or 0).strftime("%H:%M:%S")
                        if item.get("at") else "-")
                text.insert("end", f"{when}  {item.get('label') or item.get('screen')}  "
                                   f"[{item.get('screen')}]  frame {item.get('frame')}\n"
                                   f"    reason: {item.get('reason')}\n"
                                   f"    screenshot: {item.get('path')}\n\n")
        text.configure(state="disabled")
        ttk.Button(window, text="Close", command=window.destroy).pack(pady=(0, 8))

    def show_conflicts(self):
        window = tk.Toplevel(self)
        window.title("Pending conflicts")
        window.geometry("860x460")
        window.configure(bg=widgets.BG)
        rows = intel.conflicts(self.app.campaign_id)
        self._conflict_rows = {str(row["id"]): row for row in rows}
        if not rows:
            tk.Label(window, text="No open conflicts. A conflict appears when a new reading "
                                  "disagrees with confirmed intelligence.",
                     bg=widgets.BG, fg=widgets.FG_DIM, wraplength=760, justify="left").pack(
                fill="x", padx=10, pady=10)
        tree = ttk.Treeview(window, columns=("kind", "subject", "attribute", "confirmed", "new"),
                            show="headings", height=10)
        for column, title, width in (("kind", "Kind", 90), ("subject", "Subject", 140),
                                     ("attribute", "Attribute", 100),
                                     ("confirmed", "Confirmed", 140), ("new", "New reading", 140)):
            tree.heading(column, text=title)
            tree.column(column, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=8, pady=8)
        for row in rows:
            tree.insert("", "end", iid=str(row["id"]), values=(
                row["kind"], row["subject"], row["attribute"], row["confirmed_value"],
                row["new_value"]))
        self.conflict_tree = tree
        bar = tk.Frame(window, bg=widgets.BG)
        bar.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(bar, text="Close", command=window.destroy).pack(side="right")
        if rows:
            ttk.Button(bar, text="Accept new value",
                       command=lambda: self._resolve_selected_conflict(True, window)).pack(
                side="right", padx=6)
            ttk.Button(bar, text="Keep confirmed",
                       command=lambda: self._resolve_selected_conflict(False, window)).pack(
                side="right")

    def _resolve_selected_conflict(self, accept_new: bool, window):
        tree = self.conflict_tree
        selection = tree.selection() if tree is not None else ()
        if not selection:
            messagebox.showinfo("Conflicts", "Select a conflict first.", parent=window)
            return
        conflict = self._conflict_rows.get(selection[0])
        if not conflict:
            return
        choice = (f"Replace the confirmed value {conflict['confirmed_value']!r} with the new "
                  f"reading {conflict['new_value']!r}?" if accept_new else
                  f"Keep the confirmed value {conflict['confirmed_value']!r} and reject the new "
                  f"reading {conflict['new_value']!r}?")
        if not messagebox.askokcancel("Resolve conflict", choice, parent=window):
            return
        try:
            intel.resolve_conflict(int(conflict["id"]), accept_new)
        except Exception as exc:                         # noqa: BLE001
            messagebox.showerror("Conflicts", str(exc), parent=window)
            return
        window.destroy()
        self.refresh_campaign()
        self.app.refresh_from_intel()
        self.review_status.configure(
            text="Conflict resolved: " + ("new value confirmed." if accept_new
                                          else "confirmed value kept."))
        if self._alive():
            self._refresh_live_panel()

    # ------------------------------------------------------------------- views

    def refresh_campaign(self):
        self.campaign_tree.delete(*self.campaign_tree.get_children())
        rows = intel.records(self.app.campaign_id, limit=800)
        for row in rows:
            if row["source"] and Path(row["source"]).exists() and row["id"] % 1 == 0:
                pass
            state = intel.display_status(row)
            self.campaign_tree.insert("", "end", iid=str(row["id"]), values=(
                row["kind"], row["subject"], row["value"] or "", f"{row['confidence']:.0%}",
                row["observed_at"][:16].replace("T", " "), state))
        self.refresh_history()
        self.refresh_missing()

    def refresh_history(self):
        self.history_tree.delete(*self.history_tree.get_children())
        for row in intel.sessions(self.app.campaign_id):
            self.history_tree.insert("", "end", values=(
                row["session"] or "-", (row["started"] or "")[:16].replace("T", " "),
                row["records"], row["screens"]))

    def refresh_missing(self):
        self.missing_tree.delete(*self.missing_tree.get_children())
        summary = intel.completeness(self.app.campaign_id)
        self.completeness.configure(
            text=f"Intelligence coverage: {summary['percent']}% - {summary['basis']}")
        for group in summary["groups"]:
            self.missing_tree.insert("", "end", values=(
                group["label"],
                {"missing": "missing", "outdated": "outdated", "fresh": "fresh"}[group["state"]],
                group["action"]))

    def show_history(self):
        selection = self.campaign_tree.selection()
        if not selection:
            return
        subject = None
        for row in self.campaign_tree.item(selection[0], "values"):
            if row and row != "None":
                subject = row
                break
        if subject is None:
            return
        rows = intel.history(self.app.campaign_id, subject)
        window = tk.Toplevel(self)
        window.title(f"History - {subject}")
        window.geometry("640x420")
        window.configure(bg=widgets.BG)
        text = tk.Text(window, bg=widgets.BG_CARD, fg=widgets.FG, wrap="word",
                       font=("Consolas", 9))
        text.pack(fill="both", expand=True, padx=8, pady=8)
        for row in rows:
            text.insert("end", f"{row['observed_at'][:16].replace('T', ' ')}  "
                               f"{'STALE' if row['stale'] else 'current':8}  "
                               f"{row['kind']}/{row['attribute'] or '-'}: {row['value']}\n")
        text.configure(state="disabled")

    def mark_stale(self):
        count = intel.mark_old_stale(self.app.campaign_id, older_than_days=14)
        self.refresh_campaign()
        self.review_status.configure(text=f"Marked {count} old record(s) as possibly outdated.")

    # ------------------------------------------------------------------ events

    def _on_destroy(self, _event=None):
        for job in self._jobs:
            try:
                self.after_cancel(job)
            except (tk.TclError, ValueError):
                pass
        if getattr(self, "live", None) is not None and self.live.running:
            try:
                self.live.stop(timeout=0.5)
            except Exception:                            # noqa: BLE001
                pass
        self._jobs.clear()

    def _alive(self) -> bool:
        try:
            return bool(self.winfo_exists())
        except tk.TclError:
            return False

    def _drain(self):
        if not self._alive():
            return
        try:
            while True:
                message = self.queue.get_nowait()
                if message.get("kind") == "live-event":
                    event = message.get("event") or {}
                    if event.get("kind") == "observation" and (
                            event.get("added") or event.get("matched") or event.get("conflicts")):
                        self._live_refresh_at = time.time() + 0.8
                    continue
                kind = message.get("kind")
                if kind == "progress":
                    self.review_status.configure(text=message["text"])
                    self.record_status.configure(text=message["text"])
                elif kind == "item":
                    self._add_item(message["item"])
                elif kind == "done":
                    self.processing = False
                    self.cancel_button.configure(state="disabled")
                    self.record_status.configure(text=message["text"])
                    self.review_status.configure(text=message["text"])
                    self.tabs.select(0)
                    self.app.refresh_from_intel()
                elif kind == "refresh-item":
                    self._render_pending()
                    if self.selected_item is message.get("item"):
                        self._select_pending()
                elif kind == "m1-report":
                    self._m1_busy = False
                    self.m1_button.configure(state="normal")
                    result = message["result"]
                    if result.get("cases_scored"):
                        status = (f"M1 report ready: {result['cases_scored']} confirmed case(s), "
                                  f"{result['cases_skipped_drafts']} draft(s) skipped.")
                    else:
                        status = "M1 report ready: no confirmed test cases yet."
                    self.review_status.configure(text=status)
                    self.record_status.configure(text=status)
                    self._show_m1_report(result, message["paths"])
                elif kind == "m1-error":
                    self._m1_busy = False
                    self.m1_button.configure(state="normal")
                    self.review_status.configure(text=f"M1 report failed: {message['text']}")
                    messagebox.showerror("M1 report", message["text"], parent=self)
        except queue.Empty:
            pass
        if self._alive():
            self._jobs = [job for job in self._jobs if job]
            self._jobs.append(self.after(200, self._drain))

    def _tick(self):
        if not self._alive():
            return
        self._refresh_live_panel()
        if self._live_refresh_at and time.time() >= self._live_refresh_at:
            self._live_refresh_at = 0.0
            self.refresh_campaign()
            self.app.refresh_from_intel()
        if self.recorder and self.recorder.running:
            status = self.recorder.status()
            self.record_status.configure(
                text=f"Recording  {status['elapsed']:5.0f}s   frames kept {status['frames']:3d}   "
                     f"changes {status['changes']:3d}   skipped duplicates {status['duplicates']:3d}   "
                     f"storage {human_bytes(status['bytes'])}   window {status['window'][:48]}")
        self._jobs.append(self.after(700, self._tick))
