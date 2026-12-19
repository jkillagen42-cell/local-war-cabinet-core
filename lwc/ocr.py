"""OCR layer (Tesseract). Reads numbers and labels the vision model can cross-check."""
from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
from dataclasses import dataclass

import pytesseract
from PIL import Image, ImageOps

RESOURCES = ("food", "goods", "metal", "oil", "rare", "money", "manpower")

# Tesseract is a console program. On Windows a process started from a windowed
# app gets a new console window unless CREATE_NO_WINDOW is passed. pytesseract
# only sets STARTUPINFO SW_HIDE, which can still show the console briefly, so
# both pytesseract and our own Tesseract launches request a windowless process.
HIDDEN_CONSOLE_FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        if os.name == "nt" else 0)


def hidden_process_kwargs() -> dict:
    """Keyword arguments for a subprocess that must not show a console window."""
    if HIDDEN_CONSOLE_FLAGS:
        return {"creationflags": HIDDEN_CONSOLE_FLAGS}
    return {}


def _install_hidden_pytesseract() -> None:
    """Make every pytesseract launch use a hidden console on Windows.

    pytesseract calls its module-level subprocess_args() for each Tesseract
    process, including calls made by other libraries. Wrapping it once covers
    all of them and leaves stdout, stderr, timeouts and error handling intact.
    """
    module = getattr(pytesseract, "pytesseract", None)
    original = getattr(module, "subprocess_args", None) if module is not None else None
    if original is None or getattr(original, "_lwc_hidden_console", False):
        return

    @functools.wraps(original)
    def subprocess_args(*args, **kwargs):
        options = original(*args, **kwargs)
        options.update(hidden_process_kwargs())
        return options

    subprocess_args._lwc_hidden_console = True
    module.subprocess_args = subprocess_args


def _remove_hidden_pytesseract() -> None:
    """Restore pytesseract's own subprocess_args (used only by tests)."""
    module = getattr(pytesseract, "pytesseract", None)
    current = getattr(module, "subprocess_args", None) if module is not None else None
    if current is None or not getattr(current, "_lwc_hidden_console", False):
        return
    module.subprocess_args = current.__wrapped__


_install_hidden_pytesseract()


@dataclass
class OcrResult:
    text: str
    numbers: list[float]
    percentages: list[float]
    day: int | None
    resource_candidates: dict[str, float]
    engine: str
    ok: bool
    error: str = ""


def configure(tesseract_cmd: str) -> str:
    """Point pytesseract at the binary. Returns the command that will be used."""
    cmd = tesseract_cmd or "tesseract"
    resolved = shutil.which(cmd) or cmd
    pytesseract.pytesseract.tesseract_cmd = resolved
    _install_hidden_pytesseract()
    return resolved


def available(tesseract_cmd: str = "tesseract") -> bool:
    try:
        configure(tesseract_cmd)
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def read(image: Image.Image, tesseract_cmd: str = "tesseract") -> OcrResult:
    """Run OCR on a game screenshot and pull out numbers that games display.

    Game panels are light text on dark backgrounds and dark text on light panels,
    so both polarities and two page-segmentation modes are tried and the richest
    reading wins. This costs about a second and avoids a second model call.
    """
    errors: list[str] = []
    try:
        configure(tesseract_cmd)
        prepared = _prepare(image)
        candidates = []
        for variant in (prepared, ImageOps.invert(prepared)):
            for config in ("--psm 6", "--psm 11"):
                try:
                    candidates.append(pytesseract.image_to_string(variant, config=config))
                except Exception as exc:     # noqa: BLE001 - one pass failing is fine
                    errors.append(str(exc).strip().splitlines()[0] if str(exc).strip() else repr(exc))
                    continue
        text = max(candidates, key=_score, default="")
        if not text.strip() and errors:
            return OcrResult("", [], [], None, {}, "tesseract", False, errors[0])
    except Exception as exc:                     # noqa: BLE001 - report, never crash the UI
        return OcrResult("", [], [], None, {}, "tesseract", False, str(exc))
    return OcrResult(
        text=text,
        numbers=parse_numbers(text),
        percentages=parse_percentages(text),
        day=parse_day(text),
        resource_candidates=parse_resources(text),
        engine="tesseract",
        ok=bool(text.strip()),
    )


def _score(text: str) -> int:
    """Readability score that prefers clean lines over long noisy ones.

    The old score counted characters, so the noisiest pass always won. Now a line
    only counts when it is mostly letters and digits, which is what real UI text
    looks like. Percentage signs and numbers add weight.
    """
    good = 0
    for line in text.splitlines():
        line = line.strip()
        if len(line) < 3:
            continue
        letters = sum(ch.isalpha() for ch in line)
        junk = sum(1 for ch in line if not (ch.isalnum() or ch in " .,%+-:()/&'"))
        if letters >= 2 and junk <= max(2, len(line) * 0.2):
            good += 1
    numbers = len(re.findall(r"\d+", text))
    return good * 4 + text.count("%") * 5 + min(numbers, 60)


def _prepare(image: Image.Image) -> Image.Image:
    """Upscale and normalise: game UI text is small and light on dark panels."""
    grey = ImageOps.grayscale(image)
    if grey.width < 1600:
        scale = 1600 / max(1, grey.width)
        grey = grey.resize((int(grey.width * scale), int(grey.height * scale)), Image.LANCZOS)
    inverted = ImageOps.invert(grey)
    # The probe keeps the version that produced more characters.
    return inverted


