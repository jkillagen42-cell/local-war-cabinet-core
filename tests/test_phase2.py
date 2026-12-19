"""Phase 2 checks: unified monitoring, map recognition, resources, shared store.

Run: python tests/test_phase2.py

Uses the real gameplay screenshots in tests/fixtures/real_gameplay_20261216.
No vision model is called. Real Tk windows are opened off screen.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = Path(tempfile.mkdtemp(prefix="lwc_phase2_data_"))
EVID = Path(tempfile.mkdtemp(prefix="lwc_phase2_ev_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVID)

from PIL import Image  # noqa: E402

from lwc import advisor, collect, db, intel, live, mapvis, vision  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.live import LiveRecon, replay_frames  # noqa: E402

CAPTURES = ROOT / "tests" / "fixtures" / "real_gameplay_20261216"
FAR = CAPTURES / "capture-120949.png"
NEAR = CAPTURES / "capture-121102.png"
CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_db(prefix="lwc_phase2_db_"):
    path = Path(tempfile.mkdtemp(prefix=prefix)) / "cabinet.db"
    db.init_db(path=path)
    cid = db.create_campaign("Phase 2 campaign", "call_of_war", path=path)
    return path, cid


class FakeWindow:
    def __init__(self, handle=1):
        self.handle = handle

    def label(self):
        return f"Fake game window {self.handle}  [fake.exe]  320x200"


def pump(window, seconds: float = 0.5):
    end = time.time() + seconds
    while time.time() < end:
        window.update()
        time.sleep(0.02)


# ------------------------------------------------------------------ map reader

def test_viewport_and_resources():
    for path in (FAR, NEAR):
        with Image.open(path) as image:
            viewport = mapvis.find_viewport(image)
        check(f"{path.name}: removed the empty right border",
              viewport["removed"]["right"] == 634 and viewport["box"][2] == 1286,
              str(viewport))
        check(f"{path.name}: content box is kept", viewport["width"] > 1200,
              str(viewport))
    check("compact value 30k", mapvis.parse_compact_number("30k")["stockpile"] == 30000)
    fraction = mapvis.parse_compact_number("1.0k/36k")
    check("compact value splits stockpile and capacity",
          fraction["stockpile"] == 1000 and fraction["capacity"] == 36000, str(fraction))
    check("comma value is read", mapvis.parse_compact_number("2,173")["stockpile"] == 2173)
    check("invalid value is rejected", mapvis.parse_compact_number("? 3..2k") is None)


def test_real_map_far_capture():
    result = mapvis.read_map(FAR, source_path=str(FAR))
    check("far capture viewport is cropped", result["viewport"]["removed"]["right"] == 634)
    names = {label["name"] for label in result["labels"]}
    expected = {"Chicago", "Gary", "Peoria", "Cleveland", "Cincinnati", "Charleston"}
    check("far capture reads visible province labels",
          expected.issubset(names), f"missing {expected - names}; got {sorted(names)}")
    check("province labels have valid text and confidence",
          all(label["confidence"] >= 0.65 and label["name"].replace(" ", "").isalpha()
              and len(label["name"]) >= 4 for label in result["labels"]),
          str(result["labels"]))
    check("far capture rejects noisy label fragments",
          any("MINN" in item.get("raw", "") for item in result["rejected_labels"]),
          str(result["rejected_labels"][:5]))
    counters = result["counters"]
    check("far capture finds several counters", len(counters) >= 8, str(len(counters)))
    check("far counter values are visible single/two digit counts",
          all(1 <= item["count"] <= 20 for item in counters), str(counters))
    check("far counters keep approximate positions inside the viewport",
          all(0 <= item["box"][0] < result["viewport"]["width"]
              and 0 <= item["box"][1] < result["viewport"]["height"] for item in counters))
    check("far capture rejects uncertain counters",
          len(result["rejected_counters"]) >= 5
          and all(item.get("reason") for item in result["rejected_counters"]),
          str(result["rejected_counters"][:5]))
    slots = {item["slot"]: item for item in result["top_bar"]["slots"]}
    check("far capture reads all seven top-bar regions",
          set(slots) == {"slot_1", "slot_2", "slot_3", "slot_4", "slot_5", "slot_6", "gold"},
          str(sorted(slots)))
    expected_stock = {"slot_1": 30000, "slot_2": 3200, "slot_3": 3700,
                      "slot_4": 661, "slot_5": 5500, "slot_6": 1000, "gold": 2173}
    check("far capture stockpiles are exact",
          all(int(slots[key]["stockpile"]) == value for key, value in expected_stock.items()),
          str({key: slots[key]["stockpile"] for key in slots}))
    check("capacity is separate from stockpile",
          int(slots["slot_6"]["capacity"]) == 36000 and slots["slot_6"]["stockpile"] == 1000,
          str(slots["slot_6"]))
    check("top-bar confidence is provisional-usable",
          all(item["confidence"] >= 0.65 for item in slots.values()),
          str({key: item["confidence"] for key, item in slots.items()}))


def test_real_map_near_capture():
    result = mapvis.read_map(NEAR, source_path=str(NEAR))
    names = {label["name"] for label in result["labels"]}
    check("near capture reads HOLTON and OLATHE", {"Holton", "Olathe"}.issubset(names),
          str(sorted(names)))
    check("near capture is marked as near zoom", result["zoom"]["bucket"] == "near",
          str(result["zoom"]))
    counters = result["counters"]
    counts = [item["count"] for item in counters]
    check("near capture finds the visible counters", len(counters) >= 6, str(counters))
    check("near counter digits are 1-4 and include 2, 3, 4",
          all(1 <= value <= 20 for value in counts) and {2, 3, 4}.issubset(set(counts)),
          str(counts))
    check("near capture reads both light plates and coloured badges",
          {"light", "red"}.issubset({item["kind"] for item in counters}),
          str({item["kind"] for item in counters}))
    holton_candidates = [item for item in counters if item.get("nearest_label") == "Holton"]
    check("counter near HOLTON is not associated below the configured threshold",
          bool(holton_candidates)
          and all(item["province"] is None and item["association_confidence"] == 0.0
                  for item in holton_candidates)
          and all(item["province"] is None for item in counters),
          str(counters))
    check("near capture records the association threshold",
          result.get("association_threshold") == 0.65,
          str(result.get("association_threshold")))
    slots = {item["slot"]: item for item in result["top_bar"]["slots"]}
    check("near capture reads current stockpiles",
          int(slots["slot_4"]["stockpile"]) == 674
          and int(slots["slot_5"]["stockpile"]) == 5600
          and int(slots["slot_6"]["capacity"]) == 36000, str(slots))


def test_reject_empty_or_unknown():
    blank = Image.new("RGB", (640, 480), (18, 20, 22))
    result = mapvis.read_map(blank, source_path="blank")
    check("blank image gives no labels", result["labels"] == [], str(result["labels"]))
    check("blank image gives no counters", result["counters"] == [], str(result["counters"]))
    check("blank image gives no resource values", result["top_bar"]["slots"] == [],
          str(result["top_bar"]))


# ------------------------------------------------------------ live integration

def _province_item(path, rows, confidence=0.75):
    return {
        "path": str(path), "screen": "province_admin", "label": "Province Administration",
        "confidence": 0.9, "text": "PROVINCE ADMINISTRATION", "reader": "panel OCR",
        "panel": {"box": [100, 100, 1332, 893], "title": "Province Administration",
                  "fraction": 0.5},
        "table": {"status": "read", "rows": len(rows), "reason": ""},
        "province_rows": [dict(row, confidence=confidence, raw=row["name"]) for row in rows],
        "seconds": 0.01,
    }


def test_live_map_ingestion_and_shared_visual_off():
    path, cid = fresh_db()
    frame = Path(tempfile.mkdtemp(prefix="lwc_phase2_frames_")) / "frame-0001.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    original_analyse = vision.analyse
    original_vision_records = collect.vision_records
    vision_calls = {"n": 0}

    def forbidden(*args, **kwargs):
        vision_calls["n"] += 1
        raise AssertionError("the vision model must not be called by live map reading")

    vision.analyse = forbidden
    collect.vision_records = forbidden
    try:
        replay = replay_frames(cid, [FAR, NEAR], session="map-live",
                               db_path=path, map_recognition=True)
    finally:
        vision.analyse = original_analyse
        collect.vision_records = original_vision_records
    results = replay["results"]
    check("both real map frames produce records", all(item["status"] == "stored" or
                                                      item["added"] > 0 for item in results),
          str(results))
    rows = intel.records(cid, include_stale=False, path=path)
    kinds = {row["kind"] for row in rows}
    check("live map reading stores province, counter and resource records",
          {"province", "counter", "resource"}.issubset(kinds), str(kinds))
    check("every map observation has source, time, screen, confidence, status",
          bool(rows) and all(row["campaign_id"] == cid
                             and bool(row["source"])
                             and Path(row["source"]).exists() and row["observed_at"]
                             and row["screen"] == "strategic_map" and row["confidence"] > 0
                             and row["status"] == "provisional" and row["confirmed"] == 0
                             for row in rows), str(rows[0] if rows else None))
    check("live map provenance names the screenshot and map reader",
          all(row["provenance"].get("screenshot") == row["source"]
              and row["provenance"].get("reader") == "map visual OCR"
              and row["provenance"].get("session") == "map-live"
              and row["provenance"].get("observed_at")
              and isinstance(row["provenance"].get("map_visual"), dict)
              for row in rows), str(rows[0]["provenance"] if rows else None))
    names = {row["subject"] for row in rows if row["kind"] == "province"}
    check("province labels reach the shared store", {"Holton", "Olathe", "Chicago"}.issubset(names),
          str(sorted(names)))
    holton_counters = [row for row in rows if row["kind"] == "counter"
                       and row["data"].get("nearest_label") == "Holton"]
    check("counter near HOLTON is stored without a province below threshold",
          bool(holton_counters)
          and all(row["data"].get("province") is None
                  and row["data"].get("association_confidence") == 0.0
                  for row in holton_counters)
          and not any(row["data"].get("province") == "Holton"
                      for row in rows if row["kind"] == "counter"),
          str([row["subject"] for row in rows if row["kind"] == "counter"]))
    unknown_unit = [row for row in rows if row["kind"] == "counter"
                    and row["data"].get("unit_type") == "unknown"
                    and row["data"].get("side") == "unknown"]
    check("counter records do not invent unit type or side",
          len(unknown_unit) == len([row for row in rows if row["kind"] == "counter"]),
          str(len(unknown_unit)))
    stock = [row for row in rows if row["kind"] == "resource"
             and row["subject"] == "top bar slot 6" and row["attribute"] == "stockpile"]
    capacity = [row for row in rows if row["kind"] == "resource"
                and row["subject"] == "top bar slot 6" and row["attribute"] == "capacity"]
    check("shared store keeps stockpile and capacity separate",
          any(row["numeric"] == 1000 for row in stock)
          and any(row["numeric"] == 36000 for row in capacity)
          and not any(row["numeric"] == 36000 for row in stock),
          f"stock={stock}, capacity={capacity}")
    summary = intel.completeness(cid, path=path)
    check("map monitoring raises intelligence coverage",
          summary["percent"] >= 20 and summary["covered"] >= 2, str(summary))
    check("no vision model call was made during map monitoring",
          vision_calls["n"] == 0, str(vision_calls))
    context = advisor.context_for(cid, "Holton counter and slot 6 stock", path=path)
    check("the AI advisor context reads the same map records",
          "Holton" in context and "counter" in context and "slot 6" in context
          and "provisional" not in context.lower(), context[:400])
    check("advisor recommendations run on the shared records",
          isinstance(advisor.advise(cid, path=path), list))
    log = intel.screen_log(cid, path=path)
    check("both map observations are logged with status and source",
          len([row for row in log if row["screen"] == "strategic_map"]) == 2
          and all(row["source"] and row["observed_at"] for row in log), str(log[:2]))


def test_confirmed_information_is_not_overwritten():
    path, cid = fresh_db("lwc_phase2_conflict_")
    confirmed = {
        "category": "domestic", "kind": "resource", "subject": "top bar slot 6",
        "attribute": "stockpile", "value": "9,999", "numeric": 9999.0,
        "confidence": 1.0, "confirmed": 1, "evidence_class": "manual",
        "source": "manual check", "screen": "manual",
    }
    intel.add(cid, [confirmed], session="manual", path=path)
    engine = LiveRecon(cid, db_path=path, map_recognition=True)
    engine.session = "map-conflict"
    result = engine.process_frame({"path": str(FAR), "index": 1, "at": 1.0})
    check("map frame still processes with confirmed data present",
          result["status"] == "stored" and result["conflicts"] >= 1, str(result))
    open_conflicts = intel.conflicts(cid, path=path)
    check("a different map resource reading opens a conflict",
          any(row["subject"] == "top bar slot 6" and row["confirmed_value"] == "9,999"
              for row in open_conflicts), str(open_conflicts[:2]))
    rows = intel.records(cid, include_stale=False, path=path)
    kept = [row for row in rows if row["subject"] == "top bar slot 6"
            and row["attribute"] == "stockpile" and row["confirmed"] == 1]
    check("confirmed value is kept exactly",
          len(kept) == 1 and kept[0]["value"] == "9,999", str(kept))
    check("provisional record was not written over the confirmed value",
          all(row["value"] != "1,000" for row in rows
              if row["subject"] == "top bar slot 6" and row["attribute"] == "stockpile"),
          str([(r["value"], r["confirmed"], r["status"]) for r in rows
               if r["subject"] == "top bar slot 6" and r["attribute"] == "stockpile"]))


def test_pause_does_not_discard_in_progress_analysis():
    path, cid = fresh_db("lwc_phase2_pause_")
    frame = Path(tempfile.mkdtemp(prefix="lwc_phase2_pause_frame_")) / "frame-0001.jpg"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(frame)
    started = threading.Event()
    release = threading.Event()
    rows = [{"name": "Chicago", "morale": 80, "production": [100, 50]},
            {"name": "Gary", "morale": 70, "production": [40]}]

    def slow_reader(path_arg, tesseract_cmd="tesseract"):
        started.set()
        release.wait(5.0)
        return _province_item(path_arg, rows, confidence=0.8)

    engine = LiveRecon(cid, db_path=path, reader=slow_reader, settle_seconds=0.01,
                       auto_pause_minimized=False)
    engine.session = "pause-keeps"
    engine._state = "observing"
    engine._worker = threading.Thread(target=engine._worker_loop, name="lwc-live-worker",
                                      daemon=True)
    engine._worker.start()
    engine.queue.put({"path": str(frame), "index": 1, "at": 1.0})
    check("slow analysis started", started.wait(3.0))
    paused = engine.pause()
    check("pause accepted while analysis is running", paused is True)
    release.set()
    deadline = time.time() + 5.0
    while time.time() < deadline and not intel.records(cid, include_stale=False, path=path):
        time.sleep(0.05)
    stored = intel.records(cid, include_stale=False, path=path)
    check("in-progress analysis result is stored after pause", len(stored) >= 2, str(stored))
    check("pause did not count the taken frame as skipped",
          engine.stats["skipped_paused"] == 0, str(engine.stats))
    check("engine stays paused after the analysis finishes",
          engine.snapshot()["state"] == "paused", engine.snapshot()["state"])
    check("paused frame has screenshot provenance",
          all(row["source"] == str(frame) and row["provenance"].get("screenshot") == str(frame)
              for row in stored), str(stored[0] if stored else None))
    engine.stop()
    check("worker ends cleanly after the pause test", engine.running is False)


# ------------------------------------------------------------- Dashboard/app UI

class FakeEngine:
    def __init__(self):
        self.running = False
        self.user_paused = False
        self.state = "off"
        self.campaign_id = None
        self.window = None
        self.interval = 1.0
        self.settle_seconds = 1.2
        self.min_confidence = 0.65
        self.auto_pause_minimized = True
        self.tesseract_cmd = "tesseract"
        self.map_recognition = False
        self.starts = 0
        self.pauses = 0
        self.resumes = 0
        self.stops = 0
        self.session = "fake-session"
        self.last_result = None

    def start(self, window=None):
        if self.running:
            return False
        if window is not None:
            self.window = window
        self.running = True
        self.user_paused = False
        self.state = "observing"
        self.starts += 1
        return True

    def pause(self):
        if not self.running or self.user_paused:
            return False
        self.user_paused = True
        self.state = "paused"
        self.pauses += 1
        return True

    def resume(self):
        if not self.running or not self.user_paused:
            return False
        self.user_paused = False
        self.state = "observing"
        self.resumes += 1
        return True

    def stop(self, timeout=6.0):
        if not self.running and self.state == "off":
            return {"analyzed": 0}
        self.running = False
        self.user_paused = False
        self.state = "off"
        self.stops += 1
        return {"analyzed": 1, "provisional_added": 2, "conflicts": 0}

    def snapshot(self):
        return {
            "state": self.state, "running": self.running, "session": self.session,
            "screen": "strategic_map", "screen_label": "Strategic map",
            "last_observation": "Strategic map: 2 new", "last_success": "2 provisional",
            "last_success_at": "2026-12-16T12:00:00+00:00", "provisional": 2,
            "conflicts": 0, "review_count": 0, "last_read_seconds": 1.2,
            "vision_active": False, "queue_depth": 0, "dropped": 0, "frames_seen": 2,
            "analyzed": 1, "errors": 0, "updates": [], "review_items": [], "elapsed": 1.0,
        }


def test_dashboard_write_and_shared_records():
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    pump(app, 0.8)
    try:
        check("Dashboard monitor button starts in off state",
              app.monitor_button.cget("text") == "Start monitoring",
              app.monitor_button.cget("text"))
        image_path = DATA / "manual-analysis.png"
        Image.new("RGB", (400, 260), (40, 60, 80)).save(image_path)
        result = {
            "game": "call_of_war", "screen": "map", "day": None,
            "resources": {"food": 30000, "goods": 32000, "metal": 5500, "money": 36000},
            "selection": {}, "armies": [], "provinces": [], "diplomacy": [],
            "visible_enemy_movement": [],
            "notes": "No armies or provinces visible for analysis",
            "observed_at": db.now_iso(),
        }
        message = {
            "result": result, "image": str(image_path), "raw": "", "vision_error": "",
            "ocr": {"ok": False, "error": "", "text": "", "day": None,
                    "percentages": [], "resources": {}},
            "fingerprint": b"",
        }
        app._apply_analysis(message)
        pump(app, 0.2)
        rows = intel.records(app.campaign_id, include_stale=False)
        resources = [row for row in rows if row["kind"] == "resource"]
        check("Dashboard analysis writes resource records to the shared store",
              len(resources) == 4, str([(r["kind"], r["subject"], r["value"]) for r in rows]))
        check("Dashboard records are provisional, never confirmed",
              resources and all(row["status"] == "provisional" and row["confirmed"] == 0
                                for row in resources), str(resources[:1]))
        check("Dashboard records keep screenshot, screen and time",
              all(row["source"] == str(image_path) and row["screen"] == "map"
                  and row["observed_at"] for row in resources), str(resources[:1]))
        check("Dashboard provenance includes campaign observation details",
              all(row["provenance"].get("method") == "vision+ocr"
                  and row["provenance"].get("screenshot") == str(image_path)
                  and row["provenance"].get("observed_at")
                  and row["provenance"].get("confirmed_by") is None
                  for row in resources), str(resources[0]["provenance"] if resources else None))
        summary = intel.completeness(app.campaign_id)
        check("Dashboard coverage changes from 0 after the fix", summary["percent"] >= 11,
              str(summary))
        shared_text = app.shared_intel_text.get("1.0", "end")
        check("Dashboard shows the shared authoritative records",
              "resource" in shared_text and "provisional" in shared_text, shared_text)
        check("Dashboard resource values reach the shared panel",
              "top bar" not in shared_text and ("Food" in shared_text or "food" in shared_text
                                                or "30,000" in shared_text), shared_text)
    finally:
        app._on_close()


def test_one_shared_engine_for_both_interfaces():
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    pump(app, 0.8)
    try:
        center = app.intel_center
        engine = FakeEngine()
        app.recon_engine = engine
        first, second = FakeWindow(1), FakeWindow(2)
        app.windows = [first, second]
        app._sync_window_choice(second)
        check("both window selectors show the same window",
              app.selected_window is second and app.window_var.get() == second.label()
              and center.window_var.get() == second.label(),
              f"dash={app.window_var.get()} center={center.window_var.get()}")
        check("Intelligence Center uses the shared engine object", center.live is engine)
        check("engine receives the unified window before start", engine.window is second)
        check("Dashboard starts the shared engine", app.start_live_monitoring() is True)
        check("one engine start happened", engine.starts == 1, str(engine.starts))
        check("Dashboard button shows Pause monitoring",
              app.monitor_button.cget("text") == "Pause monitoring",
              app.monitor_button.cget("text"))
        check("Intelligence Center controls show observing",
              str(center.live_start_button.cget("state")) == "disabled"
              and str(center.live_pause_button.cget("state")) == "normal"
              and str(center.live_stop_button.cget("state")) == "normal",
              f"{center.live_start_button.cget('state')}/{center.live_pause_button.cget('state')}")
        check("Dashboard monitoring state is on", app.monitoring is True)
        check("Intelligence Center pauses the same engine", center.pause_live() is None
              and engine.pauses == 1 and engine.state == "paused",
              f"pauses={engine.pauses} state={engine.state}")
        check("Dashboard button follows paused state",
              app.monitor_button.cget("text") == "Resume monitoring",
              app.monitor_button.cget("text"))
        check("Intelligence Center resume button is enabled",
              str(center.live_resume_button.cget("state")) == "normal")
        app.toggle_monitor()
        check("Dashboard resume resumes the same engine",
              engine.resumes == 1 and engine.state == "observing", str(engine.resumes))
        check("Center controls follow the resumed state",
              str(center.live_pause_button.cget("state")) == "normal")
        summary = center.stop_live()
        check("Intelligence Center stops the same engine",
              engine.stops == 1 and engine.state == "off" and summary is not None,
              f"stops={engine.stops} state={engine.state}")
        check("Dashboard returns to Start monitoring",
              app.monitor_button.cget("text") == "Start monitoring",
              app.monitor_button.cget("text"))
        check("Center controls return to off",
              str(center.live_start_button.cget("state")) == "normal"
              and str(center.live_pause_button.cget("state")) == "disabled"
              and str(center.live_stop_button.cget("state")) == "disabled")
        check("no second engine object was created", app.recon_engine is engine)
        check("engine map recognition is enabled for the app",
              engine.map_recognition is True)
    finally:
        app._on_close()


def main() -> int:
    tests = (
        test_viewport_and_resources,
        test_real_map_far_capture,
        test_real_map_near_capture,
        test_reject_empty_or_unknown,
        test_live_map_ingestion_and_shared_visual_off,
        test_confirmed_information_is_not_overwritten,
        test_pause_does_not_discard_in_progress_analysis,
        test_dashboard_write_and_shared_records,
        test_one_shared_engine_for_both_interfaces,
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
