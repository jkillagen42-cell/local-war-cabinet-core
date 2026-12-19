"""Measure the effect of the context size on speed and VRAM use.

Ollama gives the vision model a very large default context. That fills the 8 GB
card and pushes layers onto the CPU. This script compares the default with a
small context and prints time, tokens and how much stays in VRAM.

Usage: python -u scripts/ctx_test.py [image]
"""
from __future__ import annotations

import sys
import time
import urllib.request
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc.ollama import Ollama, encode_image, OllamaError  # noqa: E402
from lwc.config import Settings  # noqa: E402


def vram_state(client: Ollama) -> str:
    try:
        data = client._get("/api/ps")
    except OllamaError:
        return "ollama not reachable"
    parts = []
    for model in data.get("models", []):
        parts.append(f"{model['name']} ran_in_gpu={model.get('size_vram', 0) / 1e9:.2f}GB "
                     f"total={model.get('size', 0) / 1e9:.2f}GB ctx={model.get('context_length')}")
    return "; ".join(parts) or "no model loaded"


def run(client: Ollama, model: str, image: str, ctx: int | None, num_predict: int = 220):
    client.unload()
    time.sleep(1.5)
    payload = {
        "model": model,
        "prompt": "List each army you see: owner, province, unit types and counts. Keep it short.",
        "images": [encode_image(image)],
        "stream": False,
        "think": False,
        "options": {"num_predict": num_predict, "temperature": 0.1},
        "keep_alive": "5m",
    }
    if ctx:
        payload["options"]["num_ctx"] = ctx
    started = time.time()
    request = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    reply = json.loads(urllib.request.urlopen(request, timeout=900).read())
    elapsed = time.time() - started
    print(f"num_ctx={ctx or 'model default'}: {elapsed:.1f}s, "
          f"load {reply.get('load_duration', 0) / 1e9:.1f}s, "
          f"prompt {reply.get('prompt_eval_count')} tok, out {reply.get('eval_count')} tok, "
          f"generation {reply.get('eval_duration', 0) / 1e9:.1f}s", flush=True)
    print(f"  gpu after: {vram_state(client)}", flush=True)
    print(f"  reply: {(reply.get('response') or '')[:180].replace(chr(10), ' ')}", flush=True)
    return elapsed


def main() -> int:
    image = sys.argv[1] if len(sys.argv) > 1 else str(Path("C:/Users/<user>/AppData/Local/Temp/lwc_fixture.png"))
    settings = Settings.load()
    client = Ollama(settings.ollama_url)
    print(f"image {image}, model {settings.vision_model}", flush=True)
    print(f"start: {vram_state(client)}", flush=True)
    default_time = run(client, settings.vision_model, image, None)
    small_time = run(client, settings.vision_model, image, 4096)
    if small_time:
        print(f"\nspeed-up with num_ctx=4096: {default_time / small_time:.1f}x", flush=True)
    client.unload()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
