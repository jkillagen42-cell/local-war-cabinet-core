"""CPU map recognition: viewport, province labels, unit counters and top bar.

This module reads the strategic map without a vision model. It uses Pillow for
image preparation and Tesseract for small OCR regions only:

1. Find the real game content and remove empty capture borders.
2. Read each top-bar value box. A value with "/capacity" is split into
   stockpile and capacity.
3. Read province labels from map words and dark spaced labels.
4. Find small counter badges (light plates and coloured badges), read the
   visible number, and keep the approximate position.
5. Associate a counter with a province only when the label is close enough.

Uncertain values are rejected and returned in the "rejected" lists for audit.
No value is guessed, and unit type/owner are never invented.
"""
from __future__ import annotations

import copy
import difflib
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytesseract
from PIL import Image, ImageOps

from . import ocr

# Layout reference: the real gameplay captures are 1286x1059 after the empty
# right border is removed. All layout boxes scale from this reference.
REF_W = 1286.0
REF_H = 1059.0

# Bounded default number of Tesseract jobs that may run at the same time for one
# map read. More workers shorten wall time; total CPU work stays about the same.
DEFAULT_OCR_WORKERS = max(1, min(4, os.cpu_count() or 1))


class MapReadCache:
    """Small bounded cache for unchanged map views and single OCR calls.

    A live engine keeps one cache. Identical crops return the same OCR result, so
    a static top bar costs no new OCR, and a repeated map view skips the label and
    counter scans. Keys include the exact image pixels and OCR configuration.
    Nothing is cached by approximate similarity.
    """

    def __init__(self, max_entries: int = 256, max_views: int = 8):
        self._lock = threading.Lock()
        self._entries: OrderedDict = OrderedDict()
        self._views: OrderedDict = OrderedDict()
        self.max_entries = max(16, int(max_entries))
        self.max_views = max(1, int(max_views))
        self.hits = 0
        self.misses = 0
        self.view_hits = 0

    @staticmethod
    def key_for(image: Image.Image, config: str = "") -> str:
        digest = hashlib.blake2b(digest_size=16)
        digest.update(f"{image.mode}:{image.width}x{image.height}:{config}".encode())
        digest.update(image.tobytes())
        return digest.hexdigest()

    def get_ocr(self, key):
        with self._lock:
            value = self._entries.get(key)
            if value is None:
                self.misses += 1
                return None
            self.hits += 1
            self._entries.move_to_end(key)
            return value

    def put_ocr(self, key, value) -> None:
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def get_view(self, key):
        with self._lock:
            value = self._views.get(key)
            if value is None:
                return None
            self.view_hits += 1
            self._views.move_to_end(key)
            return copy.deepcopy(value)

    def put_view(self, key, value) -> None:
        with self._lock:
            self._views[key] = copy.deepcopy(value)
            self._views.move_to_end(key)
            while len(self._views) > self.max_views:
                self._views.popitem(last=False)


def _cached_data(image: Image.Image, config: str, cache: MapReadCache | None):
    if cache is not None:
        key = ("data", cache.key_for(image, config))
        hit = cache.get_ocr(key)
        if hit is not None:
            return hit
    data = pytesseract.image_to_data(image, config=config,
                                     output_type=pytesseract.Output.DICT)
    if cache is not None:
        cache.put_ocr(key, data)
    return data


def _cached_string(image: Image.Image, config: str, cache: MapReadCache | None) -> str:
    if cache is not None:
        key = ("string", cache.key_for(image, config))
        hit = cache.get_ocr(key)
        if hit is not None:
            return hit
    text = pytesseract.image_to_string(image, config=config)
    if cache is not None:
        cache.put_ocr(key, text)
    return text


def _run_parallel(executor, functions):
    """Run zero-argument callables in order, optionally in a leaf pool."""
    if executor is None or len(functions) <= 1:
        return [fn() for fn in functions]
    futures = [executor.submit(fn) for fn in functions]
    return [future.result() for future in futures]


def _batch_tesseract_pages(images, config: str, mode: str = "txt",
                           tesseract_cmd: str = "tesseract"):
    """Run one Tesseract process on a multi-page TIFF and split the result.

    Many small crop images with the same OCR options are packed into one
    temporary TIFF. Tesseract reads each page independently, so the result for
    each page is the same as a separate launch, without the repeated process
    start cost. Returns a list per page, or None so the caller can fall back.
    """
    if not images:
        return []
    folder = Path(tempfile.mkdtemp(prefix="lwc_mapvis_") )
    try:
        command = ocr.configure(tesseract_cmd)
        tiff = folder / "pages.tif"
        pages = [image if image.mode == "L" else image.convert("L") for image in images]
        pages[0].save(tiff, save_all=True, append_images=pages[1:],
                      compression="tiff_deflate")
        args = [command, str(tiff), "stdout", *shlex.split(config)]
        if mode == "tsv":
            args.append("tsv")
        proc = subprocess.run(args, capture_output=True, text=True, timeout=30,
                              encoding="utf-8", errors="replace",
                              **ocr.hidden_process_kwargs())
        if proc.returncode != 0:
            return None
        if mode == "txt":
            parts = proc.stdout.split("\x0c")
            if len(parts) == len(images) + 1 and not parts[-1].strip():
                parts = parts[:-1]
            if len(parts) != len(images):
                return None
            return parts
        lines = proc.stdout.splitlines()
        if not lines:
            return None
        header = lines[0].split("\t")
        out = [{"text": [], "conf": [], "left": [], "top": [],
                "width": [], "height": []} for _ in images]
        for line in lines[1:]:
            if not line.strip():
                continue
            cols = line.split("\t", len(header) - 1)
            if len(cols) < len(header):
                continue
            row = dict(zip(header, cols))
            try:
                page_index = int(row.get("page_num", "1")) - 1
            except (TypeError, ValueError):
                continue
            if not 0 <= page_index < len(images):
                continue
            bucket = out[page_index]
            for key in ("text", "conf", "left", "top", "width", "height"):
                bucket[key].append(row.get(key, ""))
        return out
    except Exception:                            # noqa: BLE001 - fall back to single calls
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _ocr_data_many(items, tesseract_cmd: str,
                   cache: MapReadCache | None = None) -> list:
    """Run image_to_data style OCR for (image, config) items, with batching."""
    results = [None] * len(items)
    groups: dict = {}
    for index, (image, config) in enumerate(items):
        key = None
        if cache is not None:
            key = ("data", cache.key_for(image, config))
            hit = cache.get_ocr(key)
            if hit is not None:
                results[index] = hit
                continue
        groups.setdefault(config, []).append((index, image, key))
    for config, group in groups.items():
        pages = _batch_tesseract_pages([entry[1] for entry in group], config, "tsv",
                                       tesseract_cmd)
        if pages is None or len(pages) != len(group):
            for index, image, key in group:
                try:
                    data = _cached_data(image, config, cache)
                except Exception:                # noqa: BLE001
                    data = None
                results[index] = data
            continue
        for (index, _image, key), data in zip(group, pages):
            results[index] = data
            if cache is not None and key is not None:
                cache.put_ocr(key, data)
    return results


def _ocr_text_many(items, cache: MapReadCache | None = None,
                   tesseract_cmd: str = "tesseract") -> list[str]:
    """Run image_to_string style OCR for (image, config) items, with batching."""
    results: list = [None] * len(items)
    groups: dict = {}
    for index, (image, config) in enumerate(items):
        key = None
        if cache is not None:
            key = ("string", cache.key_for(image, config))
            hit = cache.get_ocr(key)
            if hit is not None:
                results[index] = hit
                continue
        groups.setdefault(config, []).append((index, image, key))
    for config, group in groups.items():
        pages = _batch_tesseract_pages([entry[1] for entry in group], config, "txt",
                                       tesseract_cmd)
        if pages is None or len(pages) != len(group):
            for index, image, key in group:
                try:
                    text = pytesseract.image_to_string(image, config=config)
                except Exception:                # noqa: BLE001
                    text = ""
                results[index] = text
                if cache is not None and key is not None:
                    cache.put_ocr(key, text)
            continue
        for (index, _image, key), text in zip(group, pages):
            results[index] = text
            if cache is not None and key is not None:
                cache.put_ocr(key, text)
    return [text if text is not None else "" for text in results]


