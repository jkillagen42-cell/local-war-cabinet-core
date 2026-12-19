"""Full pipeline check on one screenshot: OCR -> local vision -> rules -> briefing.

Usage: python scripts/smoke_pipeline.py <image> [campaign-name]
Writes a campaign row so the memory path is exercised too.
This is a smoke test, not proof of accuracy on a real game screen.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import analysis, campaign, db, ocr, vision  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.ollama import Ollama  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    image_path = sys.argv[1]
    settings = Settings.load()
    db.init_db()
    ruleset = db.active_ruleset(settings.game)
    units = db.units_for(ruleset["id"], "Allies")
    modifiers = {r["key"]: r["value"] for r in db.rules(ruleset["id"], "doctrine_modifiers")}

    ocr_result = ocr.read(Image.open(image_path), settings.tesseract_cmd)
    print(f"OCR ok={ocr_result.ok} day={ocr_result.day} "
          f"resources={ocr_result.resource_candidates}")

    client = Ollama(settings.ollama_url)
    started = time.time()
    result, raw, error = vision.analyse(
        client, settings.vision_model, image_path, settings.game, ocr_result.text,
        keep_loaded=settings.keep_model_loaded,
    )
    print(f"vision {settings.vision_model}: {time.time() - started:.1f}s error={error!r}")
    debug_path = Path("C:/Users/<user>/AppData/Local/Temp/lwc_pipeline_run.json")
    debug_path.write_text(json.dumps({"raw": raw, "result": result}, indent=1), encoding="utf-8")
    print(f"raw + result written to {debug_path}")
    print(f"armies={len(result.get('armies', []))} provinces={len(result.get('provinces', []))} "
          f"diplomacy={len(result.get('diplomacy', []))}")
    if not result:
        print(raw[:1500])
        return 1

    campaign_id = db.create_campaign(f"smoke test {time.strftime('%H:%M:%S')}", settings.game)
    result["observed_at"] = db.now_iso()
    record = campaign.record_analysis(campaign_id, result, image_path)
    intel = campaign.intel_with_units(campaign_id)
    state = analysis.build_state(result, intel)
    recommendations = analysis.analyser(state, units, settings.doctrine, modifiers)

    print(f"\ncampaign #{campaign_id} stored, {len(intel)} intel rows")
    print("changes:", *record["changes"], sep="\n  ")
    print(f"\n{len(recommendations)} recommendations:")
    for rec in recommendations:
        print(f"\n[{rec['priority']}] {rec['title']}  ({rec['category']}, confidence {rec['confidence']})")
        print(f"  observation: {rec['evidence']}")
        print(f"  action     : {rec['action']}")
        if rec.get("risk"):
            print(f"  risk       : {rec['risk']}")
        if rec.get("stats", {}).get("win_rate_pct") is not None:
            print(f"  simulation : win {rec['stats']['win_rate_pct']:.0f}%")
    print("\nanswer to 'What is my best strategic move right now?':")
    print(" ", analysis.resolve_answer("What is my best strategic move right now?", state, recommendations))
    print("\nraw result keys:", json.dumps({k: type(v).__name__ for k, v in result.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
