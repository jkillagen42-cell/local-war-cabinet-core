"""Shared Tk helpers and the dark theme."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

BG = "#151a21"
BG_ALT = "#1c242e"
BG_CARD = "#212b36"
FG = "#e6edf3"
FG_DIM = "#9aa7b4"
ACCENT = "#c9a227"
RED = "#e05252"
ORANGE = "#e08b3a"
GREEN = "#4caf7d"
BLUE = "#5aa9e6"

PRIORITY_COLOURS = {
    "Critical": RED,
    "High": ORANGE,
    "Medium": ACCENT,
    "Low": FG_DIM,
}


def apply_theme(root: tk.Misc) -> ttk.Style:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(".", background=BG, foreground=FG, fieldbackground=BG_ALT,
                    bordercolor="#2c3846", lightcolor="#2c3846", darkcolor=BG)
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=BG_CARD, relief="flat")
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Dim.TLabel", background=BG, foreground=FG_DIM)
    style.configure("Card.TLabel", background=BG_CARD, foreground=FG)
    style.configure("CardDim.TLabel", background=BG_CARD, foreground=FG_DIM)
    style.configure("Title.TLabel", background=BG, foreground=ACCENT, font=("Segoe UI Semibold", 13))
    style.configure("Header.TLabel", background=BG_CARD, foreground=ACCENT,
                    font=("Segoe UI Semibold", 11))
    style.configure("TButton", background=BG_ALT, foreground=FG, borderwidth=0, padding=(9, 5))
    style.map("TButton", background=[("active", "#2b3846"), ("disabled", "#1a2129")],
              foreground=[("disabled", "#5c6874")])
    style.configure("Accent.TButton", background=ACCENT, foreground="#1a1408")
    style.map("Accent.TButton", background=[("active", "#dcb43a")])
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", background=BG_ALT, foreground=FG_DIM, padding=(12, 6))
    style.map("TNotebook.Tab", background=[("selected", BG_CARD)], foreground=[("selected", FG)])
    style.configure("Treeview", background=BG_ALT, fieldbackground=BG_ALT, foreground=FG,
                    bordercolor="#2c3846", rowheight=22)
    style.configure("Treeview.Heading", background=BG_CARD, foreground=ACCENT, relief="flat")
    style.map("Treeview", background=[("selected", "#33465a")])
    style.configure("TEntry", fieldbackground=BG_ALT, foreground=FG, insertcolor=FG)
    style.configure("TCombobox", fieldbackground=BG_ALT, background=BG_ALT, foreground=FG,
                    arrowcolor=FG, selectbackground=BG_ALT, selectforeground=FG)
    style.map("TCombobox",
              fieldbackground=[("readonly", BG_ALT), ("disabled", BG_ALT)],
              foreground=[("readonly", FG), ("disabled", FG_DIM)],
              background=[("readonly", BG_ALT), ("active", BG_CARD)])
    style.configure("TCheckbutton", background=BG, foreground=FG)
    style.map("TCheckbutton", background=[("active", BG)])
    style.configure("TScale", background=BG)
    style.configure("TLabelframe", background=BG, foreground=ACCENT, bordercolor="#2c3846")
    style.configure("TLabelframe.Label", background=BG, foreground=ACCENT)
    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=BG_ALT)
    return style


class Card(tk.Frame):
    """Simple card container with a title row."""

    def __init__(self, master, title: str = "", **kwargs):
        super().__init__(master, bg=BG_CARD, highlightthickness=1,
                         highlightbackground="#2c3846", **kwargs)
        self.body = self
        if title:
            header = tk.Frame(self, bg=BG_CARD)
            header.pack(fill="x", padx=10, pady=(8, 2))
            tk.Label(header, text=title, bg=BG_CARD, fg=ACCENT,
                     font=("Segoe UI Semibold", 10), anchor="w").pack(side="left")
            self.header = header


class ScrollFrame(tk.Frame):
    """Vertically scrollable frame."""

    def __init__(self, master, bg=BG):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.inner.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.bind("<Configure>", self._resize)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.bind("<Enter>", lambda e: self._bind_wheel(True))
        self.canvas.bind("<Leave>", lambda e: self._bind_wheel(False))

    def _resize(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)

    def _bind_wheel(self, on: bool):
        if on:
            self.canvas.bind_all("<MouseWheel>", self._wheel)
        else:
            self.canvas.unbind_all("<MouseWheel>")

    def _wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")


def text_block(master, height: int = 4, bg=BG_CARD) -> tk.Text:
    """A scrollable text area. The height request stays small so the widget fills
    exactly the space its card is given instead of pushing into the next card."""
    frame = tk.Frame(master, bg=bg)
    widget = tk.Text(frame, height=height, bg=bg, fg=FG, insertbackground=FG,
                     relief="flat", wrap="word", font=("Segoe UI", 9), highlightthickness=0)
    bar = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
    widget.configure(yscrollcommand=bar.set)
    widget.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")
    frame.pack(fill="both", expand=True)
    widget.frame = frame
    return widget


def set_text(widget: tk.Text, value: str) -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", value)
    widget.configure(state="normal")