def _data_to_confident(data) -> tuple[str, float]:
    """Turn an image_to_data dictionary into (joined text, confidence 0..1)."""
    if not data:
        return "", 0.0
    tokens = []
    confs = []
    for index, raw in enumerate(data.get("text") or []):
        text = (raw or "").strip()
        if not text:
            continue
        tokens.append(text)
        try:
            conf = float(data["conf"][index])
        except (KeyError, IndexError, TypeError, ValueError):
            conf = -1.0
        confs.append(conf)
    joined = "".join(tokens) if tokens else ""
    if not confs:
        return joined, 0.0
    mean = sum(max(0.0, c) for c in confs) / len(confs) / 100.0
    return joined, round(min(1.0, max(0.0, mean)), 3)

# Top-bar value regions are anchored to the viewport center, not to one screen
# size. Each entry: (slot key, x offset from center, x offset end). The text
# box is found inside the region from bright pixels, so icons and other layout
# changes cannot shift the value. Gold is anchored to the yellow '+' button.
TOP_BAR_SLOT_REGIONS = (
    ("slot_1", -297, -220),
    ("slot_2", -204, -130),
    ("slot_3", -116, -42),
    ("slot_4", -30, 40),
    ("slot_5", 55, 120),
    ("slot_6", 142, 225),
)
TOP_BAR_GOLD_REGION = (-50, -2)
TOP_BAR_PRODUCTION_ROW = (15, 30)
DEFAULT_ASSOCIATION_THRESHOLD = 0.65

# Province names already confirmed from Province Administration panels or real
# map evidence in this project. Roster matches get a small confidence boost and
# a canonical spelling. Truncated fragments are rejected, not expanded.
DEFAULT_KNOWN_PROVINCES = (
    "Bloomington", "Champaign", "Chicago", "Des Moines", "Fergus Falls",
    "Gary", "Glendive", "Jefferson City", "Jonesboro", "Kansas City",
    "Milwaukee", "Norfolk", "Peoria", "Rockford (IL)",
)

STOP_LABEL_WORDS = {
    "province", "morale", "production", "daily", "food", "goods", "metal", "oil",
    "rare", "money", "manpower", "army", "armies", "map", "split", "return",
    "options", "confirm", "cancel", "close", "back", "next", "previous", "more",
    "less", "filters", "items", "war", "peace", "trade", "research", "victory",
    "points", "rank", "ranking", "news", "newspaper", "world", "day", "time",
    "speed", "alliance", "coalition", "nation", "country", "espionage", "report",
    "reports", "stockpile", "stock", "capacity", "player", "governor", "active",
    "queue", "build", "building", "level", "units", "unit", "division",
    "divisions", "combat", "battle", "premium", "gold", "shop", "game",
    "settings", "menu", "home", "profile", "market", "diplomacy", "intelligence",
    "call", "second", "speed",
}

# Two-letter state/province suffixes that appear next to some map labels.
REGION_SUFFIXES = {
    "MN", "IL", "IA", "MO", "WI", "MI", "IN", "OH", "KS", "NE", "ND", "SD",
    "AR", "TN", "KY", "TX", "OK", "CO", "NY", "PA", "VA", "WV", "NC", "SC",
    "GA", "FL", "AL", "MS", "LA", "MT", "WY", "ID", "UT", "AZ", "NM", "NV",
    "OR", "WA", "CA", "ME", "NH", "VT", "MA", "RI", "CT", "NJ", "DE", "MD",
}

_NUMBER = re.compile(r"^(\d+(?:\.\d+)?)([kKmM]?)(?:/(\d+(?:\.\d+)?)([kKmM]?))?$")
_ALPHA_WORD = re.compile(r"^[A-Za-z][A-Za-z'\-\.]*$")
_ALPHA_ONLY = re.compile(r"[^A-Za-z]")
_MULT = {"": 1.0, "k": 1000.0, "m": 1_000_000.0}


# --------------------------------------------------------------------- viewport

def find_viewport(image: Image.Image, darkness: int = 12) -> dict:
    """Find the non-empty content box and describe the removed borders.

    Empty capture borders are solid near-black rows/columns at the edges. They
    are common with window capture (off-screen layout or letterboxing). The
    returned box is inclusive of the content and uses image coordinates.
    """
    rgb = image.convert("RGB")
    grey = rgb.convert("L")
    width, height = grey.size

    def col_has_content(x: int) -> bool:
        return grey.crop((x, 0, x + 1, height)).getextrema()[1] > darkness

    def row_has_content(y: int, left: int, right: int) -> bool:
        return grey.crop((left, y, right, y + 1)).getextrema()[1] > darkness

    left = 0
    right = width
    while left < right and not col_has_content(left):
        left += 1
    while right > left and not col_has_content(right - 1):
        right -= 1
    if left >= right:
        left, right = 0, width

    top = 0
    bottom = height
    while top < bottom and not row_has_content(top, left, right):
        top += 1
    while bottom > top and not row_has_content(bottom - 1, left, right):
        bottom -= 1
    if top >= bottom:
        top, bottom = 0, height

    return {
        "box": [left, top, right, bottom],
        "width": right - left,
        "height": bottom - top,
        "removed": {"left": left, "top": top, "right": width - right,
                    "bottom": height - bottom},
        "image_size": [width, height],
    }


def viewport_image(image: Image.Image) -> tuple[Image.Image, dict]:
    info = find_viewport(image)
    return image.convert("RGB").crop(tuple(info["box"])), info


def map_regions(viewport_size: tuple[int, int]) -> dict:
    """Reference map regions inside the viewport (viewport coordinates)."""
    width, height = viewport_size
    sx = width / REF_W
    sy = height / REF_H
    return {
        "top_bar": (0, max(0, int(26 * sy)), width, max(1, int(68 * sy))),
        "map": (int(52 * sx), max(0, int(70 * sy)), width, height),
        "map_left": int(52 * sx),
        "map_top": max(0, int(70 * sy)),
        "x_scale": sx,
        "y_scale": sy,
    }


def _scaled_box(box, viewport_size) -> tuple[int, int, int, int]:
    width, height = viewport_size
    sx = width / REF_W
    sy = height / REF_H
    return (max(0, int(round(box[0] * sx))), max(0, int(round(box[1] * sy))),
            min(width, int(round(box[2] * sx))), min(height, int(round(box[3] * sy))))


# ----------------------------------------------------------------- top bar

def parse_compact_number(text: str) -> dict | None:
    """Parse '30k', '3.2K', '1.0k/36k', '2,173', or a noisy leading punctuation form."""
    if not text:
        return None
    cleaned = text.strip().replace(" ", "").replace(",", "")
    cleaned = cleaned.lstrip(".,;:'\"`|_-")
    cleaned = cleaned.rstrip(".,;:'\"`|_-")
    cleaned = cleaned.upper().replace("K", "k").replace("M", "m")
    if not cleaned:
        return None
    match = _NUMBER.match(cleaned)
    if not match:
        return None
    stock_raw, stock_suffix, cap_raw, cap_suffix = match.groups()
    stock = float(stock_raw) * _MULT[stock_suffix.lower()]
    capacity = None
    if cap_raw:
        capacity = float(cap_raw) * _MULT[(cap_suffix or "").lower()]
        if capacity <= 0:
            return None
    if stock < 0 or stock > 1_000_000_000:
        return None
    return {"stockpile": stock, "capacity": capacity, "raw": text.strip()}


