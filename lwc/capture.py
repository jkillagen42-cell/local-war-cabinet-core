"""Window enumeration and window-specific screen capture (Windows, read-only).

Nothing here injects into a process, hooks a client or sends input. It takes a
picture of a window that the user already sees, and nothing else.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageGrab

from .paths import captures_dir

user32 = gdi32 = kernel32 = None
if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def _require_windows() -> None:
    if os.name != "nt" or user32 is None:
        raise RuntimeError("Window capture is only available on Windows. "
                           "The training worker runs without screen capture on Linux.")

PW_RENDERFULLCONTENT = 0x00000002
DIB_RGB_COLORS = 0
BI_RGB = 0

GAME_HINTS = ("call of war", "callofwar", "supremacy", "bytro", "steam", "chrome", "edge", "firefox", "opera", "brave")


@dataclass
class WindowInfo:
    handle: int
    title: str
    process: str
    rect: tuple[int, int, int, int]

    @property
    def size(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return max(0, right - left), max(0, bottom - top)

    def label(self) -> str:
        width, height = self.size
        return f"{self.title[:60]}  [{self.process}]  {width}x{height}"


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


def _process_name(hwnd: int) -> str:
    _require_windows()
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return "?"
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return f"pid {pid.value}"
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return f"pid {pid.value}"
    finally:
        kernel32.CloseHandle(handle)


def list_windows() -> list[WindowInfo]:
    """Visible top-level windows that have a title and a usable size."""
    _require_windows()
    result: list[WindowInfo] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        rect = wt.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        box = (rect.left, rect.top, rect.right, rect.bottom)
        if box[2] - box[0] < 200 or box[3] - box[1] < 150:
            return True
        result.append(WindowInfo(int(hwnd), title, _process_name(hwnd), box))
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    result.sort(key=lambda w: (not any(h in (w.title + w.process).lower() for h in GAME_HINTS), w.title.lower()))
    return result


TITLE_HINTS = ("call of war", "callofwar", "supremacy 1914", "supremacy1914")


def current_title(window) -> str:
    """The window title right now, read-only. Empty when it cannot be read."""
    fallback = str(getattr(window, "title", "") or "")
    handle = int(getattr(window, "handle", 0) or 0)
    if os.name != "nt" or user32 is None or handle <= 0:
        return fallback
    try:
        length = int(user32.GetWindowTextLengthW(handle))
        if length <= 0:
            return fallback
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buf, length + 1)
        return str(buf.value or fallback)
    except Exception:                      # noqa: BLE001 - a closed window has no title
        return fallback


def is_game_title(title) -> bool:
    """True when the title names Call of War or Supremacy 1914, or is unknown."""
    text = str(title or "").strip().lower()
    if not text:
        return True                        # do not skip capture when the title cannot be read
    return any(hint in text for hint in TITLE_HINTS)


def _capture_printwindow(hwnd: int, width: int, height: int) -> Image.Image | None:
    _require_windows()
    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        return None
    mfc_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    gdi32.SelectObject(mfc_dc, bitmap)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height        # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    buffer = ctypes.create_string_buffer(width * height * 4)
    ok = user32.PrintWindow(hwnd, mfc_dc, PW_RENDERFULLCONTENT)
    image = None
    if ok:
        gdi32.GetDIBits(mfc_dc, bitmap, 0, height, buffer, ctypes.byref(bmi), DIB_RGB_COLORS)
        image = Image.frombuffer("RGB", (width, height), buffer, "raw", "BGRX", 0, 1)

    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mfc_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)
    if image and _mostly_black(image):
        return None
    return image


def _capture_screen_crop(rect: tuple[int, int, int, int]) -> Image.Image:
    left, top, right, bottom = rect
    return ImageGrab.grab(bbox=(left, top, right, bottom))


def _mostly_black(image: Image.Image, sample: int = 4000) -> bool:
    small = image.convert("L").resize((64, 36))
    data = small.tobytes()
    nonzero = sum(1 for value in data[:sample] if value > 6)
    return nonzero < len(data[:sample]) * 0.01


def is_minimized(window) -> bool:
    """True when the selected window is minimised (read-only window state check)."""
    method = getattr(window, "is_minimized", None)
    if callable(method):
        try:
            return bool(method())
        except Exception:                  # noqa: BLE001 - a fake or closed source is not minimised
            return False
    try:
        return bool(user32.IsIconic(int(window.handle)))
    except Exception:                      # noqa: BLE001 - a fake or closed window is not minimised
        return False


def window_rect(window: WindowInfo) -> tuple[int, int, int, int] | None:
    """Current screen rectangle of a window, or None for a fake/closed window."""
    try:
        rect = wt.RECT()
        if user32.GetWindowRect(int(window.handle), ctypes.byref(rect)):
            box = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
            if box[2] - box[0] >= 32 and box[3] - box[1] >= 32:
                return box
    except Exception:                      # noqa: BLE001 - fake or closed window
        pass
    return None


def capture_window(window) -> tuple[Image.Image, str]:
    """Return (image, method). PrintWindow first, screen crop as fallback.

    A CaptureSource can be passed directly; it owns its own grab strategy.
    """
    grab = getattr(window, "grab", None)
    if callable(grab):
        return grab()
    current = window_rect(window) or window.rect
    width = current[2] - current[0]
    height = current[3] - current[1]
    if width < 32 or height < 32:
        raise ValueError("Window is too small to capture.")
    image = _capture_printwindow(window.handle, width, height)
    if image is not None:
        return image, "PrintWindow"
    return _capture_screen_crop(current), "screen crop"


def client_rect(window: WindowInfo) -> tuple[int, int, int, int] | None:
    """Screen rectangle of a window's client area, excluding frame and title bar."""
    try:
        hwnd = int(window.handle)
        rect = wt.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        width = int(rect.right - rect.left)
        height = int(rect.bottom - rect.top)
        if width < 32 or height < 32:
            return None
        point = wt.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
            return None
        return (int(point.x), int(point.y), int(point.x + width), int(point.y + height))
    except Exception:                      # noqa: BLE001 - a fake or closed window has no client area
        return None


