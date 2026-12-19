"""Analyse a live game window with the same code path the app uses.

Usage: python -u scripts/live_game_check.py ["Call of War"]
Prints OCR text, the vision model's reading, timings and recommendations, so the
result can be checked against the screen by eye.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import capture, ocr, vision  # noqa: E402
from lwc.analysis import analyser  # noqa: E402
from lwc.config import Settings  # noqa: E402

TITLE = sys.argv[1] if len(sys.argv) > 1 else "Call of War"
OUT = Path("C:/Users/<user>/AppData/Local/Temp/lwc_live_game.png")


def pick():
    windows = capture.list_windows()
    hits = [w for w in windows if TITLE.lower() in w.title.lower()]
    # The game itself is the WebView2 window with the longest title.
    hits.sort(key=lambda w: ("webview" not in w.process.lower(), -len(w.title)))
    return hits[0] if hits else None


def main() -> int:
    window = pick()
    if window is None:
        print(f"no window matching {TITLE!r}")
        return 1
    print(f"window: {window.label()}", flush=True)

    started = time.time()
    image, method = capture.capture_window(window)
    print(f"capture: {method}, {image.size[0]}x{image.size[1]}, "
          f"{time.time() - started:.2f}s", flush=True)
    image.save(OUT)

    settings = Settings.load()
    started = time.time()
    ok = ocr.available(settings.tesseract_cmd)
    text = ocr.read(image, settings.tesseract_cmd).text if ok else ""
    print(f"OCR: {'ok' if ok else 'engine missing'}, {time.time() - started:.2f}s, "
          f"{len(text)} chars", flush=True)
    print("--- OCR text ---")
    print(text[:1500])
    print("--- end OCR ---", flush=True)

    started = time.time()
    client = vision.Ollama(settings.ollama_url)
    state, raw, error = vision.analyse(
        client, settings.vision_model, str(OUT), "call_of_war",
        ocr_text=text, keep_loaded=settings.keep_model_loaded,
        num_ctx=settings.vision_num_ctx)
    elapsed = time.time() - started
    print(f"vision: {elapsed:.1f}s error={error!r} stats={client.last_stats}", flush=True)
    result = state
    print(json.dumps(result, indent=2)[:4000], flush=True)

    recs, changes = analyser(result, [], game_hint="call_of_war")
    print("--- recommendations ---")
    for r in recs[:8]:
        print(f"[{r['priority']}] {r['title']}  ({r.get('confidence')})")
        print(f"  observation: {r.get('evidence')}")
        print(f"  action     : {r.get('action')}")
        print(f"  risk       : {r.get('risk')}")
    print("--- changes ---")
    print(changes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