def _ocr_confident(image: Image.Image, tesseract_cmd: str, psm: int = 7,
                   whitelist: str | None = None, scale: int = 1,
                   invert: bool = False, cache: MapReadCache | None = None) -> tuple[str, float]:
    """Run one small OCR pass and return (text, mean confidence 0..1)."""
    try:
        ocr.configure(tesseract_cmd)
        work = image
        if scale != 1:
            work = work.resize((max(1, work.width * scale), max(1, work.height * scale)),
                               Image.LANCZOS)
        config = f"--psm {int(psm)}"
        if whitelist:
            config += f" -c tessedit_char_whitelist={whitelist}"
        data = _cached_data(work, config, cache)
    except Exception:                            # noqa: BLE001 - callers treat empty as rejected
        return "", 0.0
    return _data_to_confident(data)


def _find_top_bar_plus(rgb: Image.Image) -> tuple[int, int, int, int] | None:
    """Find the yellow '+' button that anchors the top-bar gold value."""
    width, height = rgb.size
    if width < 80 or height < 40:
        return None
    px = rgb.load()
    xs: list[int] = []
    ys: list[int] = []
    y_end = min(height, max(90, int(height * 0.12)))
    for y in range(max(0, int(height * 0.01)), y_end):
        for x in range(int(width * 0.5), width):
            r, g, b = px[x, y]
            if r > 170 and g > 130 and b < 110 and r > g + 15 and g > b + 40:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    counts = Counter(xs)
    cols = sorted(x for x, count in counts.items() if count >= 5)
    runs: list[list[int]] = []
    for x in cols:
        if runs and x - runs[-1][1] <= 2:
            runs[-1][1] = x
        else:
            runs.append([x, x])
    for a, b in runs:
        if not 30 <= b - a + 1 <= 70:
            continue
        yy = [y for x, y in zip(xs, ys) if a <= x <= b]
        if yy and 20 <= max(yy) - min(yy) + 1 <= 45:
            return (a, min(yy), b + 1, max(yy) + 1)
    return None


