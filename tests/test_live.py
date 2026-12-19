"""Phase 1 checks: live reconnaissance worker, provisional records, conflicts, UI.

Most checks use a fake capture and a fake reader so they are fast and repeatable.
The last check replays the 11 real frames of recording 20261216-105929 through
the same live path with the real OCR reader. Those frames are not ground truth.
No model is called anywhere in this file.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = Path(tempfile.mkdtemp(prefix="lwc_live_data_"))
EVID = Path(tempfile.mkdtemp(prefix="lwc_live_ev_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVID)

from PIL import Image  # noqa: E402

from lwc import capture, collect, db, intel, live, retention  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.live import LatestQueue, LiveRecon, replay_frames  # noqa: E402
from lwc.recorder import Recorder  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "real_20261216"
CHECKS = {"passed": 0, "failed": 0, "messages": []}
FORBIDDEN = {"abledorf linkier", "abledorf", "linkier", "tration", "provinces",
             "administration", "governor", "buildings", "stock market", "all offers"}
EXPECTED_SCREENS = {
    1: "strategic_map", 2: "espionage", 3: "province_admin", 4: "strategic_map",
    5: "army_info", 6: "army_info", 7: "army_info", 8: "strategic_map",
    9: "stock_market", 10: "stock_market", 11: "strategic_map",
}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_db():
    path = Path(tempfile.mkdtemp(prefix="lwc_live_db_")) / "cabinet.db"
    db.init_db(path=path)
    first = db.create_campaign("Live A", "call_of_war", path=path)
    second = db.create_campaign("Live B", "call_of_war", path=path)
    return path, first, second


class FakeWindow:
    handle = 0

    def label(self):
        return "Fake game window  [fake.exe]  320x200"


def province_item(path, rows, confidence=0.75, reader="panel OCR"):
    return {
        "path": str(path), "screen": "province_admin", "label": "Province Administration",
        "confidence": 0.9, "text": "PROVINCE ADMINISTRATION", "reader": reader,
        "panel": {"box": [100, 100, 1332, 893], "title": "Province Administration",
                  "fraction": 0.5},
        "table": {"status": "read", "rows": len(rows), "reason": ""},
        "province_rows": [dict(row, confidence=confidence, raw=row["name"]) for row in rows],
        "seconds": 0.01,
    }


def make_reader(rows, confidence=0.75, screen="province_admin"):
    calls = {"n": 0, "paths": []}

    def reader(path, tesseract_cmd="tesseract"):
        calls["n"] += 1
        calls["paths"].append(str(path))
        if screen == "province_admin":
            return province_item(path, rows, confidence=confidence)
        if screen == "stock_market":
            return {"path": str(path), "screen": "stock_market", "label": "Stock Market",
                    "confidence": 0.9, "text": "STOCK MARKET", "reader": "panel OCR",
                    "panel": {"box": [100, 100, 1332, 893], "title": "Stock Market"},
                    "seconds": 0.01}
        if screen == "strategic_map":
            return {"path": str(path), "screen": "strategic_map", "label": "Strategic Map",
                    "confidence": 0.9, "text": "MINNEAPOLIS", "reader": "full OCR",
                    "seconds": 0.01}
        raise ValueError(f"unknown fake screen {screen}")

    return reader, calls


def wait_until(predicate, timeout=8.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


# ------------------------------------------------------------------- queue


def test_latest_queue_latest_only():
    q = LatestQueue()
    q.put({"i": 1})
    q.put({"i": 2})
    q.put({"i": 3})
    check("queue keeps only the latest frame", q.depth == 1 and q.put_count == 3, str(q.depth))
    check("queue counts replaced frames", q.dropped == 2, str(q.dropped))
    item = q.take_settled(0.02, threading.Event())
    check("queue returns the newest frame", item == {"i": 3}, str(item))
    check("queue is empty after take", q.depth == 0)

    result = {}

    def take():
        result["item"] = q.take_settled(0.25, threading.Event())

    q.put({"i": 1})
    thread = threading.Thread(target=take)
    thread.start()
    time.sleep(0.05)
    q.put({"i": 2})
    time.sleep(0.05)
    q.put({"i": 3})
    thread.join(timeout=2)
    check("settle wait drops unstable frames and returns the last one",
          result.get("item") == {"i": 3}, str(result))
    check("settle wait counts dropped frames", q.dropped == 4, str(q.dropped))

    stop = threading.Event()
    stop.set()
    q.put({"i": 9})
    check("stopped queue returns None at once", q.take_settled(0.5, stop) is None)
    q.close()
    q.put({"i": 10})
    check("closed queue ignores new frames", q.depth == 0)
    check("closed queue returns None", q.take_settled(0.01, None) is None)


# ---------------------------------------------------------------- recorder


def test_recorder_dedupe_and_callbacks():
    folder = Path(tempfile.mkdtemp(prefix="lwc_live_rec_"))
    dark = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
    light = Image.effect_noise((320, 200), 90).convert("RGB")
    frames = [dark, dark.copy(), light, light.copy(), dark.copy()]
    state = {"index": 0}

    def fake_capture(window):
        index = min(state["index"], len(frames) - 1)
        state["index"] += 1
        return frames[index].copy(), "fake"

    original = capture.capture_window
    capture.capture_window = fake_capture
    try:
        seen: list[dict] = []
        recorder = Recorder(FakeWindow(), folder, interval=0.4, on_change=seen.append)
        recorder.folder.mkdir(parents=True, exist_ok=True)
        for _ in range(len(frames)):
            recorder._capture_once()
    finally:
        capture.capture_window = original
    check("recorder keeps only changed frames", len(recorder.frames) == 3,
          str(len(recorder.frames)))
    check("recorder rejects duplicate frames", recorder.duplicates == 2,
          str(recorder.duplicates))
    check("on-change callback fires once per kept frame", len(seen) == 3, str(len(seen)))
    check("callback frame has path and index",
          all(Path(item["path"]).exists() and item["index"] for item in seen), str(seen[:1]))


# ---------------------------------------------------------------- lifecycle


def test_live_lifecycle_pause_resume_stop():
    path, cid, _other = fresh_db()
    rec_root = Path(tempfile.mkdtemp(prefix="lwc_live_root_"))
    dark = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
    light = Image.effect_noise((320, 200), 90).convert("RGB")
    counter = {"n": 0}

    def fake_capture(window):
        counter["n"] += 1
        return (dark if counter["n"] % 2 else light).copy(), "fake"

    reader, calls = make_reader([
        {"name": "Chicago", "morale": 80, "production": [100, 50]},
        {"name": "Gary", "morale": 70, "production": [40]},
    ])
    original_capture = capture.capture_window
    original_min = capture.is_minimized
    capture.capture_window = fake_capture
    capture.is_minimized = lambda window: False
    engine = LiveRecon(cid, window=FakeWindow(), root=rec_root, interval=0.4,
                       settle_seconds=0.05, min_confidence=0.65, db_path=path,
                       reader=reader, auto_pause_minimized=True)
    try:
        check("live engine starts", engine.start() is True)
        check("live engine reports running", engine.running is True)
        check("one live worker thread exists",
              sum(1 for t in threading.enumerate() if t.name == "lwc-live-worker") == 1)
        check("start twice is refused", engine.start() is False)
        check("frames are analysed", wait_until(lambda: engine.snapshot()["analyzed"] >= 1),
              str(engine.snapshot()))
        snap = engine.snapshot()
        check("snapshot shows observing state", snap["state"] == "observing", snap["state"])
        check("snapshot shows the current screen",
              snap["screen"] == "province_admin" and "Province" in snap["screen_label"],
              str(snap["screen_label"]))
        check("snapshot shows provisional count", snap["provisional"] >= 4,
              str(snap["provisional"]))
        check("snapshot says AI vision is off", snap["vision_active"] is False)
        check("snapshot shows last read time",
              isinstance(snap["last_read_seconds"], (int, float)), str(snap["last_read_seconds"]))
        check("snapshot shows last successful observation",
              "Province Administration" in snap["last_success"], snap["last_success"])
        check("session folder and frames exist",
              (rec_root / engine.session).is_dir()
              and any((rec_root / engine.session).glob("frame-*.jpg")), str(rec_root))
        stored = intel.records(cid, include_stale=False, path=path)
        check("live records are provisional, never confirmed",
              stored and all(row["status"] == "provisional" and row["confirmed"] == 0
                             for row in stored), str([(r["status"], r["confirmed"]) for r in stored[:2]]))
        check("live record source screenshot exists",
              all(Path(row["source"]).exists() for row in stored), str(stored[0]["source"]))

        check("pause works", engine.pause() is True)
        time.sleep(0.25)
        paused_at = engine.snapshot()["analyzed"]
        time.sleep(0.9)
        check("paused engine does not analyse new frames",
              engine.snapshot()["analyzed"] == paused_at,
              f"{paused_at} -> {engine.snapshot()['analyzed']}")
        check("snapshot shows paused state", engine.snapshot()["state"] == "paused",
              engine.snapshot()["state"])
        check("pause twice is refused", engine.pause() is False)
        check("resume works", engine.resume() is True)
        check("resumed engine analyses again",
              wait_until(lambda: engine.snapshot()["analyzed"] > paused_at),
              str(engine.snapshot()["analyzed"]))
        summary = engine.stop()
        check("stop writes the session index",
              (rec_root / engine.session / "index.json").exists(), str(rec_root / engine.session))
        check("stop ends the worker", engine.running is False)
        check("stop summary counts analysed frames", summary["analyzed"] >= 2, str(summary))
        check("stop summary counts provisional records", summary["provisional_added"] >= 4,
              str(summary))
        check("no live worker thread remains",
              sum(1 for t in threading.enumerate() if t.name == "lwc-live-worker") == 0)
        check("snapshot shows off after stop", engine.snapshot()["state"] == "off")
        check("stop twice is safe", isinstance(engine.stop(), dict))
    finally:
        engine.stop()
        capture.capture_window = original_capture
        capture.is_minimized = original_min


def test_auto_pause_when_minimized():
    path, cid, _other = fresh_db()
    rec_root = Path(tempfile.mkdtemp(prefix="lwc_live_min_"))
    dark = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
    light = Image.effect_noise((320, 200), 90).convert("RGB")
    counter = {"n": 0}
    flag = {"minimized": True}

    def fake_capture(window):
        counter["n"] += 1
        return (dark if counter["n"] % 2 else light).copy(), "fake"

    reader, _calls = make_reader([
        {"name": "Chicago", "morale": 80, "production": [100]},
        {"name": "Gary", "morale": 70, "production": [40]},
    ])
    original_capture = capture.capture_window
    original_min = capture.is_minimized
    capture.capture_window = fake_capture
    capture.is_minimized = lambda window: flag["minimized"]
    engine = LiveRecon(cid, window=FakeWindow(), root=rec_root, interval=0.4,
                       settle_seconds=0.05, db_path=path, reader=reader,
                       auto_pause_minimized=True)
    try:
        engine.start()
        time.sleep(0.8)
        check("minimised game stops capture", counter["n"] == 0, str(counter["n"]))
        check("minimised game stops analysis", engine.snapshot()["analyzed"] == 0)
        check("snapshot shows game minimized", engine.snapshot()["state"] == "game minimized",
              engine.snapshot()["state"])
        flag["minimized"] = False
        check("capture resumes when the game is visible again",
              wait_until(lambda: engine.snapshot()["analyzed"] >= 1), str(engine.snapshot()))
        check("capture ran after restore", counter["n"] > 0, str(counter["n"]))
        engine.stop()
    finally:
        engine.stop()
        capture.capture_window = original_capture
        capture.is_minimized = original_min


# ------------------------------------------------------- provisional records


def test_provisional_ingest_provenance_and_dedupe():
    path, cid, _other = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_live_frame_")) / "frame-0001.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    rows = [
        {"name": "Chicago", "morale": 80, "production": [100, 50]},
        {"name": "Gary", "morale": 70, "production": [40]},
    ]
    reader, _calls = make_reader(rows, confidence=0.75)
    engine = LiveRecon(cid, db_path=path, reader=reader, min_confidence=0.65)
    engine.session = "sess-1"
    result = engine.process_frame({"path": str(frame), "index": 3, "at": 1.5})
    check("high-confidence province rows are stored", result["status"] == "stored"
          and result["added"] == 4, str(result))
    stored = intel.records(cid, include_stale=False, path=path)
    check("four provisional records exist", len(stored) == 4, str(len(stored)))
    check("records are provisional and not human-confirmed",
          all(row["status"] == "provisional" and row["confirmed"] == 0
              and row["evidence_class"] == "observed" for row in stored),
          str([(r["status"], r["confirmed"]) for r in stored[:2]]))
    check("records keep the screenshot source",
          all(row["source"] == str(frame) for row in stored), str(stored[0]["source"]))
    check("records keep the reader method",
          all(row["method"] == "panel OCR" for row in stored), str(stored[0]["method"]))
    prov = stored[0]["provenance"]
    check("provenance has session, frame, screenshot, reader, crop box and time",
          prov.get("session") == "sess-1" and prov.get("frame") == 3
          and prov.get("screenshot") == str(frame) and prov.get("reader") == "panel OCR"
          and prov.get("panel_box") == [100, 100, 1332, 893]
          and bool(prov.get("observed_at")) and prov.get("method") == "ocr", str(prov))
    check("snapshot counts provisional records", engine.snapshot()["provisional"] == 4,
          str(engine.snapshot()["provisional"]))

    again = engine.process_frame({"path": str(frame), "index": 3, "at": 1.5})
    check("same frame again adds no duplicate", again["added"] == 0 and again["matched"] == 4,
          str(again))
    check("record count stays at four",
          len(intel.records(cid, path=path)) == 4,
          str(len(intel.records(cid, path=path))))

    low_reader, _ = make_reader(rows, confidence=0.45)
    engine.reader = low_reader
    low = engine.process_frame({"path": str(frame), "index": 4, "at": 2.0})
    check("low-confidence readings are not stored",
          low["status"] == "low_confidence" and low["added"] == 0, str(low))
    check("low-confidence screen goes to review", engine.snapshot()["review_count"] == 1,
          str(engine.snapshot()["review_count"]))
    check("low-confidence reading does not change the database",
          len(intel.records(cid, path=path)) == 4)

    def unreadable_reader(path_arg, tesseract_cmd="tesseract"):
        return {"path": str(path_arg), "screen": "province_admin",
                "label": "Province Administration", "confidence": 0.5, "text": "PROVINCES",
                "reader": "panel OCR",
                "table": {"status": "unreadable", "rows": 0, "reason": "table not readable"},
                "province_rows": [], "seconds": 0.01}

    engine.reader = unreadable_reader
    bad = engine.process_frame({"path": str(frame), "index": 5, "at": 2.5})
    check("unreadable table stores nothing", bad["status"] == "unreadable" and bad["added"] == 0,
          str(bad))
    check("unreadable table goes to review", engine.snapshot()["review_count"] == 2,
          str(engine.snapshot()["review_count"]))

    market_reader, _ = make_reader([], screen="stock_market")
    engine.reader = market_reader
    market = engine.process_frame({"path": str(frame), "index": 6, "at": 3.0})
    check("unsupported screen is classified and logged, not invented",
          market["status"] == "no_records" and market["records"] == 0, str(market))
    check("unsupported screen does not add a review item",
          engine.snapshot()["review_count"] == 2, str(engine.snapshot()["review_count"]))

    map_reader, _ = make_reader([], screen="strategic_map")
    engine.reader = map_reader
    map_result = engine.process_frame({"path": str(frame), "index": 7, "at": 3.5})
    check("low-confidence map label is not stored",
          map_result["status"] == "low_confidence" and map_result["added"] == 0,
          str(map_result))
    check("map label does not flood the review list",
          engine.snapshot()["review_count"] == 2, str(engine.snapshot()["review_count"]))
    check("database still has only the four province records",
          len(intel.records(cid, path=path)) == 4)

    log = intel.screen_log(cid, path=path)
    check("every analysed frame is logged", len(log) == 6, str(len(log)))
    summary = {(row["screen"], row["status"]): row["count"]
               for row in intel.screen_summary(cid, path=path)}
    check("screen log records stored, low confidence, unreadable and no-records",
          summary.get(("province_admin", "stored")) == 2
          and summary.get(("province_admin", "low_confidence")) == 1
          and summary.get(("province_admin", "unreadable")) == 1
          and summary.get(("stock_market", "no_records")) == 1
          and summary.get(("strategic_map", "low_confidence")) == 1, str(summary))
    check("screen log keeps the source screenshot",
          all(row["source"] == str(frame) for row in log), str(log[0]["source"]))


# ------------------------------------------------------- conflicts and safety


def test_conflict_detection_and_confirmed_protection():
    path, cid, _other = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_live_conf_")) / "frame-0002.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    base = {"category": "domestic", "kind": "province", "subject": "Chicago",
            "attribute": "morale", "confidence": 0.9, "source": str(frame)}
    intel.add(cid, [dict(base, value="80%", numeric=80, confirmed=1)], session="manual", path=path)
    before = intel.records(cid, include_stale=False, path=path)[0]
    # A provisional value for another province, to check replacement.
    intel.add_live(cid, [{"category": "domestic", "kind": "province", "subject": "Gary",
                          "attribute": "morale", "value": "70%", "numeric": 70,
                          "confidence": 0.75, "source": str(frame)}], session="s0", path=path)
    # A manually approved (not confirmed) value, also protected from silent change.
    intel.add(cid, [{"category": "domestic", "kind": "province", "subject": "Peoria",
                     "attribute": "morale", "value": "50%", "numeric": 50, "confidence": 0.8,
                     "evidence_class": "manual", "source": str(frame)}], session="manual", path=path)

    reader, _calls = make_reader([
        {"name": "Chicago", "morale": 66, "production": [100]},
        {"name": "Gary", "morale": 75, "production": [40]},
        {"name": "Peoria", "morale": 40, "production": [30]},
    ], confidence=0.75)
    engine = LiveRecon(cid, db_path=path, reader=reader, min_confidence=0.65)
    engine.session = "live-1"
    result = engine.process_frame({"path": str(frame), "index": 2, "at": 1.0})
    check("conflicting readings are counted", result["conflicts"] == 2, str(result))
    check("new non-conflicting values are stored", result["added"] >= 3, str(result))

    rows = intel.records(cid, path=path)
    chicago = [row for row in rows if row["subject"] == "Chicago"
               and row["attribute"] == "morale"]
    check("confirmed row is not overwritten",
          len(chicago) == 1 and chicago[0]["value"] == "80%" and chicago[0]["confirmed"] == 1
          and chicago[0]["stale"] == 0 and chicago[0]["status"] == "confirmed"
          and chicago[0]["observed_at"] == before["observed_at"],
          str([(r["value"], r["confirmed"], r["stale"], r["status"]) for r in chicago]))
    peoria = [row for row in rows if row["subject"] == "Peoria"
              and row["attribute"] == "morale"]
    check("manually approved row is not overwritten",
          len(peoria) == 1 and peoria[0]["value"] == "50%" and peoria[0]["stale"] == 0,
          str([(r["value"], r["stale"]) for r in peoria]))
    gary = [row for row in rows if row["subject"] == "Gary" and row["attribute"] == "morale"]
    check("changed provisional value marks the old row stale and adds the new one",
          len(gary) == 2 and sum(1 for r in gary if r["stale"] == 0) == 1
          and next(r for r in gary if r["stale"] == 0)["value"] == "75%"
          and next(r for r in gary if r["stale"] == 0)["status"] == "provisional",
          str([(r["value"], r["stale"], r["status"]) for r in gary]))

    conflicts = intel.conflicts(cid, path=path)
    check("two conflicts are open", len(conflicts) == 2, str(len(conflicts)))
    chicago_conflict = next(c for c in conflicts if c["subject"] == "Chicago")
    check("conflict keeps both values and the source",
          chicago_conflict["confirmed_value"] == "80%" and chicago_conflict["new_value"] == "66%"
          and chicago_conflict["source"] == str(frame)
          and chicago_conflict["status"] == "open", str(chicago_conflict))
    check("conflict payload keeps provenance",
          chicago_conflict["payload"].get("provenance", {}).get("session") == "live-1",
          str(chicago_conflict["payload"]))
    check("snapshot shows pending conflicts", engine.snapshot()["conflicts"] == 2,
          str(engine.snapshot()["conflicts"]))

    again = engine.process_frame({"path": str(frame), "index": 2, "at": 1.0})
    check("same conflict is not duplicated", again["conflicts"] == 0
          and len(intel.conflicts(cid, path=path)) == 2, str(again))

    kept = intel.resolve_conflict(chicago_conflict["id"], False, path=path)
    check("keeping the confirmed value resolves the conflict",
          kept["resolved"] == "kept_confirmed" and intel.open_conflict_count(cid, path=path) == 1,
          str(kept))
    chicago = [row for row in intel.records(cid, path=path) if row["subject"] == "Chicago"
               and row["attribute"] == "morale"]
    check("confirmed value stays after keeping it",
          len(chicago) == 1 and chicago[0]["value"] == "80%" and chicago[0]["confirmed"] == 1)

    engine.process_frame({"path": str(frame), "index": 2, "at": 1.0})
    conflicts = intel.conflicts(cid, path=path)
    chicago_conflict = next(c for c in conflicts if c["subject"] == "Chicago")
    accepted = intel.resolve_conflict(chicago_conflict["id"], True, path=path)
    check("accepting the new value resolves the conflict",
          accepted["resolved"] == "accepted_new" and accepted["value"] == "66%", str(accepted))
    chicago = [row for row in intel.records(cid, path=path) if row["subject"] == "Chicago"
               and row["attribute"] == "morale"]
    current = [row for row in chicago if row["stale"] == 0]
    old = [row for row in chicago if row["stale"] == 1]
    check("accepted value becomes human-confirmed and the old row is stale",
          len(current) == 1 and current[0]["value"] == "66%" and current[0]["confirmed"] == 1
          and current[0]["status"] == "confirmed" and current[0]["evidence_class"] == "manual"
          and len(old) == 1 and old[0]["value"] == "80%",
          str([(r["value"], r["confirmed"], r["stale"], r["status"]) for r in chicago]))
    check("accepted value keeps its provenance",
          current[0]["provenance"].get("session") == "live-1", str(current[0]["provenance"]))
    check("resolving twice is refused", _raises(lambda: intel.resolve_conflict(
        chicago_conflict["id"], True, path=path)))
    remaining = intel.conflicts(cid, path=path)
    check("only the unresolved conflict remains open",
          len(remaining) == 1 and remaining[0]["subject"] == "Peoria",
          str([(c["subject"], c["status"]) for c in remaining]))


def _raises(function) -> bool:
    try:
        function()
    except ValueError:
        return True
    return False


# ------------------------------------------------------- isolation and recovery


def test_campaign_isolation_and_screen_log():
    path, alpha, beta = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_live_iso_")) / "frame-0003.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    reader, _ = make_reader([{"name": "Chicago", "morale": 80, "production": [100]},
                             {"name": "Gary", "morale": 70, "production": [40]}])
    engine = LiveRecon(alpha, db_path=path, reader=reader)
    engine.session = "iso"
    engine.process_frame({"path": str(frame), "index": 1, "at": 0.5})
    check("campaign A has provisional records",
          intel.provisional_count(alpha, path=path) == 4,
          str(intel.provisional_count(alpha, path=path)))
    check("campaign B sees no records", intel.records(beta, path=path) == [])
    check("campaign B sees no provisional count", intel.provisional_count(beta, path=path) == 0)
    check("campaign B sees no screen log", intel.screen_log(beta, path=path) == [])
    check("campaign A screen log is separate", len(intel.screen_log(alpha, path=path)) == 1)

    other_path = Path(tempfile.mkdtemp(prefix="lwc_live_iso2_")) / "cabinet.db"
    db.init_db(path=other_path)
    other = db.create_campaign("Other DB", "call_of_war", path=other_path)
    check("another database file sees no records", intel.records(other, path=other_path) == [])
    check("another database file sees no conflicts",
          intel.open_conflict_count(other, path=other_path) == 0)


def test_crash_recovery_and_atomicity():
    path, cid, _other = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_live_crash_")) / "frame-0004.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    good_reader, _ = make_reader([{"name": "Chicago", "morale": 80, "production": [100]},
                                  {"name": "Gary", "morale": 70, "production": [40]}])
    calls = {"n": 0}

    def flaky_reader(path_arg, tesseract_cmd="tesseract"):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("OCR engine crashed")
        return good_reader(path_arg, tesseract_cmd)

    engine = LiveRecon(cid, db_path=path, reader=flaky_reader)
    engine.session = "crash"
    first = engine.process_frame({"path": str(frame), "index": 1, "at": 0.5})
    check("reader crash is reported, not raised", first["status"] == "error", str(first))
    check("reader crash adds a review item", engine.snapshot()["review_count"] == 1)
    check("reader crash stores no records", intel.records(cid, path=path) == [])
    check("reader crash is logged", intel.screen_log(cid, path=path)[0]["status"] == "error")
    ok, detail = db.integrity_check(path)
    check("database is intact after a reader crash", ok, detail)
    second = engine.process_frame({"path": str(frame), "index": 2, "at": 1.0})
    check("worker path continues after a crash", second["status"] == "stored"
          and second["added"] == 4, str(second))

    # A worker with a flaky reader stays alive and keeps processing.
    rec_root = Path(tempfile.mkdtemp(prefix="lwc_live_crash_rec_"))
    dark = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
    light = Image.effect_noise((320, 200), 90).convert("RGB")
    counter = {"n": 0}

    def fake_capture(window):
        counter["n"] += 1
        return (dark if counter["n"] % 2 else light).copy(), "fake"

    original_capture = capture.capture_window
    original_min = capture.is_minimized
    capture.capture_window = fake_capture
    capture.is_minimized = lambda window: False
    calls["n"] = 0
    worker_engine = LiveRecon(cid, window=FakeWindow(), root=rec_root, interval=0.4,
                              settle_seconds=0.05, db_path=path, reader=flaky_reader)
    try:
        worker_engine.start()
        check("worker survives a reader crash and keeps analysing",
              wait_until(lambda: worker_engine.snapshot()["analyzed"] >= 2),
              str(worker_engine.snapshot()))
        check("worker still runs after the crash", worker_engine.running is True)
        summary = worker_engine.stop()
        check("stop after crash is clean", worker_engine.running is False
              and summary["errors"] >= 1, str(summary))
    finally:
        worker_engine.stop()
        capture.capture_window = original_capture
        capture.is_minimized = original_min

    # Stop during the settle wait returns quickly and leaves no partial data.
    path2, cid2, _ = fresh_db()
    q_engine = LiveRecon(cid2, db_path=path2, reader=good_reader, settle_seconds=5.0)
    q_engine.session = "quickstop"
    q_engine.queue.put({"path": str(frame), "index": 1})
    started = time.time()
    summary = q_engine.stop(timeout=2.0)
    check("stop during settle wait is quick", time.time() - started < 1.5,
          f"{time.time() - started:.2f}s")
    check("quick stop stores nothing", intel.records(cid2, path=path2) == [])

    # Restart: same frame again does not duplicate, and open conflicts survive.
    base = {"category": "domestic", "kind": "province", "subject": "Chicago",
            "attribute": "morale", "confidence": 0.9, "source": str(frame)}
    intel.add(cid2, [dict(base, value="99%", numeric=99, confirmed=1)], session="manual", path=path2)
    restarted = LiveRecon(cid2, db_path=path2, reader=good_reader)
    restarted.session = "restart"
    restarted.process_frame({"path": str(frame), "index": 1, "at": 0.5})
    restarted.process_frame({"path": str(frame), "index": 1, "at": 0.5})
    check("restart does not duplicate provisional records",
          len([r for r in intel.records(cid2, path=path2) if r["subject"] == "Gary"]) == 2,
          str([(r["subject"], r["value"], r["stale"]) for r in intel.records(cid2, path=path2)]))
    check("open conflict survives a restart",
          intel.open_conflict_count(cid2, path=path2) == 1,
          str(intel.open_conflict_count(cid2, path=path2)))
    conflict = intel.conflicts(cid2, path=path2)[0]
    intel.resolve_conflict(conflict["id"], False, path=path2)
    check("conflict can be resolved after restart",
          intel.open_conflict_count(cid2, path=path2) == 0)
    ok, detail = db.integrity_check(path2)
    check("database is intact after restart", ok, detail)


# ------------------------------------------------------- model-free and limits


def test_model_free_operation():
    path, cid, _other = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_live_model_")) / "frame-0005.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    reader, _ = make_reader([{"name": "Chicago", "morale": 80, "production": [100]},
                             {"name": "Gary", "morale": 70, "production": [40]}])
    from lwc import ollama, vision

    original_analyse = vision.analyse
    original_vision_records = collect.vision_records
    original_ollama = ollama.Ollama

    def forbidden(*args, **kwargs):
        raise AssertionError("the vision model must not be called in live mode")

    vision.analyse = forbidden
    collect.vision_records = forbidden
    ollama.Ollama = forbidden
    try:
        engine = LiveRecon(cid, db_path=path, reader=reader)
        engine.session = "no-model"
        result = engine.process_frame({"path": str(frame), "index": 1, "at": 0.5})
        snap = engine.snapshot()
        check("live path works with the model blocked",
              result["status"] == "stored" and result["added"] == 4, str(result))
        check("live snapshot says AI vision is off", snap["vision_active"] is False)
        source = (ROOT / "lwc" / "live.py").read_text(encoding="utf-8")
        check("live module does not import the model client",
              "ollama" not in source and "vision.analyse" not in source)
        check("live module does not call vision_records", "vision_records" not in source)
    finally:
        vision.analyse = original_analyse
        collect.vision_records = original_vision_records
        ollama.Ollama = original_ollama


def test_settings_and_resource_management():
    settings = Settings()
    check("live interval default is 1.0 s", settings.live_capture_interval_s == 1.0,
          str(settings.live_capture_interval_s))
    check("live settle default is 1.2 s", settings.live_settle_seconds == 1.2,
          str(settings.live_settle_seconds))
    check("live confidence default is 0.65", settings.live_min_confidence == 0.65,
          str(settings.live_min_confidence))
    check("minimized auto-pause default is on", settings.live_auto_pause_minimized is True)
    check("review list default is bounded", settings.live_max_review_items == 50)
    folder = Path(tempfile.mkdtemp(prefix="lwc_live_settings_"))
    settings.live_capture_interval_s = 2.5
    settings.live_settle_seconds = 0.8
    settings.live_min_confidence = 0.7
    settings.live_auto_pause_minimized = False
    settings.live_max_review_items = 12
    settings.save(folder / "settings.json")
    loaded = Settings.load(folder / "settings.json")
    check("live settings round-trip",
          loaded.live_capture_interval_s == 2.5 and loaded.live_settle_seconds == 0.8
          and loaded.live_min_confidence == 0.7 and loaded.live_auto_pause_minimized is False
          and loaded.live_max_review_items == 12)

    path, cid, _other = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_live_limit_")) / "frame-0006.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)

    def unreadable_reader(path_arg, tesseract_cmd="tesseract"):
        return {"path": str(path_arg), "screen": "province_admin",
                "label": "Province Administration", "confidence": 0.5, "text": "PROVINCES",
                "reader": "panel OCR",
                "table": {"status": "unreadable", "rows": 0, "reason": "table not readable"},
                "province_rows": [], "seconds": 0.01}

    engine = LiveRecon(cid, db_path=path, reader=unreadable_reader, max_review=2,
                       interval=0.1)
    check("interval is clamped to a safe minimum", engine.interval >= 0.4, str(engine.interval))
    engine.session = "limits"
    for index in range(4):
        engine.process_frame({"path": str(frame), "index": index + 1, "at": index})
    check("review list is bounded", engine.snapshot()["review_count"] == 2,
          str(engine.snapshot()["review_count"]))
    check("queue depth never exceeds one", engine.queue.depth <= 1)
    started = time.perf_counter()
    engine.process_frame({"path": str(frame), "index": 9, "at": 9})
    check("one fake frame is processed quickly", time.perf_counter() - started < 0.5)
    check("screen log is bounded by limit argument",
          len(intel.screen_log(cid, limit=3, path=path)) == 3)

    # Retention protections still work with live provenance.
    previous_data = os.environ.get("LWC_DATA_DIR")
    os.environ["LWC_DATA_DIR"] = str(path.parent)
    rec_root = Path(tempfile.mkdtemp(prefix="lwc_live_ret_"))
    session_dir = rec_root / "20260101-000000"
    session_dir.mkdir()
    live_frame = session_dir / "frame-0001.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(live_frame)
    old = time.time() - 30 * 86400
    for path_item in (live_frame, session_dir):
        os.utime(path_item, (old, old))
    reader, _ = make_reader([{"name": "Chicago", "morale": 80, "production": [100]},
                             {"name": "Gary", "morale": 70, "production": [40]}])
    ret_engine = LiveRecon(cid, db_path=path, reader=reader, root=rec_root)
    ret_engine.session = "20260101-000000"
    ret_engine.process_frame({"path": str(live_frame), "index": 1, "at": 0.5})
    plan = retention.plan_cleanup(recordings_dir=rec_root, keep_days=7, keep_mb=500)
    check("provisional-only session is not protected by the confirmed rule",
          [item["name"] for item in plan["candidates"]] == ["20260101-000000"],
          str(plan["candidates"]))
    # A confirmed record pointing at the same session protects it.
    intel.add(cid, [{"category": "domestic", "kind": "province", "subject": "Chicago",
                     "attribute": "morale", "value": "80%", "numeric": 80, "confidence": 0.9,
                     "confirmed": 1, "source": str(live_frame)}], session="manual", path=path)
    plan = retention.plan_cleanup(recordings_dir=rec_root, keep_days=7, keep_mb=500)
    check("confirmed live provenance protects the recording session",
          plan["candidates"] == [] and plan["protected"]
          and plan["protected"][0]["name"] == "20260101-000000", str(plan["protected"]))
    if previous_data is not None:
        os.environ["LWC_DATA_DIR"] = previous_data


# --------------------------------------------------------------- real replay


def test_real_screenshot_replay():
    if not FIXTURES.exists():
        check("real fixture frames exist", False, str(FIXTURES))
        return
    path, cid, _other = fresh_db()
    frames = sorted(FIXTURES.glob("frame-*.jpg"))
    replay = replay_frames(cid, frames, session="replay-1", db_path=path)
    results = replay["results"]
    check("all 11 real frames were replayed", len(results) == 11, str(len(results)))
    for index, result in enumerate(results, start=1):
        check(f"replay frame {index} classified as {EXPECTED_SCREENS[index]}",
              result["screen"] == EXPECTED_SCREENS[index], str(result))
    province = results[2]
    check("province frame stores 20 provisional records",
          province["status"] == "stored" and province["added"] == 20, str(province))
    stored = intel.records(cid, path=path)
    check("replay stores exactly the province records", len(stored) == 20, str(len(stored)))
    check("all replay records are provisional, none confirmed",
          all(row["status"] == "provisional" and row["confirmed"] == 0 for row in stored),
          str([(r["status"], r["confirmed"]) for r in stored[:2]]))
    check("no false interface names are stored",
          all(row["subject"].lower() not in FORBIDDEN for row in stored),
          str([row["subject"] for row in stored if row["subject"].lower() in FORBIDDEN]))
    check("no map 'on the map' record is stored",
          all(row["value"] != "on the map" for row in stored))
    check("replay provenance points at the real frame",
          all(Path(row["source"]).exists() and row["provenance"].get("session") == "replay-1"
              and row["provenance"].get("frame") == 3
              and row["provenance"].get("reader") == "panel OCR" for row in stored),
          str(stored[0]["provenance"]))
    snap = replay["snapshot"]
    check("replay snapshot counts 20 provisional records", snap["provisional"] == 20,
          str(snap["provisional"]))
    check("replay has no conflicts", snap["conflicts"] == 0, str(snap["conflicts"]))
    check("replay has no review items for clean province and map frames",
          snap["review_count"] == 0, str(snap["review_items"]))
    check("replay says AI vision is off", snap["vision_active"] is False)
    log = intel.screen_log(cid, path=path)
    check("all 11 replayed frames are logged", len(log) == 11, str(len(log)))
    summary = {(row["screen"], row["status"]): row["count"]
               for row in intel.screen_summary(cid, path=path)}
    check("army panels store military rows and unsupported screens have no records",
          summary.get(("army_info", "stored")) == 3
          and summary.get(("stock_market", "no_records")) == 2
          and summary.get(("espionage", "no_records")) == 1
          and summary.get(("province_admin", "stored")) == 1, str(summary))
    from lwc import military
    replay_armies = military.armies(cid, path=path)
    check("real army panels build persistent military memory",
          len(replay_armies) == 11, str(len(replay_armies)))
    check("replay armies stay provisional with no fabricated owner",
          all(not row["confirmed"] for row in replay_armies)
          and all(row["owner"] == "" for row in replay_armies),
          str([(row["display_name"], row["owner"]) for row in replay_armies[:2]]))
    check("map frames are logged as low confidence or no records",
          summary.get(("strategic_map", "low_confidence"), 0)
          + summary.get(("strategic_map", "no_records"), 0) == 4, str(summary))
    check("replay time is reasonable", replay["seconds"] < 40.0, f"{replay['seconds']}s")

    again = replay_frames(cid, frames, session="replay-2", db_path=path)
    check("second replay adds no duplicate records",
          again["results"][2]["added"] == 0 and again["results"][2]["matched"] == 20,
          str(again["results"][2]))
    check("record count stays at 20 after replay",
          len(intel.records(cid, path=path)) == 20,
          str(len(intel.records(cid, path=path))))
    check("no confirmed records were created by replay",
          all(row["confirmed"] == 0 for row in intel.records(cid, path=path)))
    check("second replay does not duplicate military memory",
          len(military.armies(cid, path=path)) == 11,
          str(len(military.armies(cid, path=path))))


# ------------------------------------------------------------------ live UI


def test_schema_migration_keeps_existing_records():
    import sqlite3

    path = Path(tempfile.mkdtemp(prefix="lwc_live_migrate_")) / "cabinet.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE campaign (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            game TEXT NOT NULL, nation TEXT, doctrine TEXT, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, notes TEXT);
        CREATE TABLE intel_record (id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL, session TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
            attribute TEXT NOT NULL DEFAULT '', value TEXT, numeric REAL,
            confidence REAL NOT NULL DEFAULT 0.5, evidence_class TEXT NOT NULL DEFAULT 'observed',
            confirmed INTEGER NOT NULL DEFAULT 0, stale INTEGER NOT NULL DEFAULT 0,
            observed_at TEXT NOT NULL, report_date TEXT, source TEXT, screen TEXT,
            notes TEXT, data TEXT, UNIQUE (campaign_id, kind, subject, attribute, value));
        INSERT INTO campaign(name, game, created_at, updated_at)
            VALUES ('Old campaign', 'call_of_war', '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00');
        INSERT INTO intel_record(campaign_id, category, kind, subject, attribute, value,
            numeric, confidence, confirmed, observed_at, source)
            VALUES (1, 'domestic', 'province', 'Chicago', 'morale', '80%', 80, 0.9, 1,
                    '2026-01-01T00:00:00+00:00', '/old/frame.jpg');
    """)
    conn.commit()
    conn.close()
    db.init_db(path=path)
    with db.connect(path) as check_conn:
        columns = {row["name"] for row in check_conn.execute("PRAGMA table_info(intel_record)")}
        tables = {row["name"] for row in check_conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    check("migration adds status, method and provenance columns",
          {"status", "method", "provenance"} <= columns, str(sorted(columns)))
    check("migration adds conflict and screen log tables",
          {"intel_conflict", "live_screen_log"} <= tables, str(sorted(tables)))
    rows = intel.records(1, path=path)
    check("old record survives migration with its value and confirmation",
          len(rows) == 1 and rows[0]["value"] == "80%" and rows[0]["confirmed"] == 1
          and rows[0]["status"] == "estimated" and rows[0]["source"] == "/old/frame.jpg",
          str(rows))
    check("old confirmed record displays as confirmed",
          intel.display_status(rows[0]) == "confirmed", intel.display_status(rows[0]))
    result = intel.add_live(1, [{"category": "domestic", "kind": "province",
                                 "subject": "Chicago", "attribute": "morale", "value": "70%",
                                 "confidence": 0.75, "source": "/new/frame.jpg"}],
                            session="migrated", path=path)
    check("live conflict works on a migrated database",
          result["conflicts"] == 1 and intel.open_conflict_count(1, path=path) == 1, str(result))
    ok, detail = db.integrity_check(path)
    check("migrated database is intact", ok, detail)


def test_live_ui_controls():
    data = Path(tempfile.mkdtemp(prefix="lwc_live_ui_data_"))
    evid = Path(tempfile.mkdtemp(prefix="lwc_live_ui_ev_"))
    os.environ["LWC_DATA_DIR"] = str(data)
    os.environ["LWC_EVIDENCE_DIR"] = str(evid)
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    try:
        app.geometry("1380x900+30+20")
        for _ in range(30):
            app.update()
            time.sleep(0.02)
        app.notebook.select(1)
        for _ in range(20):
            app.update()
            time.sleep(0.02)
        center = app.intel_center
        check("live start button exists", center.live_start_button.cget("text") == "Start live")
        check("live pause button exists", center.live_pause_button.cget("text") == "Pause")
        check("live resume button exists", center.live_resume_button.cget("text") == "Resume")
        check("live stop button exists", center.live_stop_button.cget("text") == "Stop live")
        check("live controls start in the off state",
              str(center.live_start_button.cget("state")) == "normal"
              and str(center.live_pause_button.cget("state")) == "disabled"
              and str(center.live_resume_button.cget("state")) == "disabled"
              and str(center.live_stop_button.cget("state")) == "disabled")
        status = center.live_status.cget("text")
        for label in ("Screen:", "Provisional:", "Conflicts:", "Review:", "Last read:",
                      "AI vision: off"):
            check(f"live status shows {label}", label in status, status)
        check("live panel shows the last observation line",
              "Last observation:" in center.live_last.cget("text"),
              center.live_last.cget("text"))

        class FakeLive:
            running = True

            def snapshot(self):
                return {"state": "observing", "running": True, "session": "sess-ui",
                        "screen": "province_admin", "screen_label": "Province Administration",
                        "last_observation": "Province Administration: 20 new",
                        "last_success": "Province Administration: 20 provisional record(s)",
                        "last_success_at": "2026-12-16T12:00:00+00:00",
                        "provisional": 20, "conflicts": 2, "review_count": 1,
                        "last_read_seconds": 1.23, "vision_active": False,
                        "queue_depth": 0, "dropped": 3, "frames_seen": 7, "analyzed": 5,
                        "errors": 0, "updates": [], "review_items": [], "elapsed": 12.0}

        center.live = FakeLive()
        center._refresh_live_panel()
        status = center.live_status.cget("text")
        check("live status shows the current screen and counters",
              "Observing" in status and "Province Administration" in status
              and "Provisional: 20" in status and "Conflicts: 2" in status
              and "Review: 1" in status and "Last read: 1.23 s" in status, status)
        check("live status shows AI vision off", "AI vision: off" in status, status)
        check("live last line shows the last successful observation",
              "20 provisional record(s)" in center.live_last.cget("text")
              and "sess-ui" in center.live_last.cget("text"), center.live_last.cget("text"))
        check("live buttons follow the observing state",
              str(center.live_start_button.cget("state")) == "disabled"
              and str(center.live_pause_button.cget("state")) == "normal"
              and str(center.live_stop_button.cget("state")) == "normal")
        check("conflict and review buttons show counts",
              center.live_conflicts_button.cget("text") == "Review conflicts (2)"
              and center.live_review_button.cget("text") == "Screens for review (1)",
              center.live_conflicts_button.cget("text"))
        right = center.review_status.master
        bottom = center.review_status.winfo_y() + center.review_status.winfo_height()
        check("live strip does not push the review panel out",
              bottom <= right.winfo_height() + 1,
              f"{bottom} vs {right.winfo_height()}")
        check("raw text box stays small with the live strip",
              center.raw_text.winfo_height() <= 120, str(center.raw_text.winfo_height()))
        center.live = None
        center._refresh_live_panel()
        check("live panel returns to off after stop",
              "Off" in center.live_status.cget("text"), center.live_status.cget("text"))
    finally:
        app._on_close()


def main() -> int:
    tests = (test_latest_queue_latest_only, test_recorder_dedupe_and_callbacks,
             test_live_lifecycle_pause_resume_stop, test_auto_pause_when_minimized,
             test_provisional_ingest_provenance_and_dedupe,
             test_conflict_detection_and_confirmed_protection,
             test_campaign_isolation_and_screen_log, test_crash_recovery_and_atomicity,
             test_model_free_operation, test_settings_and_resource_management,
             test_schema_migration_keeps_existing_records,
             test_live_ui_controls, test_real_screenshot_replay)
    for test in tests:
        try:
            test()
        except Exception as exc:                 # noqa: BLE001 - report, keep going
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:30]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