def capture_client_area(window: WindowInfo) -> tuple[Image.Image, str]:
    """Capture only the client area of a window.

    PrintWindow is tried first and cropped to the client rectangle. If that is
    unavailable, a screen crop of the client rectangle is used. For a browser
    app window (Chrome or Edge) this excludes the title bar and borders; for a
    normal browser window the browser-drawn tabs and address bar are still
    inside the client area.
    """
    rect = client_rect(window)
    if rect is None:
        raise ValueError("Window client area is too small to capture.")
    current = window_rect(window) or window.rect
    width = current[2] - current[0]
    height = current[3] - current[1]
    client_width = rect[2] - rect[0]
    client_height = rect[3] - rect[1]
    full = _capture_printwindow(window.handle, width, height)
    if full is not None:
        left = max(0, rect[0] - current[0])
        top = max(0, rect[1] - current[1])
        right = min(full.width, left + client_width)
        bottom = min(full.height, top + client_height)
        if right - left >= 32 and bottom - top >= 32:
            cropped = full.crop((left, top, right, bottom))
            if not _mostly_black(cropped):
                return cropped, "PrintWindow client"
    image = _capture_screen_crop(rect)
    if image.width < 32 or image.height < 32:
        raise ValueError("Window client area is too small to capture.")
    return image, "screen crop client"


class CaptureSource:
    """Common interface for anything LiveRecon can capture.

    A source exposes label(), size, grab() and is_minimized(). Existing
    WindowInfo objects still work unchanged through the capture module helpers.
    """

    def label(self) -> str:
        raise NotImplementedError

    def current_title(self) -> str:
        window = getattr(self, "window", None)
        return current_title(window) if window is not None else ""

    @property
    def size(self) -> tuple[int, int]:
        raise NotImplementedError

    def grab(self) -> tuple[Image.Image, str]:
        raise NotImplementedError

    def is_minimized(self) -> bool:
        raise NotImplementedError


class WindowCaptureSource(CaptureSource):
    """CaptureSource backed by an existing visible window.

    client_area=True uses the window client rectangle, which removes the frame
    and title bar. Browser app windows (Chrome or Edge) have no browser-drawn
    chrome inside that rectangle, so the captured image is the game page only.
    """

    def __init__(self, window: WindowInfo, client_area: bool = False):
        self.window = window
        self.client_area = bool(client_area)

    @property
    def handle(self) -> int:
        return self.window.handle

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return window_rect(self.window) or self.window.rect

    @property
    def size(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return max(0, right - left), max(0, bottom - top)

    def label(self) -> str:
        width, height = self.size
        return f"{self.window.title[:60]}  [{self.window.process}]  {width}x{height}"

    def current_title(self) -> str:
        return current_title(self.window)

    def grab(self) -> tuple[Image.Image, str]:
        if self.client_area:
            return capture_client_area(self.window)
        return capture_window(self.window)

    def is_minimized(self) -> bool:
        return is_minimized(self.window)


def save_capture(image: Image.Image, tag: str = "capture") -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = captures_dir() / f"{stamp}-{tag}.png"
    image.save(path, "PNG")
    _prune_captures()
    return path


def _prune_captures(keep: int = 120) -> None:
    files = sorted(captures_dir().glob("*.png"))
    for old in files[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass


def fingerprint(image: Image.Image, size: tuple[int, int] = (96, 54)) -> bytes:
    """Small greyscale signature for cheap change detection."""
    return image.convert("L").resize(size).tobytes()


def difference(a: bytes, b: bytes) -> float:
    """Mean absolute difference of two fingerprints (0..255)."""
    if not a or not b or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def should_reuse_cache(last_fingerprint: bytes, new_fingerprint: bytes, threshold: int,
                       age_seconds: float, reuse_seconds: int) -> bool:
    """True when the screen did not change and the last answer is still fresh."""
    if not last_fingerprint or not new_fingerprint:
        return False
    if age_seconds > max(5, reuse_seconds):
        return False
    return difference(last_fingerprint, new_fingerprint) < max(0, threshold)


def changed_box(before: Image.Image, after: Image.Image, threshold: int = 24,
                padding: int = 40) -> tuple[int, int, int, int] | None:
    """Bounding box of the pixels that changed between two captures.

    Used to re-read only the part of the screen that moved. Returns None when the
    images have different sizes or nothing changed enough to matter.
    """
    if before.size != after.size:
        return None
    small_before = before.convert("L")
    small_after = after.convert("L")
    width, height = small_before.size
    step = 4
    min_x, min_y, max_x, max_y = width, height, -1, -1
    before_bytes = small_before.tobytes()
    after_bytes = small_after.tobytes()
    for y in range(0, height, step):
        row = y * width
        for x in range(0, width, step):
            index = row + x
            if abs(before_bytes[index] - after_bytes[index]) >= threshold:
                min_x, max_x = min(min_x, x), max(max_x, x)
                min_y, max_y = min(min_y, y), max(max_y, y)
    if max_x < 0:
        return None
    left = max(0, min_x - padding)
    top = max(0, min_y - padding)
    right = min(width, max_x + padding)
    bottom = min(height, max_y + padding)
    if right - left < 80 or bottom - top < 60:
        return None
    return left, top, right, bottom