def _top_bar_text_bbox(rgb: Image.Image, x0: int, x1: int, y0: int, y1: int):
    """Find the widest bright text run in a top-bar value region."""
    width, height = rgb.size
    x0, x1 = max(0, int(x0)), min(width, int(x1))
    y0, y1 = max(0, int(y0)), min(height, int(y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    px = rgb.load()
    cols: list[int] = []
    for x in range(x0, x1):
        count = 0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if min(r, g, b) >= 125 and max(r, g, b) - min(r, g, b) <= 75:
                count += 1
        if count >= 2:
            cols.append(x)
    runs: list[list[int]] = []
    for x in cols:
        if runs and x - runs[-1][1] <= 10:
            runs[-1][1] = x
        else:
            runs.append([x, x])
    runs = [run for run in runs if run[1] - run[0] >= 5]
    if not runs:
        return None
    a, b = max(runs, key=lambda run: run[1] - run[0])
    ys: list[int] = []
    for x in range(a, b + 1):
        for y in range(y0, y1):
            r, g, bb = px[x, y]
            if min(r, g, bb) >= 125 and max(r, g, bb) - min(r, g, bb) <= 75:
                ys.append(y)
    if not ys:
        return None
    return (a, min(ys), b + 1, max(ys) + 1)


def parse_production(text: str) -> float | None:
    """Parse a production indicator such as '+2,131/h'."""
    if not text:
        return None
    cleaned = text.strip().replace(" ", "")
    match = re.match(r"^\+?(\d[\d,]*)/[hH]$", cleaned)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def read_top_bar(image: Image.Image, viewport: dict | None = None,
                 tesseract_cmd: str = "tesseract",
                 viewport_image_obj: Image.Image | None = None,
                 executor=None, cache: MapReadCache | None = None) -> dict:
    """Read top-bar stockpiles, capacities and production indicators.

    The layout is anchored to the viewport center and the yellow '+' button.
    Each value text box is found from bright pixels before OCR. The layout is
    validated first; uncertain values are rejected, not guessed.
    """
    if viewport_image_obj is None:
        if viewport is None:
            rgb, viewport = viewport_image(image)
        else:
            rgb = image.convert("RGB").crop(tuple(viewport["box"]))
    else:
        rgb = viewport_image_obj.convert("RGB")
    vw, vh = rgb.size
    slots: list[dict] = []
    rejected: list[dict] = []
    top_box = map_regions((vw, vh))["top_bar"]
    try:
        ocr.configure(tesseract_cmd)
    except Exception:                            # noqa: BLE001
        pass

    plus = _find_top_bar_plus(rgb)
    if plus is None:
        rejected.append({"slot": "layout", "box": list(top_box), "raw": "",
                         "reason": "top bar layout anchor not found"})
        return {"slots": slots, "rejected": rejected, "box": list(top_box)}
    plus_x0, plus_y0, plus_x1, plus_y1 = plus
    if not (0 <= plus_x0 < plus_x1 <= vw and 0 <= plus_y0 < plus_y1 <= vh):
        rejected.append({"slot": "layout", "box": list(plus), "raw": "",
                         "reason": "top bar layout anchor is outside the viewport"})
        return {"slots": slots, "rejected": rejected, "box": list(top_box)}

    stock_config = "--psm 7 -c tessedit_char_whitelist=0123456789.,kKmM/"
    prod_config = "--psm 7 -c tessedit_char_whitelist=0123456789.,+-/hH"
    stock_jobs: list[dict] = []
    prod_jobs: list[dict] = []
    cx = vw / 2.0

    def add_value_job(key: str, region: tuple[int, int, int, int], is_gold: bool = False):
        x0, x1, y0, y1 = region
        if x0 < 0 or x1 > vw or y0 < 0 or y1 > vh or x1 - x0 < 8:
            rejected.append({"slot": key, "box": [x0, y0, x1, y1], "raw": "",
                             "reason": "layout check failed: value region is outside the viewport"})
            return
        bbox = _top_bar_text_bbox(rgb, x0, x1, y0, y1)
        if bbox is None:
            rejected.append({"slot": key, "box": [x0, y0, x1, y1], "raw": "",
                             "reason": "layout check failed: no value text in expected region"})
            return
        bx0, by0, bx1, by1 = bbox
        box = (max(0, bx0 - 3), max(0, by0 - 3), min(vw, bx1 + 3), min(vh, by1 + 3))
        try:
            crop = ImageOps.autocontrast(rgb.crop(box).convert("L"))
            crop = ImageOps.invert(crop)
            work = crop.resize((max(1, crop.width * 5), max(1, crop.height * 5)),
                               Image.LANCZOS)
        except Exception as exc:                 # noqa: BLE001
            rejected.append({"slot": key, "box": list(box), "raw": "",
                             "reason": f"OCR preparation error: {exc}"})
            return
        stock_jobs.append({"key": key, "box": box, "work": work, "is_gold": is_gold})
        if not is_gold:
            py0 = plus_y0 + TOP_BAR_PRODUCTION_ROW[0]
            py1 = plus_y0 + TOP_BAR_PRODUCTION_ROW[1]
            prod_box = (max(0, bx0 - 2), max(0, py0), min(vw, x1), min(vh, py1))
            if prod_box[2] - prod_box[0] >= 8 and prod_box[3] - prod_box[1] >= 4:
                try:
                    pcrop = ImageOps.autocontrast(rgb.crop(prod_box).convert("L"))
                    pcrop = ImageOps.invert(pcrop)
                    pwork = pcrop.resize((max(1, pcrop.width * 5), max(1, pcrop.height * 5)),
                                         Image.LANCZOS)
                    prod_jobs.append({"key": key, "box": prod_box, "work": pwork})
                except Exception:                # noqa: BLE001 - production is optional
                    pass

    for key, ox0, ox1 in TOP_BAR_SLOT_REGIONS:
        add_value_job(key, (int(round(cx + ox0)), int(round(cx + ox1)),
                            plus_y0 - 4, plus_y0 + 13))
    gx0 = plus_x0 + TOP_BAR_GOLD_REGION[0]
    gx1 = plus_x0 + TOP_BAR_GOLD_REGION[1]
    add_value_job("gold", (gx0, gx1, plus_y0 + 2, plus_y0 + 24), is_gold=True)

    stock_items = [(job["work"], stock_config) for job in stock_jobs]
    datas = _ocr_data_many(stock_items, tesseract_cmd, cache) if stock_items else []
    prod_items = [(job["work"], prod_config) for job in prod_jobs]
    prod_texts = (_ocr_text_many(prod_items, cache, tesseract_cmd)
                  if prod_items else [])
    prod_by_key = {job["key"]: (text or "").strip()
                   for job, text in zip(prod_jobs, prod_texts)}

    for index, job in enumerate(stock_jobs):
        key = job["key"]
        box = job["box"]
        data = datas[index] if index < len(datas) else None
        try:
            text, conf = _data_to_confident(data)
        except Exception as exc:                 # noqa: BLE001
            rejected.append({"slot": key, "box": list(box), "raw": "",
                             "reason": f"OCR error: {exc}"})
            continue
        parsed = parse_compact_number(text)
        if not parsed:
            rejected.append({"slot": key, "box": list(box), "raw": text,
                             "reason": "not a valid resource value"})
            continue
        confidence = conf if conf >= 0.70 else (0.78 if len(parsed["raw"].strip()) >= 2 else 0.65)
        prod_raw = prod_by_key.get(key, "")
        prod_value = parse_production(prod_raw) if not job["is_gold"] else None
        if not job["is_gold"] and prod_raw and prod_value is None:
            rejected.append({"slot": key, "box": list(box), "raw": prod_raw,
                             "reason": "production indicator is not a valid value",
                             "field": "production"})
        parsed.update({
            "slot": key, "box": list(box), "ocr_confidence": conf,
            "confidence": round(confidence, 3),
            "role": "stockpile",
            "resource_name": "gold" if key == "gold" else None,
            "resource_name_confirmed": bool(key == "gold"),
            "production": prod_value,
            "production_raw": prod_raw if not job["is_gold"] else "",
        })
        slots.append(parsed)
    return {"slots": slots, "rejected": rejected, "box": list(top_box)}


def top_bar_records(top: dict, source: str, screen: str = "strategic_map") -> list[dict]:
    """Turn accepted top-bar slots into provisional resource records."""
    out = []
    for slot in top.get("slots", []):
        key = slot["slot"]
        confidence = max(0.65, min(0.95, float(slot.get("confidence", 0.78))))
        index = int(key.split("_")[1]) if key.startswith("slot_") else None
        subject = "gold" if key == "gold" else f"top bar slot {index}"
        note = ("read from a top-bar region by OCR; " +
                ("gold icon slot" if key == "gold" else
                 "resource name is not confirmed from the icon-only slot"))
        data = {"slot": key, "box": slot.get("box"), "raw": slot.get("raw"),
                "role": "stockpile", "resource_name": slot.get("resource_name"),
                "resource_name_confirmed": bool(key == "gold"),
                "production_per_hour": slot.get("production"),
                "production_raw": slot.get("production_raw")}
        out.append({
            "category": "domestic", "kind": "resource", "subject": subject,
            "attribute": "stockpile", "value": f"{slot['stockpile']:,.0f}",
            "numeric": float(slot["stockpile"]), "confidence": confidence,
            "evidence_class": "observed", "source": source, "screen": screen,
            "notes": note, "data": dict(data),
        })
        if slot.get("capacity") is not None:
            out.append({
                "category": "domestic", "kind": "resource", "subject": subject,
                "attribute": "capacity", "value": f"{slot['capacity']:,.0f}",
                "numeric": float(slot["capacity"]), "confidence": confidence,
                "evidence_class": "observed", "source": source, "screen": screen,
                "notes": "capacity shown after '/'; not a stockpile",
                "data": dict(data),
            })
    return out


# ------------------------------------------------------------------- labels

def _title_name(raw: str) -> str:
    words = [word for word in re.split(r"\s+", raw.strip()) if word]
    cleaned = []
    for word in words:
        word = word.strip("()[]{}.,;:!?\"'")
        if not word:
            continue
        cleaned.append(word.capitalize() if word.isupper() else word[:1].upper() + word[1:])
    return " ".join(cleaned)


def _strip_region_suffix(name: str, raw_words: list[str]) -> tuple[str, bool]:
    """Remove a trailing two-letter state code when it is separate from the name."""
    words = name.split()
    if len(words) > 1 and words[-1].upper() in REGION_SUFFIXES and \
            raw_words and raw_words[-1].strip("()[].,").upper() in REGION_SUFFIXES:
        return " ".join(words[:-1]), True
    return name, False


def _normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _fragment_match(name: str, roster) -> str | None:
    """Return a roster name when this label is only a shorter fragment of it."""
    candidate = _normalize_name(name)
    if len(candidate) < 4:
        return None
    for known in roster:
        normalized = _normalize_name(known)
        if len(candidate) < len(normalized) and candidate in normalized:
            return known
    return None


def _match_roster(name: str, roster) -> tuple[str | None, float]:
    candidate = _normalize_name(name)
    best = (None, 0.0)
    for known in roster:
        normalized = _normalize_name(known)
        if candidate == normalized:
            return known, 1.0
        ratio = difflib.SequenceMatcher(None, candidate, normalized).ratio()
        if ratio > best[1]:
            best = (known, ratio)
    if best[0] and best[1] >= 0.84:
        return best
    return None, best[1]


def _valid_label_name(name: str) -> bool:
    if not name or len(name) < 4 or len(name) > 30:
        return False
    if any(ch.isdigit() for ch in name):
        return False
    words = name.split()
    if not words or len(words) > 3:
        return False
    if any(len(word) < 2 for word in words):
        return False
    if any(word.lower() in STOP_LABEL_WORDS for word in words):
        return False
    return True


def _labels_from_word_boxes(viewport_rgb: Image.Image, tesseract_cmd: str,
                            roster, map_top: int, map_left: int) -> tuple[list[dict], list[dict]]:
    """Primary map label pass: Tesseract word boxes on the whole viewport."""
    accepted = []
    rejected = []
    words = ocr.word_boxes(viewport_rgb, tesseract_cmd, psm=11, scale=2.0, min_conf=40)
    usable = []
    for word in words:
        text = (word.get("text") or "").strip()
        if not text or word.get("y", 0) + word.get("h", 0) < map_top:
            continue
        if word.get("x", 0) + word.get("w", 0) < map_left:
            continue
        clean = text.strip("()[]{}.,;:!?\"'")
        if clean.upper() in REGION_SUFFIXES:
            usable.append(dict(word, text=clean))
            continue
        if not _ALPHA_WORD.match(clean) or len(clean) < 2:
            continue
        if clean.lower() in STOP_LABEL_WORDS:
            continue
        usable.append(dict(word, text=clean))

    # Group words on the same text line that sit close together.
    lines: list[list[dict]] = []
    for word in sorted(usable, key=lambda w: (round((w["y"] + w["h"] / 2.0) / 8.0), w["x"])):
        placed = False
        for line in lines:
            last = line[-1]
            cy = word["y"] + word["h"] / 2.0
            lcy = last["y"] + last["h"] / 2.0
            height = max(6, word["h"], last["h"])
            gap = word["x"] - (last["x"] + last["w"])
            if abs(cy - lcy) <= max(4.0, 0.55 * height) and -2 <= gap <= max(26.0, 3.0 * height):
                line.append(word)
                placed = True
                break
        if not placed:
            lines.append([word])

    seen = {}
    for line in lines:
        tokens = [w for w in line if w.get("text")]
        if not tokens:
            continue
        raw_tokens = [w["text"] for w in tokens]
        # Drop pure state-code tokens before joining, unless it is the only word.
        alpha_tokens = [w for w in tokens if w["text"].upper() not in REGION_SUFFIXES]
        if not alpha_tokens:
            continue
        raw_name = " ".join(w["text"] for w in alpha_tokens)
        name = _title_name(raw_name)
        name, _had_suffix = _strip_region_suffix(name, raw_tokens)
        if not _valid_label_name(name):
            continue
        x0 = min(w["x"] for w in alpha_tokens)
        y0 = min(w["y"] for w in alpha_tokens)
        x1 = max(w["x"] + w["w"] for w in alpha_tokens)
        y1 = max(w["y"] + w["h"] for w in alpha_tokens)
        fragment_of = _fragment_match(name, roster)
        if fragment_of:
            rejected.append({"raw": raw_name, "box": [x0, y0, x1 - x0, y1 - y0],
                             "reason": f"truncated fragment of known province {fragment_of}"})
            continue
        conf = sum(float(w.get("conf", 0) or 0) for w in alpha_tokens) / len(alpha_tokens) / 100.0
        roster_name, ratio = _match_roster(name, roster)
        if roster_name:
            name = roster_name
            confidence = min(0.95, 0.55 * ratio + 0.45 * conf)
            source = "map OCR (roster match)"
        else:
            # Single-word unknown names need good OCR confidence and enough
            # letters. Multi-word labels from joined words can use a lower mean.
            if len(alpha_tokens) == 1:
                if conf < 0.86 or len(name.replace(" ", "")) < 6:
                    rejected.append({"raw": raw_name, "box": [x0, y0, x1 - x0, y1 - y0],
                                     "reason": "low OCR confidence or short fragment"})
                    continue
            else:
                if conf < 0.80 or len(name.replace(" ", "")) < 7:
                    rejected.append({"raw": raw_name, "box": [x0, y0, x1 - x0, y1 - y0],
                                     "reason": "low OCR confidence on joined label"})
                    continue
            confidence = min(0.84, 0.42 + 0.45 * conf)
            source = "map OCR"
        entry = {
            "name": name, "raw": raw_name, "confidence": round(confidence, 3),
            "source": source, "box": [x0, y0, x1 - x0, y1 - y0],
            "ocr_confidence": round(conf, 3),
            "roster_match": bool(roster_name), "roster_score": round(ratio, 3),
            "height": y1 - y0,
        }
        key = name.lower()
        if key not in seen or entry["confidence"] > seen[key]["confidence"]:
            seen[key] = entry
    accepted.extend(seen.values())
    return accepted, rejected


def _clean_vote_text(text: str) -> str:
    text = _ALPHA_ONLY.sub("", text or "").upper()
    return text


def _refine_dark_label(viewport_rgb: Image.Image, box, tesseract_cmd: str,
                       executor=None, cache: MapReadCache | None = None) -> tuple[str, int]:
    """Re-read a dark spaced label in a padded crop and vote over thresholds.

    The four fastest, most reliable settings run first. If at least three agree,
    the vote stops there. Otherwise all 12 original settings run, so uncertain
    labels get the same full vote and the same rejection rules as before.
    """
    vw, vh = viewport_rgb.size
    x, y, w, h = [int(v) for v in box]
    pad_x = max(55, int(3.6 * max(1, h)))
    pad_y = max(10, int(1.3 * max(1, h)))
    crop_box = (max(0, x - pad_x), max(0, y - pad_y),
                min(vw, x + w + pad_x), min(vh, y + h + pad_y))
    try:
        crop = viewport_rgb.crop(crop_box).convert("L")
    except Exception:                            # noqa: BLE001
        return "", 0
    votes: Counter = Counter()
    try:
        ocr.configure(tesseract_cmd)
    except Exception:                            # noqa: BLE001
        return "", 0

    def add_votes(configs) -> None:
        items = []
        for threshold, scale, psm in configs:
            try:
                mask = crop.point(lambda value, t=threshold: 255 if value < t else 0)
                work = mask.resize((max(1, mask.width * scale), max(1, mask.height * scale)),
                                   Image.LANCZOS)
            except Exception:                    # noqa: BLE001
                continue
            items.append((work, f"--psm {psm}"))
        if not items:
            return
        texts = _ocr_text_many(items, cache=cache, tesseract_cmd=tesseract_cmd)
        for text in texts:
            cleaned = _clean_vote_text(text or "")
            if 4 <= len(cleaned) <= 14:
                votes[cleaned] += 1

    def pick() -> tuple[str, int]:
        if not votes:
            return "", 0
        ordered = votes.most_common()
        top_count = ordered[0][1]
        tied = [name for name, count in ordered if count == top_count]
        # On a tie, prefer the shorter readable name (OCR noise often adds letters).
        best = min(tied, key=lambda item: (len(item), item)) if len(tied) > 1 else ordered[0][0]
        return best, top_count

    add_votes(((30, 2, 6), (30, 2, 11), (30, 3, 6), (30, 3, 11)))
    best, top_count = pick()
    if top_count >= 3:
        return best, top_count
    # No clear agreement yet. Finish the full grid used before optimization.
    add_votes(tuple((t, s, p) for t in (40, 50) for s in (2, 3) for p in (6, 11)))
    return pick()


def _labels_from_dark_text(viewport_rgb: Image.Image, tesseract_cmd: str,
                           roster, existing: list[dict], map_top: int,
                           map_left: int, executor=None,
                           cache: MapReadCache | None = None) -> tuple[list[dict], list[dict]]:
    """Second label pass for spaced dark labels (for example HOLTON, OLATHE)."""
    added = []
    rejected = []
    if len(existing) >= 4:
        # The primary pass already read this map. Spaced dark labels are only
        # needed on frames where normal OCR finds few labels (zoomed-in maps).
        return added, rejected
    existing_boxes = [entry["box"] for entry in existing]

    def discover():
        ocr.configure(tesseract_cmd)
        grey = viewport_rgb.convert("L")
        mask = grey.point(lambda value: 255 if value < 60 else 0)
        # One native-scale psm 6 pass found the same spaced labels as the old
        # 2x pass and is about four times faster. Coordinates are unchanged.
        return _cached_data(mask, "--psm 6", cache)

    try:
        if executor is not None:
            data = executor.submit(discover).result()
        else:
            data = discover()
    except Exception:                            # noqa: BLE001
        return added, rejected
    words = []
    for index, raw in enumerate(data.get("text") or []):
        text = (raw or "").strip()
        if not text:
            continue
        try:
            conf = float(data["conf"][index])
        except (KeyError, IndexError, TypeError, ValueError):
            conf = -1.0
        clean = text.strip("()[]{}.,;:!?\"'")
        if conf < 55 or not clean.isupper() or not re.fullmatch(r"[A-Z]{4,}", clean):
            continue
        x = int(float(data["left"][index]))
        y = int(float(data["top"][index]))
        w = max(1, int(float(data["width"][index])))
        h = max(1, int(float(data["height"][index])))
        if y + h < map_top or x + w < map_left:
            continue
        if clean.lower() in STOP_LABEL_WORDS:
            continue
        # Skip words that overlap an already accepted primary label.
        if any(not (x + w < bx or bx + bw < x or y + h < by or by + bh < y)
               for bx, by, bw, bh in existing_boxes):
            continue
        words.append({"text": clean, "conf": conf, "x": x, "y": y, "w": w, "h": h})
    words.sort(key=lambda w: -w["conf"])
    seen = {entry["name"].lower() for entry in existing}
    for word in words[:2]:
        voted, count = _refine_dark_label(viewport_rgb, [word["x"], word["y"], word["w"], word["h"]],
                                          tesseract_cmd, executor=executor, cache=cache)
        if not voted:
            continue
        if count < 2:
            rejected.append({"raw": voted, "reason": "dark-label vote had no agreement",
                             "box": [word["x"], word["y"], word["w"], word["h"]]})
            continue
        name = _title_name(voted)
        fragment_of = _fragment_match(name, roster)
        if fragment_of:
            rejected.append({"raw": voted, "box": [word["x"], word["y"], word["w"], word["h"]],
                             "reason": f"truncated fragment of known province {fragment_of}"})
            continue
        roster_name, ratio = _match_roster(name, roster)
        if roster_name:
            name = roster_name
            confidence = min(0.92, 0.55 * ratio + 0.40 * min(1.0, count / 10.0))
        else:
            if not _valid_label_name(name) or len(name.replace(" ", "")) < 4:
                rejected.append({"raw": voted, "box": [word["x"], word["y"], word["w"], word["h"]],
                                 "reason": "dark-label result is not a valid name"})
                continue
            confidence = min(0.86, 0.55 + 0.03 * count)
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        vw, vh = viewport_rgb.size
        # Convert the refined padded crop back to an approximate box in the viewport.
        pad_x = max(55, int(3.6 * max(1, word["h"])))
        pad_y = max(10, int(1.3 * max(1, word["h"])))
        bx = max(0, word["x"] - pad_x)
        by = max(0, word["y"] - min(word["h"], pad_y))
        bw = min(vw - bx, word["w"] + 2 * pad_x)
        bh = max(12, word["h"] + 2 * pad_y)
        added.append({
            "name": name, "raw": voted, "confidence": round(confidence, 3),
            "source": "dark label OCR vote", "box": [bx, by, bw, bh],
            "ocr_confidence": round(min(1.0, count / 15.0), 3),
            "roster_match": bool(roster_name), "roster_score": round(ratio, 3),
            "height": word["h"], "vote_count": count,
        })
    return added, rejected


def read_labels(viewport_rgb: Image.Image, tesseract_cmd: str = "tesseract",
                roster=None, executor=None, cache: MapReadCache | None = None) -> dict:
    """Read province labels from the map viewport. Returns accepted/rejected."""
    roster = tuple(dict.fromkeys(list(DEFAULT_KNOWN_PROVINCES) + list(roster or ())))
    regions = map_regions(viewport_rgb.size)

    def primary():
        return _labels_from_word_boxes(viewport_rgb, tesseract_cmd, roster,
                                       regions["map_top"], regions["map_left"])

    if executor is not None:
        labels, rejected = executor.submit(primary).result()
    else:
        labels, rejected = primary()
    dark_added, dark_rejected = _labels_from_dark_text(
        viewport_rgb, tesseract_cmd, roster, labels, regions["map_top"], regions["map_left"],
        executor=executor, cache=cache)
    labels.extend(dark_added)
    rejected.extend(dark_rejected)
    # Drop labels that lie outside the map area (top bar / left toolbar).
    labels = [entry for entry in labels
              if entry["box"][1] + entry["box"][3] >= regions["map_top"]
              and entry["box"][0] + entry["box"][2] >= regions["map_left"]]
    return {"labels": labels, "rejected": rejected}


# ----------------------------------------------------------------- counters

def _components(mask: bytearray, width: int, height: int, min_area: int = 30) -> list[tuple]:
    """Connected components of a 0/1 byte mask (4-neighbour, iterative)."""
    seen = bytearray(width * height)
    out = []
    for start in range(width * height):
        if not mask[start] or seen[start]:
            continue
        stack = [start]
        seen[start] = 1
        minx = maxx = start % width
        miny = maxy = start // width
        area = 0
        while stack:
            index = stack.pop()
            area += 1
            y, x = divmod(index, width)
            if x < minx:
                minx = x
            if x > maxx:
                maxx = x
            if y < miny:
                miny = y
            if y > maxy:
                maxy = y
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= nx < width and 0 <= ny < height:
                    neighbour = ny * width + nx
                    if mask[neighbour] and not seen[neighbour]:
                        seen[neighbour] = 1
                        stack.append(neighbour)
        if area >= min_area:
            out.append((minx, miny, maxx + 1, maxy + 1, area))
    return out


def _clean_digit(text: str, allow_question: bool = False) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    allowed = "0123456789" + ("?" if allow_question else "")
    if any(ch not in allowed for ch in text):
        return ""
    if len(text) > 3:
        return ""
    if text == "?":
        return text if allow_question else ""
    return text


def _read_light_counter(viewport_rgb: Image.Image, box, tesseract_cmd: str,
                        cache: MapReadCache | None = None) -> str:
    """Read a light counter plate (dark digit on a light plate).

    One OCR pass on the contrast-stretched plate. Tesseract often reports the
    confidence as 0 for a single glyph, so geometry and value limits below do the
    validation instead of that confidence number.
    """
    x, y, w, h = box
    try:
        ocr.configure(tesseract_cmd)
        base = ImageOps.autocontrast(viewport_rgb.crop((x, y, x + w, y + h)).convert("L"))
        up = base.resize((max(1, w * 5), max(1, h * 5)), Image.LANCZOS)
        text = _cached_string(
            up, "--psm 7 -c tessedit_char_whitelist=0123456789", cache).strip()
    except Exception:                            # noqa: BLE001
        return ""
    return _clean_digit(text)


def _read_badge_counter(viewport_rgb: Image.Image, box, tesseract_cmd: str,
                        frac: float = 0.50, cache: MapReadCache | None = None) -> str:
    """Read a white digit from the right side of a coloured badge (one OCR pass)."""
    x, y, w, h = box
    start_x = x + int(w * frac)
    try:
        ocr.configure(tesseract_cmd)
        base = viewport_rgb.crop((start_x, y, x + w, y + h)).convert("L")
        prepared = ImageOps.autocontrast(base)
        up = prepared.resize((max(1, prepared.width * 8), max(1, prepared.height * 8)),
                             Image.LANCZOS)
        text = _cached_string(
            up, "--psm 10 -c tessedit_char_whitelist=0123456789?", cache).strip()
    except Exception:                            # noqa: BLE001
        return ""
    return _clean_digit(text, allow_question=True)


def detect_counters(viewport_rgb: Image.Image, tesseract_cmd: str = "tesseract",
                    executor=None, cache: MapReadCache | None = None) -> dict:
    """Find military counter badges and read their visible numbers.

    Masks:
    - light plates (white/grey number plates, dark digits);
    - blue badges (blue rectangle, white digits);
    - red badges (red rectangle, white digits).
    Only boxes with a valid OCR number above confidence limits are accepted.
    Question-mark counters, blank symbols and uncertain digits are rejected.
    """
    regions = map_regions(viewport_rgb.size)
    map_left, map_top = regions["map_left"], regions["map_top"]
    try:
        ocr.configure(tesseract_cmd)
    except Exception:                            # noqa: BLE001
        pass
    vw, vh = viewport_rgb.size
    map_rgb = viewport_rgb.crop((map_left, map_top, vw, vh))
    width, height = map_rgb.size
    raw = map_rgb.tobytes()
    light = bytearray(width * height)
    blue = bytearray(width * height)
    red = bytearray(width * height)
    for index in range(width * height):
        offset = index * 3
        r, g, b = raw[offset], raw[offset + 1], raw[offset + 2]
        if min(r, g, b) >= 178 and (max(r, g, b) - min(r, g, b)) <= 35:
            light[index] = 1
        elif b > r + 35 and b >= g and b > 70 and g > r + 20:
            blue[index] = 1
        elif r > 150 and r > g + 55 and r > b + 45 and g < 130:
            red[index] = 1

    # Step 1: cheap geometry only. Collect all OCR jobs in the same order as the
    # original loop, then run the OCR calls in a bounded leaf pool.
    candidates: list[dict] = []
    for kind, mask, min_area in (("light", light, 70), ("blue", blue, 25), ("red", red, 35)):
        for x0, y0, x1, y1, area in _components(mask, width, height, min_area):
            bw, bh = x1 - x0, y1 - y0
            if bw <= 0 or bh <= 0:
                continue
            fill = area / float(bw * bh)
            bx, by = x0 + map_left, y0 + map_top
            box = (bx, by, bw, bh)
            if kind == "light":
                if not (20 <= bw <= 85 and 11 <= bh <= 32 and 1.6 <= bw / bh <= 3.8
                        and fill >= 0.55):
                    continue
                layout = min(1.0, fill / 0.72) * min(1.0, 1.7 / (bw / bh) if bw / bh > 1.7 else 1.0)
                # A plate that fails the layout check can never be accepted, so
                # do not spend an OCR launch on it. Keep the rejected audit row.
                candidates.append({"kind": "light", "box": box, "bw": bw, "bh": bh,
                                   "fill": fill, "layout": layout,
                                   "skip_ocr": layout < 0.72})
            else:
                if not (16 <= bw <= 60 and 10 <= bh <= 30 and 1.6 <= bw / bh <= 4.0
                        and fill >= 0.48):
                    continue
                candidates.append({"kind": kind, "box": box, "bw": bw, "bh": bh,
                                   "fill": fill})

    # Prepare the exact same crops as before. Images with the same OCR options
    # are packed into one multi-page TIFF call: one call for light plates and one
    # for coloured badges instead of one call per counter.
    light_config = "--psm 7 -c tessedit_char_whitelist=0123456789"
    badge_config = "--psm 10 -c tessedit_char_whitelist=0123456789?"
    items = []
    item_indices = []
    for index, candidate in enumerate(candidates):
        if candidate.get("skip_ocr"):
            continue
        box = candidate["box"]
        x, y, w, h = box
        try:
            if candidate["kind"] == "light":
                base = ImageOps.autocontrast(
                    viewport_rgb.crop((x, y, x + w, y + h)).convert("L"))
                work = base.resize((max(1, w * 5), max(1, h * 5)), Image.LANCZOS)
                config = light_config
            else:
                frac = 0.50 if candidate["kind"] == "blue" else 0.45
                start_x = x + int(w * frac)
                base = viewport_rgb.crop((start_x, y, x + w, y + h)).convert("L")
                prepared = ImageOps.autocontrast(base)
                work = prepared.resize((max(1, prepared.width * 8), max(1, prepared.height * 8)),
                                       Image.LANCZOS)
                config = badge_config
        except Exception:                        # noqa: BLE001 - same as old empty OCR
            continue
        item_indices.append(index)
        items.append((work, config))
    raw_results = [""] * len(candidates)
    texts = _ocr_text_many(items, cache=cache, tesseract_cmd=tesseract_cmd) if items else []
    for index, raw_text in zip(item_indices, texts):
        candidate = candidates[index]
        raw = (raw_text or "").strip()
        if candidate["kind"] == "light":
            raw_results[index] = _clean_digit(raw)
        else:
            raw_results[index] = _clean_digit(raw, allow_question=True)

    # Step 2: apply the original validation in the original order. This keeps
    # rejection rules, boxes and accepted counter order exactly the same.
    accepted: list[dict] = []
    rejected: list[dict] = []
    used_boxes: list[tuple] = []
    for candidate, text in zip(candidates, raw_results):
        kind = candidate["kind"]
        box = candidate["box"]
        bw, bh = candidate["bw"], candidate["bh"]
        fill = candidate["fill"]
        if kind == "light":
            digits = text
            layout = candidate["layout"]
            # Small distant plates show a single 1-9 count. Larger near plates can
            # show a two-digit count. Values outside those limits are not trusted.
            valid = False
            if digits:
                value = int(digits)
                if bw >= 40:
                    valid = 1 <= value <= 20
                else:
                    valid = 1 <= value <= 9 and len(digits) == 1
            if digits and layout >= 0.72 and valid:
                score = min(0.93, 0.68 + 0.20 * layout + (0.05 if bw >= 40 else 0.0))
                accepted.append({"count": int(digits), "text": digits, "box": list(box),
                                 "kind": "light", "confidence": round(score, 3),
                                 "layout_score": round(layout, 3)})
            else:
                rejected.append({"box": list(box), "kind": "light", "raw": digits,
                                 "reason": "no valid digit on light plate"})
            continue
        # Overlap with an already accepted box: skip duplicate (same badge from another mask).
        bx, by = box[0], box[1]
        if any(not (bx + bw < ax or ax + aw < bx or
                    by + bh < ay or ay + ah < by)
               for ax, ay, aw, ah in used_boxes):
            continue
        if text == "?":
            rejected.append({"box": list(box), "kind": kind, "raw": "?",
                             "reason": "counter number is hidden (?)"})
            continue
        if text and 1 <= int(text) <= 20 and len(text) <= 2:
            confidence = round(min(0.86, 0.68 + 0.06 * fill + (0.04 if len(text) == 1 else 0.0)), 3)
            accepted.append({"count": int(text), "text": text, "box": list(box),
                             "kind": kind, "confidence": confidence})
            used_boxes.append(box)
        else:
            rejected.append({"box": list(box), "kind": kind, "raw": text,
                             "reason": "no valid digit on coloured badge"})

    # Keep the best candidate when two masks found the same counter.
    accepted.sort(key=lambda item: -item["confidence"])
    deduped = []
    for item in accepted:
        x, y, w, h = item["box"]
        cx, cy = x + w / 2.0, y + h / 2.0
        duplicate = False
        for kept in deduped:
            kx, ky, kw, kh = kept["box"]
            if abs(cx - (kx + kw / 2.0)) <= max(8, min(w, kw) * 0.6) and \
                    abs(cy - (ky + kh / 2.0)) <= max(6, min(h, kh) * 0.6):
                duplicate = True
                break
        if not duplicate:
            deduped.append(item)
    deduped.sort(key=lambda item: (item["box"][1], item["box"][0]))
    return {"counters": deduped, "rejected": rejected}


# ------------------------------------------------------ association/confidence

def associate_counters(counters: list[dict], labels: list[dict],
                       threshold: float = DEFAULT_ASSOCIATION_THRESHOLD) -> list[dict]:
    """Attach a province name to a counter only when association passes threshold."""
    if not labels:
        for counter in counters:
            counter.update({"province": None, "association_confidence": 0.0,
                            "nearest_label": None, "nearest_distance": None})
        return counters
    heights = sorted(max(float(entry.get("height") or 0.0),
                         float(entry["box"][3]) * 0.5) for entry in labels)
    median_h = heights[len(heights) // 2] if heights else 14.0
    max_distance = max(65.0, 6.0 * median_h)
    for counter in counters:
        x, y, w, h = counter["box"]
        cx, cy = x + w / 2.0, y + h / 2.0
        best = None
        for label in labels:
            lx, ly, lw, lh = label["box"]
            dx = max(lx - cx, 0.0, cx - (lx + lw))
            dy = max(ly - cy, 0.0, cy - (ly + lh))
            distance = (dx * dx + dy * dy) ** 0.5
            if best is None or distance < best[1]:
                best = (label, distance)
        if best and best[1] <= max_distance:
            label, distance = best
            confidence = max(0.0, min(1.0, 1.0 - distance / max_distance))
        else:
            label, distance, confidence = (best[0] if best else None), (best[1] if best else None), 0.0
        reliable = confidence >= float(threshold)
        counter.update({
            "province": label["name"] if reliable and label else None,
            "association_confidence": round(confidence, 3) if reliable else 0.0,
            "nearest_label": label["name"] if label else None,
            "nearest_distance": round(distance, 1) if distance is not None else None,
        })
    return counters


def zoom_bucket(labels: list[dict], counters: list[dict]) -> dict:
    heights = sorted(float(entry.get("height") or entry["box"][3]) for entry in labels)
    median_h = heights[len(heights) // 2] if heights else None
    if counters:
        median_counter_w = sorted(c["box"][2] for c in counters)[len(counters) // 2]
        # Near counter plates are about 50 px wide; distant badges are under 40 px.
        bucket = "near" if median_counter_w >= 40 else "far"
        return {"bucket": bucket, "median_label_height": round(median_h, 1) if median_h else None}
    if median_h is not None:
        bucket = "near" if median_h >= 18 else "far"
        return {"bucket": bucket, "median_label_height": round(median_h, 1)}
    return {"bucket": "unknown", "median_label_height": None}


# ------------------------------------------------------------------ full read

def read_map(image: Image.Image | str | Path, tesseract_cmd: str = "tesseract",
             roster=None, source_path: str = "", cache: MapReadCache | None = None,
             parallel_ocr: int | None = None,
             association_threshold: float = DEFAULT_ASSOCIATION_THRESHOLD) -> dict:
    """Read a map screenshot: viewport, resources, province labels and counters.

    Top-bar OCR, province labels and counter OCR run at the same time in one
    bounded leaf pool. A supplied cache reuses identical OCR crops and identical
    map views. All validation and confidence rules are unchanged.
    """
    started = time.perf_counter()
    viewport_started = time.perf_counter()
    if isinstance(image, (str, Path)):
        source_path = source_path or str(image)
        with Image.open(image) as opened:
            rgb = opened.convert("RGB")
    else:
        rgb = image.convert("RGB")
    viewport_rgb, viewport = viewport_image(rgb)
    regions = map_regions(viewport_rgb.size)
    viewport_time = time.perf_counter() - viewport_started
    workers = DEFAULT_OCR_WORKERS if parallel_ocr is None else max(1, int(parallel_ocr))
    roster_key = tuple(dict.fromkeys(list(DEFAULT_KNOWN_PROVINCES) + list(roster or ())))
    ocr_hits_before = cache.hits if cache is not None else 0
    ocr_misses_before = cache.misses if cache is not None else 0
    timings: dict = {"viewport": round(viewport_time, 3)}
    view_key = None
    cached_view = None
    if cache is not None:
        vw, vh = viewport_rgb.size
        map_region = viewport_rgb.crop((regions["map_left"], regions["map_top"], vw, vh))
        view_key = cache.key_for(map_region, f"map-view:{roster_key}")
        cached_view = cache.get_view(view_key)

    if cached_view is not None:
        # The map area did not change. Reuse label and counter results, but still
        # read the top bar: resource values can change while the map is static.
        label_result = cached_view["label_result"]
        counter_result = cached_view["counter_result"]
        top_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as leaf_pool:
            top = read_top_bar(rgb, viewport=viewport, tesseract_cmd=tesseract_cmd,
                               viewport_image_obj=viewport_rgb, executor=leaf_pool,
                               cache=cache)
        timings["top_bar"] = round(time.perf_counter() - top_started, 3)
        timings["labels"] = 0.0
        timings["counters"] = 0.0
    else:
        results: dict = {}
        errors: list = []
        stage_threads: list[threading.Thread] = []

        def run_stage(name, function, args, kwargs):
            def wrapper():
                stage_started = time.perf_counter()
                try:
                    results[name] = function(*args, **kwargs)
                except Exception as exc:             # noqa: BLE001 - re-raised below
                    errors.append(exc)
                finally:
                    timings[name] = round(time.perf_counter() - stage_started, 3)
            thread = threading.Thread(target=wrapper, name=f"mapvis-{name}", daemon=True)
            thread.start()
            stage_threads.append(thread)

        with ThreadPoolExecutor(max_workers=workers) as leaf_pool:
            run_stage("top_bar", read_top_bar, (rgb,),
                      {"viewport": viewport, "tesseract_cmd": tesseract_cmd,
                       "viewport_image_obj": viewport_rgb, "executor": leaf_pool,
                       "cache": cache})
            run_stage("labels", read_labels, (viewport_rgb,),
                      {"tesseract_cmd": tesseract_cmd, "roster": roster_key,
                       "executor": leaf_pool, "cache": cache})
            run_stage("counters", detect_counters, (viewport_rgb,),
                      {"tesseract_cmd": tesseract_cmd, "executor": leaf_pool,
                       "cache": cache})
            for thread in stage_threads:
                thread.join()
        if errors:
            raise errors[0]
        top = results["top_bar"]
        label_result = results["labels"]
        counter_result = results["counters"]
        if cache is not None and view_key is not None:
            cache.put_view(view_key, {"label_result": label_result,
                                      "counter_result": counter_result})

    assoc_started = time.perf_counter()
    labels = label_result["labels"]
    counters = associate_counters(counter_result["counters"], labels,
                                  threshold=association_threshold)
    zoom = zoom_bucket(labels, counters)
    timings["association"] = round(time.perf_counter() - assoc_started, 3)
    timings["total"] = round(time.perf_counter() - started, 3)
    cache_info = {"view_hit": cached_view is not None, "ocr_hits": 0, "ocr_misses": 0}
    if cache is not None:
        cache_info["ocr_hits"] = cache.hits - ocr_hits_before
        cache_info["ocr_misses"] = cache.misses - ocr_misses_before
    return {
        "source": source_path,
        "image_size": list(rgb.size),
        "viewport": viewport,
        "regions": {"map_left": regions["map_left"], "map_top": regions["map_top"]},
        "top_bar": top,
        "labels": labels,
        "rejected_labels": label_result["rejected"],
        "counters": counters,
        "rejected_counters": counter_result["rejected"],
        "zoom": zoom,
        "association_threshold": float(association_threshold),
        "timings": timings,
        "cache": cache_info,
        "seconds": round(time.perf_counter() - started, 2),
    }


def map_records(result: dict, source: str = "", screen: str = "strategic_map") -> list[dict]:
    """Turn a map read into provisional intelligence records.

    Every row keeps source screenshot, screen, confidence, position/label box,
    zoom and honest unknowns (unit type/owner unknown, province only when
    association passed its confidence limit).
    """
    out: list[dict] = []
    source = source or result.get("source", "")
    viewport = result.get("viewport", {})
    zoom = result.get("zoom", {})
    base_data = {"viewport": viewport.get("box"), "zoom": zoom.get("bucket")}

    for label in result.get("labels", []):
        data = dict(base_data, box=label.get("box"), raw=label.get("raw"),
                    height=label.get("height"),
                    roster_match=label.get("roster_match", False),
                    ocr_confidence=label.get("ocr_confidence"),
                    source_kind=label.get("source"))
        out.append({
            "category": "domestic", "kind": "province", "subject": label["name"],
            "attribute": "seen", "value": "on the map",
            "confidence": label["confidence"], "evidence_class": "observed",
            "source": source, "screen": screen,
            "notes": "province label read from the map; ownership is not visible",
            "data": data,
        })

    for counter in result.get("counters", []):
        x, y, w, h = counter["box"]
        province = counter.get("province")
        subject = f"counter {province}" if province else f"counter at {int(x + w / 2)},{int(y + h / 2)}"
        data = dict(base_data, box=counter["box"],
                    center=[round(x + w / 2.0, 1), round(y + h / 2.0, 1)],
                    count=counter["count"], badge_kind=counter.get("kind"),
                    province=province,
                    nearest_label=counter.get("nearest_label"),
                    nearest_distance=counter.get("nearest_distance"),
                    association_confidence=counter.get("association_confidence", 0.0),
                    association_threshold=result.get("association_threshold"),
                    unit_type="unknown", side="unknown")
        notes = "visible map counter count; unit type and side are not known"
        if province:
            notes += (f"; nearest province label {province} "
                      f"(association confidence {counter.get('association_confidence', 0):.2f})")
        elif counter.get("nearest_label"):
            notes += (f"; nearest label {counter.get('nearest_label')} was not associated "
                      "(confidence below threshold), province left unknown")
        else:
            notes += "; no province label near, province left unknown"
        out.append({
            "category": "foreign" if province else "historical",
            "kind": "counter", "subject": subject,
            "attribute": "count", "value": str(counter["count"]),
            "numeric": float(counter["count"]),
            "confidence": counter["confidence"], "evidence_class": "observed",
            "source": source, "screen": screen, "notes": notes, "data": data,
        })

    out.extend(top_bar_records(result.get("top_bar") or {}, source=source, screen=screen))
    return out
