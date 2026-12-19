"""End-to-end check of OCR + local vision model on one image.

Usage: python scripts/smoke_vision.py <image> [game]
Prints the OCR text, the raw model reply and the normalised result.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import ocr, vision  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.ollama import Ollama  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    image_path = sys.argv[1]
    settings = Settings.load()
    result_ocr = ocr.read(Image.open(image_path), settings.tesseract_cmd)
    print(f"OCR ok={result_ocr.ok} error={result_ocr.error}")
    print("--- OCR text ---")
    print(result_ocr.text[:1500])
    print("--- parsed ---")
    print("day", result_ocr.day, "percentages", result_ocr.percentages,
          "resources", result_ocr.resource_candidates)

    client = Ollama(settings.ollama_url)
    print(f"--- vision: {settings.vision_model} ---")
    started = time.time()
    result, raw, error = vision.analyse(
        client, settings.vision_model, image_path, sys.argv[2] if len(sys.argv) > 2 else "call_of_war",
        result_ocr.text, keep_loaded=False,
    )
    print(f"elapsed {time.time() - started:.1f}s error={error}")
    print("--- raw reply ---")
    print(raw[:2500])
    print("--- normalised ---")
    print(json.dumps(result, indent=1)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
