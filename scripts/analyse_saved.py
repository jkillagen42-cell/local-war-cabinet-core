"""Analyse one saved screenshot with the app's vision settings and print JSON."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import ocr, vision  # noqa: E402
from lwc.analysis import analyser  # noqa: E402
from lwc.config import Settings  # noqa: E402

IMAGE = sys.argv[1]
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/Users/<user>/AppData/Local/Temp/lwc_saved_analysis.json")


def main() -> int:
    settings = Settings.load()
    image = Image.open(IMAGE)
    started = time.time()
    text = ocr.read(image, settings.tesseract_cmd).text if ocr.available(settings.tesseract_cmd) else ""
    ocr_s = time.time() - started
    client = vision.Ollama(settings.ollama_url)
    started = time.time()
    state, raw, error = vision.analyse(
        client, settings.vision_model, IMAGE, "call_of_war", ocr_text=text,
        keep_loaded=settings.keep_model_loaded, num_ctx=settings.vision_num_ctx,
        image_width=settings.vision_image_width)
    vision_s = time.time() - started
    from lwc import mapread
    fallback = mapread.find_provinces(text)
    if fallback and not state.get("provinces"):
        state["provinces"] = [{"name": p["name"], "owner": None, "relation": "unknown",
                               "morale": p["morale"], "terrain": "unknown",
                               "confidence": p["confidence"],
                               "evidence_class": "observed"} for p in fallback]
    recs = analyser(state, [], "Allies", {})
    changes = []
    payload = {
        "image": IMAGE, "ocr_seconds": round(ocr_s, 2), "vision_seconds": round(vision_s, 2),
        "stats": client.last_stats, "error": error, "ocr_text": text,
        "state": state, "raw": raw, "changes": changes,
        "recommendations": recs,
    }
    OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"ocr {ocr_s:.1f}s vision {vision_s:.1f}s error={error!r}")
    print("stats", client.last_stats)
    for key in ("day", "resources", "armies", "provinces", "diplomacy", "notes"):
        print(f"{key}: {json.dumps(state.get(key), ensure_ascii=False)[:600]}")
    print(f"recommendations: {len(recs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
