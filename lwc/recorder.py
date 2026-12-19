"""Lightweight screen collection for Intelligence Recording.

The recorder never runs a model. It captures the selected window, throws away
frames that look the same and keeps the rest on disk. All analysis happens after
you press Stop, so the game keeps its frame rate.

It only reads pixels from the selected window. It never clicks, scrolls, sends
keys, reads game memory or touches the game client.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

from . import capture

MAX_BYTES = 350 * 1024 * 1024      # stop keeping frames after ~350 MB


def dhash(image: Image.Image, size: int = 8) -> int:
    """64-bit difference hash. Similar pictures give similar hashes."""
    small = image.convert("L").resize((size + 1, size), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())
    bits = 0
    for row in range(size):
        base = row * (size + 1)
        for column in range(size):
            bits = (bits << 1) | (1 if pixels[base + column] > pixels[base + column + 1] else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def is_duplicate(a: int, b: int, limit: int = 3) -> bool:
    """Two frames with a hash distance of 3 or less count as the same screen."""
    return hamming(a, b) <= limit


class Recorder:
    """Collect changed frames from one window, off the UI thread."""

    def __init__(self, window, root: Path, interval: float = 1.0,
                 change_limit: int = 3, max_frames: int = 300, max_bytes: int = MAX_BYTES,
                 on_change=None, auto_pause_minimized: bool = False):
        self.window = window
        self.root = Path(root)
        self.interval = max(0.4, float(interval))
        self.change_limit = max(0, int(change_limit))
        self.max_frames = max(10, int(max_frames))
        self.max_bytes = max_bytes
        self.on_change = on_change
        self.auto_pause_minimized = bool(auto_pause_minimized)
        self.paused = False
        self.minimized = False
        self.pause_skips = 0
        self.minimized_skips = 0
        self.session = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.folder = self.root / self.session
        self.frames: list[dict] = []
        self.captures = 0
        self.duplicates = 0
        self.errors = 0
        self.inactive_skips = 0
        self.inactive = False
        self.failed_captures = 0
        self.bytes = 0
        self.started_at = 0.0
        self._last_hash: int | None = None
        self._last_image: Image.Image | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ control

    def start(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.started_at = time.time()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="lwc-recorder", daemon=True)
        self._thread.start()

    def pause(self) -> None:
        """Stop capturing for now. The loop stays idle until resume()."""
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def stop(self, timeout: float = 6.0) -> dict:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        self._write_index()
        return self.summary()

    def cancel(self) -> dict:
        """Stop and delete the frames of this session."""
        summary = self.stop()
        for frame in self.frames:
            Path(frame["path"]).unlink(missing_ok=True)
        try:
            marker = self.folder / "index.json"
            marker.unlink(missing_ok=True)
            self.folder.rmdir()
        except OSError:
            pass
        summary["cancelled"] = True
        return summary

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # --------------------------------------------------------------------- loop

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.paused:
                self.pause_skips += 1
                self._stop.wait(min(0.25, self.interval))
                continue
            if self.auto_pause_minimized and capture.is_minimized(self.window):
                self.minimized = True
                self.minimized_skips += 1
                self._stop.wait(min(0.25, self.interval))
                continue
            self.minimized = False
            title = capture.current_title(self.window)
            if not capture.is_game_title(title):
                self.inactive = True
                self.inactive_skips += 1
                self._stop.wait(min(0.6, max(0.25, self.interval)))
                continue
            self.inactive = False
            started = time.time()
            try:
                self._capture_once()
            except Exception:
                self.errors += 1
                self.failed_captures += 1
            wait = self.interval - (time.time() - started)
            if wait > 0:
                self._stop.wait(wait)

    def _capture_once(self) -> None:
        image, method = capture.capture_window(self.window)
        self.captures += 1
        if image.width < 64 or image.height < 64:
            return
        digest = dhash(image)
        if self._last_hash is not None and is_duplicate(digest, self._last_hash, self.change_limit):
            self.duplicates += 1
            return
        if self._last_image is not None and self._last_image.size == image.size:
            box = capture.changed_box(self._last_image, image, threshold=18, padding=24)
            while_reading = box
        else:
            box = None
            while_reading = None
        index = len(self.frames) + 1
        path = self.folder / f"frame-{index:04d}.jpg"
        image.convert("RGB").save(path, "JPEG", quality=82, optimize=True)
        size = path.stat().st_size
        self.bytes += size
        self.frames.append({
            "index": index, "path": str(path), "at": time.time() - self.started_at,
            "hash": digest, "change_box": while_reading, "method": method,
            "bytes": size, "size": [image.width, image.height],
        })
        self._last_hash = digest
        self._last_image = image
        if self.on_change is not None:
            try:
                self.on_change(dict(self.frames[-1]))
            except Exception:                    # noqa: BLE001 - a bad listener must not stop capture
                self.errors += 1
        if len(self.frames) >= self.max_frames or self.bytes >= self.max_bytes:
            self._stop.set()

    # ------------------------------------------------------------------ reports

    def status(self) -> dict:
        return {
            "running": self.running,
            "session": self.session,
            "window": self.window.label() if self.window else "none",
            "elapsed": round(time.time() - self.started_at, 1) if self.started_at else 0.0,
            "captures": self.captures,
            "frames": len(self.frames),
            "changes": max(0, len(self.frames) - 1),
            "duplicates": self.duplicates,
            "errors": self.errors,
            "failed_captures": self.failed_captures,
            "inactive_skips": self.inactive_skips,
            "inactive": self.inactive,
            "window_title": capture.current_title(self.window),
            "bytes": self.bytes,
            "folder": str(self.folder),
            "paused": self.paused,
            "minimized": self.minimized,
            "limit_reached": self.stop_signal_reached(),
        }

    def stop_signal_reached(self) -> bool:
        return len(self.frames) >= self.max_frames or self.bytes >= self.max_bytes

    def summary(self) -> dict:
        return {
            "session": self.session, "frames": [dict(f) for f in self.frames],
            "captures": self.captures, "kept": len(self.frames), "duplicates": self.duplicates,
            "errors": self.errors, "failed_captures": self.failed_captures,
            "inactive_skips": self.inactive_skips, "bytes": self.bytes,
            "folder": str(self.folder),
            "elapsed": round((time.time() - self.started_at) if self.started_at else 0, 1),
        }

    def _write_index(self) -> None:
        try:
            (self.folder / "index.json").write_text(
                json.dumps(self.summary(), indent=2), encoding="utf-8")
        except OSError:
            pass


def human_bytes(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"
