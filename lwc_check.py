"""Environment check for Local War Cabinet. Read-only, changes nothing.

Run: python lwc_check.py
"""
from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lwc import db, ocr  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.ollama import Ollama  # noqa: E402
from lwc.paths import db_path, user_dir  # noqa: E402


def main() -> int:
    settings = Settings.load()
    print("Local War Cabinet - environment check")
    print(f"  python          {platform.python_version()} ({sys.executable})")
    print(f"  platform        {platform.system()} {platform.release()}")
    print(f"  data folder     {user_dir()}")

    tesseract = shutil.which(settings.tesseract_cmd) or settings.tesseract_cmd
    print(f"  tesseract       {tesseract}  ({'ok' if ocr.available(settings.tesseract_cmd) else 'NOT FOUND'})")

    try:
        import PIL
        print(f"  pillow          {PIL.__version__}")
    except ImportError:
        print("  pillow          MISSING - run: python -m pip install -r requirements.txt")

    client = Ollama(settings.ollama_url)
    print(f"  ollama          {settings.ollama_url}  ({'reachable' if client.available() else 'NOT REACHABLE'})")
    if client.available():
        for model in client.models():
            caps = ", ".join(model["capabilities"]) or "unknown"
            marker = ""
            if model["name"] == settings.vision_model:
                marker = "  <- vision model in use"
            elif model["name"] == settings.text_model:
                marker = "  <- text model in use"
            print(f"    {model['name']:<28} {model['size_gb']:>5} GB  [{caps}]{marker}")
        vision_models = [m["name"] for m in client.models() if "vision" in m["capabilities"]]
        if settings.vision_model not in vision_models:
            print(f"  WARNING: {settings.vision_model} does not report the vision capability. "
                  "Pick another model in Settings.")

    path = db.init_db()
    print(f"  database        {path}")
    for row in db.rulesets():
        units = len(db.units_for(row["id"]))
        print(f"    {row['name']:<22} verified {row['verified_on']}  {units} unit rows")
    print(f"  campaigns       {len(db.campaigns())}")
    print(f"  captures        {len(list((user_dir() / 'captures').glob('*.png')))} files")
    print(f"  settings file   {settings.vision_model} / {settings.text_model}, "
          f"keep model loaded: {settings.keep_model_loaded}, vision context: {settings.vision_num_ctx}")
    print(f"  cached answers  reused within {settings.reuse_cached_seconds}s when the screen did not change")
    backups = list((user_dir() / "backups").glob("cabinet-*.db"))
    print(f"  backups         {len(backups)} copies in {user_dir() / 'backups'}")
    if settings.vision_num_ctx > 8192:
        print("  WARNING: a vision context above 8192 needs more VRAM than 8 GB. It will run on the CPU "
              "and be much slower. Use 4096 unless answers get cut off.")
    print("\nAll checks are local. No network call leaves this computer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
