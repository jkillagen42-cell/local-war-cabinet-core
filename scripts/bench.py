"""Measure the analysis path with the settings the app really uses.

Usage: python -u scripts/bench.py [image]
Steps: cold start, warm full frame, focus crop, cached answer, OCR, change detection.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import capture, ocr, vision  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.ollama import Ollama  # noqa: E402


def timeit(label: str, func, *args, **kwargs):
    started = time.time()
    value = func(*args, **kwargs)
    elapsed = time.time() - started
    print(f"{label:<44} {elapsed:7.2f} s", flush=True)
    return value, elapsed


def main() -> int:
    image_path = sys.argv[1] if len(sys.argv) > 1 else str(
        Path("C:/Users/<user>/AppData/Local/Temp/lwc_fixture.png"))
    settings = Settings.load()
    client = Ollama(settings.ollama_url)
    model = settings.vision_model
    ctx = settings.vision_num_ctx
    print(f"image   {image_path}")
    print(f"model   {model}, num_ctx {ctx}", flush=True)

    client.unload()
    time.sleep(2)
    print(f"loaded before: {client.loaded_models() or 'none'}", flush=True)
    print("-" * 58, flush=True)

    image = Image.open(image_path)
    print(f"source size: {image.width}x{image.height}", flush=True)
    timeit("OCR (multi-pass)", ocr.read, image, settings.tesseract_cmd)

    _r, cold = timeit("vision, cold (includes one model load)", vision.analyse,
                      client, model, image_path, "call_of_war", "", num_ctx=ctx)
    print(f"  tokens: {client.last_stats}", flush=True)
    _r, warm = timeit("vision, warm, full frame (1024 wide)", vision.analyse,
                      client, model, image_path, "call_of_war", "", num_ctx=ctx)
    print(f"  tokens: {client.last_stats}", flush=True)

    box = (image.width // 3, image.height // 6, image.width, int(image.height * 0.8))
    _r, focus = timeit("vision, focus crop (changed area only)", vision.analyse,
                       client, model, image_path, "call_of_war", "",
                       detail="focus", focus_box=box, num_ctx=ctx)
    print(f"  tokens: {client.last_stats}", flush=True)

    fingerprint = capture.fingerprint(image)
    cache = {"fingerprint": fingerprint, "result": {"screen": "cached"}}
    _r, cached = timeit("cached result (no model call)", lambda: cache["result"]
                        if capture.difference(cache["fingerprint"], fingerprint) < 8 else None)

    changed = image.copy()
    changed.paste((255, 255, 255), (400, 300, 700, 500))
    _r, detect = timeit("change detection + changed box",
                        lambda: (capture.difference(fingerprint, capture.fingerprint(changed)),
                                 capture.changed_box(image, changed)))
    print(f"  changed box: {capture.changed_box(image, changed)}", flush=True)

    print("-" * 58, flush=True)
    print(f"loaded after: {client.loaded_models() or 'none'}", flush=True)
    print(f"summary: cold {cold:.1f}s, warm {warm:.1f}s, focus {focus:.1f}s, "
          f"cache {cached * 1000:.1f}ms, ocr-reuse detect {detect * 1000:.0f}ms", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
