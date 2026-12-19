"""Phase 3 checks: faster map reading and bounded live scheduling.

Run: python tests/test_phase3.py

Uses the real gameplay captures. No vision model is called.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = Path(tempfile.mkdtemp(prefix="lwc_phase3_data_"))
EVID = Path(tempfile.mkdtemp(prefix="lwc_phase3_ev_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVID)

from PIL import Image, ImageOps  # noqa: E402

from lwc import db, intel, live, mapvis  # noqa: E402
from lwc.live import LiveRecon  # noqa: E402

CAPTURES = ROOT / "tests" / "fixtures" / "real_gameplay_20261216"
FAR = CAPTURES / "capture-120949.png"
NEAR = CAPTURES / "capture-121102.png"
OLD_FRAMES = ROOT / "tests" / "fixtures" / "real_20261216"
CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_db(prefix="lwc_phase3_db_"):
    path = Path(tempfile.mkdtemp(prefix=prefix)) / "cabinet.db"
    db.init_db(path=path)
    cid = db.create_campaign("Phase 3 campaign", "call_of_war", path=path)
    return path, cid


def test_cache_and_batch_results():
    cache = mapvis.MapReadCache()
    start = time.perf_counter()
    far = mapvis.read_map(FAR, cache=cache)
    far_wall = time.perf_counter() - start
    check("first far read uses no cached view",
          far["cache"]["view_hit"] is False, str(far["cache"]))
    check("far read keeps exact labels and values",
          {item["name"] for item in far["labels"]} ==
          {"Chicago", "Toledo", "Gary", "Cleveland", "Peoria", "Champaign",
           "Dayton", "Cincinnati", "Charleston"}
          and len(far["counters"]) == 16 and len(far["rejected_counters"]) == 22
          and [item["stockpile"] for item in far["top_bar"]["slots"]] ==
          [30000, 3200, 3700, 661, 5500, 1000, 2173],
          f"labels={len(far['labels'])} counters={len(far['counters'])}")
    check("far read is faster than the 9-12 s baseline", far_wall < 8.0,
          f"{far_wall:.2f} s")
    start = time.perf_counter()
    repeat = mapvis.read_map(FAR, cache=cache)
    repeat_wall = time.perf_counter() - start
    check("same view is a cache hit", repeat["cache"]["view_hit"] is True,
          str(repeat["cache"]))
    check("same view needs no new OCR work",
          repeat["cache"]["ocr_misses"] == 0 and repeat["cache"]["ocr_hits"] >= 7,
          str(repeat["cache"]))
    check("cached read is fast", repeat_wall < 1.0, f"{repeat_wall:.2f} s")
    check("cached read returns the same information",
          [(x["name"], x["confidence"], x["box"]) for x in repeat["labels"]] ==
          [(x["name"], x["confidence"], x["box"]) for x in far["labels"]]
          and [(x["count"], x["box"], x["province"]) for x in repeat["counters"]] ==
          [(x["count"], x["box"], x["province"]) for x in far["counters"]]
          and repeat["top_bar"]["slots"] == far["top_bar"]["slots"])
    near = mapvis.read_map(NEAR, cache=cache)
    check("a different map view is not a cache hit",
          near["cache"]["view_hit"] is False, str(near["cache"]))
    check("different view keeps Holton and Olathe",
          {item["name"] for item in near["labels"]} == {"Holton", "Olathe"}
          and len(near["counters"]) == 7 and near["rejected_counters"] == [],
          f"{near['labels']} {len(near['counters'])}")


def test_topbar_batch_and_cache():
    cache = mapvis.MapReadCache()
    calls = {"n": 0}
    original_batch = mapvis._batch_tesseract_pages

    def counting_batch(*args, **kwargs):
        calls["n"] += 1
        return original_batch(*args, **kwargs)

    mapvis._batch_tesseract_pages = counting_batch
    try:
        with Image.open(FAR) as image:
            far_image = image.convert("RGB")
        first = mapvis.read_top_bar(far_image, cache=cache)
        after_first = calls["n"]
        second = mapvis.read_top_bar(far_image, cache=cache)
        after_second = calls["n"]
    finally:
        mapvis._batch_tesseract_pages = original_batch
    expected = [("slot_1", 30000), ("slot_2", 3200), ("slot_3", 3700),
                ("slot_4", 661), ("slot_5", 5500), ("slot_6", 1000), ("gold", 2173)]
    check("top bar batch returns all exact values",
          [(s["slot"], int(s["stockpile"])) for s in first["slots"]] == expected
          and first["rejected"] == [], str(first["slots"]))
    check("top bar uses two batched OCR calls for stockpiles and production",
          after_first == 2, str(after_first))
    check("unchanged top bar is served from cache",
          after_second == after_first and second["slots"] == first["slots"],
          f"{after_first} -> {after_second}")


def test_batch_fallback_is_identical():
    original_batch = mapvis._batch_tesseract_pages
    with Image.open(NEAR) as image:
        rgb = image.convert("RGB")
    viewport, _info = mapvis.viewport_image(rgb)
    boxes = [(300, 535, 50, 24), (1170, 604, 51, 25), (348, 658, 51, 24)]
    config = "--psm 7 -c tessedit_char_whitelist=0123456789"
    items = []
    for box in boxes:
        x, y, w, h = box
        base = ImageOps.autocontrast(viewport.crop((x, y, x + w, y + h)).convert("L"))
        items.append((base.resize((w * 5, h * 5), Image.LANCZOS), config))
    batched = mapvis._ocr_text_many(items)
    try:
        mapvis._batch_tesseract_pages = lambda *args, **kwargs: None
        fallback = mapvis._ocr_text_many(items)
    finally:
        mapvis._batch_tesseract_pages = original_batch
    check("batched and fallback single OCR give the same text",
          [mapvis._clean_digit(t.strip()) for t in batched] ==
          [mapvis._clean_digit(t.strip()) for t in fallback] == ["2", "4", "1"],
          f"{batched} vs {fallback}")


def test_adaptive_capture_backoff():
    path, cid = fresh_db()
    engine = LiveRecon(cid, db_path=path, interval=1.0)
    engine.recorder = SimpleNamespace(interval=1.0)
    engine._on_frame({"path": "frame-a.jpg", "index": 1, "at": 1.0})
    check("first frame keeps the base interval",
          engine.queue.depth == 1 and engine.recorder.interval == 1.0
          and engine.stats["adaptive_backoffs"] == 0,
          f"depth={engine.queue.depth} interval={engine.recorder.interval}")
    engine._on_frame({"path": "frame-b.jpg", "index": 2, "at": 2.0})
    check("a waiting frame makes capture back off",
          engine.recorder.interval == 2.0 and engine.stats["adaptive_backoffs"] == 1
          and engine.queue.dropped == 1,
          f"interval={engine.recorder.interval} dropped={engine.queue.dropped}")
    check("backlog stays bounded to one newest frame",
          engine.queue.depth == 1 and engine.queue.take_settled(0.0)["path"] == "frame-b.jpg")
    engine._on_frame({"path": "frame-c.jpg", "index": 3, "at": 3.0})
    check("capture returns to the base interval when the queue is empty",
          engine.recorder.interval == 1.0 and engine.queue.depth == 1,
          f"interval={engine.recorder.interval}")


def test_live_map_fast_path_and_panel_safety():
    path, cid = fresh_db()
    calls = {"n": 0}
    original_reader = live.collect.read_screen

    def fake_reader(path_arg, tesseract_cmd="tesseract"):
        calls["n"] += 1
        return {"path": str(path_arg), "screen": "unknown", "label": "Unknown screen",
                "confidence": 0.2, "text": "", "ok": False, "error": None,
                "reader": "full OCR"}

    live.collect.read_screen = fake_reader
    try:
        engine = LiveRecon(cid, db_path=path, map_recognition=True)
        engine.session = "fast-path"
        engine.last_screen = "unknown"
        first = engine.process_frame({"path": str(FAR), "index": 1, "at": 1.0})
        check("first map frame still uses the reader then map fallback",
              calls["n"] == 1 and first["screen"] == "strategic_map"
              and first["added"] == 33, str(first))
        before_calls = calls["n"]
        engine.last_screen = "strategic_map"
        check("no-panel map frame is safe for the map fast path",
              engine._map_fast_path_safe(str(FAR)) is True)
        check("a real open panel blocks the map fast path",
              engine._map_fast_path_safe(str(OLD_FRAMES / "frame-0003.jpg")) is False)
        second = engine.process_frame({"path": str(FAR), "index": 2, "at": 2.0})
        check("continuing map frame skips the duplicate full-screen OCR",
              calls["n"] == before_calls, f"reader calls {calls['n']}")
        check("continuing map frame reuses cached view and matches records",
              second["screen"] == "strategic_map" and second["added"] == 0
              and second["matched"] == 33 and engine.stats["map_cache_view_hits"] >= 1,
              str(second))
        check("cached view is recorded in provenance",
              any((row["provenance"].get("map_visual") or {}).get("cache", {}).get("view_hit")
                  for row in intel.records(cid, path=path)))
    finally:
        live.collect.read_screen = original_reader


def main() -> int:
    tests = (
        test_cache_and_batch_results,
        test_topbar_batch_and_cache,
        test_batch_fallback_is_identical,
        test_adaptive_capture_backoff,
        test_live_map_fast_path_and_panel_safety,
    )
    for test in tests:
        try:
            test()
        except Exception as exc:                 # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:20]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
