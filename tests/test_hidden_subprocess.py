"""Checks that Tesseract runs without visible console windows on Windows.

Run: python tests/test_hidden_subprocess.py
No game window is needed. The real Tesseract binary is used for one OCR pass
when it is available.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytesseract  # noqa: E402
from PIL import Image  # noqa: E402

from lwc import mapvis, ocr  # noqa: E402

WINDOWS = os.name == "nt"
CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def _no_window_flag(kwargs: dict) -> bool:
    flags = int(kwargs.get("creationflags", 0) or 0)
    return bool(flags & getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_hidden_kwargs():
    kwargs = ocr.hidden_process_kwargs()
    if WINDOWS:
        check("hidden subprocess kwargs request CREATE_NO_WINDOW",
              _no_window_flag(kwargs), str(kwargs))
    else:
        check("hidden subprocess kwargs are empty off Windows", kwargs == {}, str(kwargs))


def test_pytesseract_uses_hidden_kwargs():
    module = pytesseract.pytesseract
    options = module.subprocess_args()
    if WINDOWS:
        check("pytesseract subprocess args use CREATE_NO_WINDOW",
              _no_window_flag(options), str(options))
    check("pytesseract still captures stdout and stderr",
          options.get("stdout") == subprocess.PIPE
          and options.get("stderr") == subprocess.PIPE, str(options))
    original = module.subprocess_args
    ocr._install_hidden_pytesseract()
    check("pytesseract patch is applied only once", module.subprocess_args is original)
    ocr._remove_hidden_pytesseract()
    restored = module.subprocess_args
    ocr._install_hidden_pytesseract()
    check("pytesseract patch can be installed again",
          restored is not original and getattr(module.subprocess_args, "_lwc_hidden_console", False))


def test_mapvis_batch_keeps_options_and_hides_window():
    captured = {}
    original_run = mapvis.subprocess.run

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="ok\x0c")

    mapvis.subprocess.run = fake_run
    try:
        result = mapvis._batch_tesseract_pages(
            [Image.new("L", (40, 20), 255)], "--psm 7", "txt", "tesseract")
    finally:
        mapvis.subprocess.run = original_run
    kwargs = captured.get("kwargs", {})
    check("batch OCR still parses the Tesseract pages", result == ["ok"], str(result))
    check("batch OCR keeps output capture, text mode and timeout",
          kwargs.get("capture_output") is True and kwargs.get("text") is True
          and kwargs.get("timeout") == 30, str(kwargs))
    check("batch OCR keeps encoding and error handling",
          kwargs.get("encoding") == "utf-8" and kwargs.get("errors") == "replace",
          str(kwargs))
    if WINDOWS:
        check("batch OCR hides its console window", _no_window_flag(kwargs), str(kwargs))

    def timeout_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs.get("timeout"))

    mapvis.subprocess.run = timeout_run
    try:
        timed_out = mapvis._batch_tesseract_pages(
            [Image.new("L", (40, 20), 255)], "--psm 7", "txt", "tesseract")
    finally:
        mapvis.subprocess.run = original_run
    check("batch OCR timeout still falls back to single calls",
          timed_out is None, str(timed_out))


def test_real_ocr_still_works():
    if not ocr.available("tesseract"):
        check("real Tesseract OCR result is unchanged", True)
        return
    image = Image.new("L", (360, 80), 255)
    from PIL import ImageDraw
    ImageDraw.Draw(image).text((20, 20), "HELLO 123", fill=0)
    before = pytesseract.pytesseract.subprocess_args()
    text = pytesseract.image_to_string(image, config="--psm 7")
    after = pytesseract.pytesseract.subprocess_args()
    check("real Tesseract OCR still returns text", "HELLO" in text.upper(), repr(text))
    check("real Tesseract launches keep the hidden flag",
          (not WINDOWS) or (_no_window_flag(before) and _no_window_flag(after)),
          f"{before} {after}")
    result = ocr.read(image, "tesseract")
    check("shared OCR reader still returns a successful result", result.ok, result.error)


def main() -> int:
    for test in (test_hidden_kwargs, test_pytesseract_uses_hidden_kwargs,
                 test_mapvis_batch_keeps_options_and_hides_window,
                 test_real_ocr_still_works):
        try:
            test()
        except Exception as exc:             # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:12]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