def parse_numbers(text: str) -> list[float]:
    out = []
    for token in re.findall(r"\d[\d.,]*", text):
        cleaned = token.replace(",", "")
        try:
            out.append(float(cleaned))
        except ValueError:
            continue
    return out


def parse_percentages(text: str) -> list[float]:
    return [float(v) for v in re.findall(r"(\d{1,3})\s?%", text)]


def parse_day(text: str) -> int | None:
    match = re.search(r"day[\s:]*(\d{1,4})", text, re.I)
    return int(match.group(1)) if match else None


DAY_CLOCK = re.compile(
    r"(?i)\b(?:game\s+)?day\s*[:#-]?\s*(\d{1,5})\b(?!\s*(?:of|availability))")
SPEED_CLOCK = (
    re.compile(r"(?i)\bspeed\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*[x\u00d7]?"),
    re.compile(r"(?i)\b(\d+(?:[.,]\d+)?)\s*[x\u00d7]\s*(?:game\s*)?speed\b"),
)


def parse_clock_text(text: str) -> dict:
    """Read the in-game day and speed from recognised text. Absent stays None."""
    day = None
    speed = None
    if text:
        match = DAY_CLOCK.search(text)
        if match:
            try:
                day = int(match.group(1))
            except (TypeError, ValueError):
                day = None
            if day is not None and not (1 <= day <= 100000):
                day = None
        for pattern in SPEED_CLOCK:
            found = pattern.search(text)
            if not found:
                continue
            try:
                value = float(found.group(1).replace(",", "."))
            except (TypeError, ValueError):
                value = None
            if value is not None and 0.1 <= value <= 1000:
                speed = value
                break
    return {"gameDay": day, "gameSpeed": speed}


def parse_resources(text: str) -> dict[str, float]:
    """Look for `<resource> <number>` pairs. Absent labels stay absent."""
    found: dict[str, float] = {}
    for resource in RESOURCES:
        match = re.search(rf"{resource}\w*[^\d]{{0,12}}(\d[\d.,]*)", text, re.I)
        if match:
            try:
                found[resource] = float(match.group(1).replace(",", ""))
            except ValueError:
                continue
    return found


def word_boxes(image: Image.Image, tesseract_cmd: str = "tesseract", psm: int = 11,
               scale: float = 1.0, invert: bool = False,
               min_conf: float = 0.0) -> list[dict]:
    """Read words with their positions in the original image coordinates.

    One Tesseract pass only. Used for panel-first reading so table rows can be
    rebuilt from row and column positions without a new dependency.
    """
    try:
        configure(tesseract_cmd)
        work = image.convert("L")
        if invert:
            work = ImageOps.invert(work)
        if scale and abs(scale - 1.0) > 1e-6:
            work = work.resize((max(1, int(work.width * scale)),
                                max(1, int(work.height * scale))), Image.LANCZOS)
        data = pytesseract.image_to_data(work, config=f"--psm {int(psm)}",
                                         output_type=pytesseract.Output.DICT)
    except Exception:                            # noqa: BLE001 - callers treat empty as unreadable
        return []
    out: list[dict] = []
    for index, raw in enumerate(data.get("text") or []):
        text = (raw or "").strip()
        if not text:
            continue
        try:
            conf = float(data["conf"][index])
        except (KeyError, IndexError, TypeError, ValueError):
            conf = -1.0
        if conf < min_conf:
            continue
        out.append({
            "text": text,
            "x": round(data["left"][index] / scale),
            "y": round(data["top"][index] / scale),
            "w": round(data["width"][index] / scale),
            "h": round(data["height"][index] / scale),
            "conf": round(conf, 1),
        })
    return out


def read_text(image: Image.Image, tesseract_cmd: str = "tesseract", psm: int = 6,
              scale: float = 1.0, invert: bool = False,
              whitelist: str | None = None) -> str:
    """Read one small strip (for example a panel title bar) with Tesseract."""
    try:
        configure(tesseract_cmd)
        work = image.convert("L")
        if invert:
            work = ImageOps.invert(work)
        if scale and abs(scale - 1.0) > 1e-6:
            work = work.resize((max(1, int(work.width * scale)),
                                max(1, int(work.height * scale))), Image.LANCZOS)
        config = f"--psm {int(psm)}"
        if whitelist is not None:
            safe = "".join(ch for ch in whitelist if ch not in "\"'\\")
            config += f" -c tessedit_char_whitelist={safe}"
        return pytesseract.image_to_string(work, config=config).strip()
    except Exception:                            # noqa: BLE001 - report empty, never crash
        return ""


def cross_check(label: str, ocr_value: float, vision_value: float, tolerance: float = 0.12) -> tuple[float, str]:
    """Score agreement between OCR and the vision model for one number."""
    if ocr_value is None or vision_value is None:
        return 0.5, "only one source available"
    if ocr_value == 0 and vision_value == 0:
        return 0.9, "both sources agree on zero"
    reference = max(abs(ocr_value), abs(vision_value))
    if not reference:
        return 0.5, "no usable value"
    delta = abs(ocr_value - vision_value) / reference
    if delta <= tolerance:
        return 0.95, f"OCR and vision agree within {delta * 100:.0f}%"
    if delta <= 0.35:
        return 0.7, f"OCR and vision differ by {delta * 100:.0f}%"
    return 0.4, f"OCR and vision disagree by {delta * 100:.0f}%"
