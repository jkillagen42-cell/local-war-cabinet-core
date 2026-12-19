"""Phase 4 checks: accuracy repairs and live session diagnostics.

Run: python tests/test_phase4.py

Uses the real gameplay screenshots in tests/fixtures. No vision model is called.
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
DATA = Path(tempfile.mkdtemp(prefix="lwc_phase4_data_"))
EVID = Path(tempfile.mkdtemp(prefix="lwc_phase4_ev_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVID)

from PIL import Image  # noqa: E402

from lwc import capture, db, intel, live, mapvis  # noqa: E402
from lwc.live import LiveRecon, replay_frames  # noqa: E402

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


def fresh_db(prefix="lwc_phase4_db_"):
    path = Path(tempfile.mkdtemp(prefix=prefix)) / "cabinet.db"
    db.init_db(path=path)
    cid = db.create_campaign("Phase 4 campaign", "call_of_war", path=path)
    return path, cid


def wait_until(predicate, timeout=8.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


class FakeWindow:
    def __init__(self, handle=1):
        self.handle = handle

    def label(self):
        return f"Fake game window {self.handle}  [fake.exe]  320x200"


def province_item(path, rows, confidence=0.8):
    return {
        "path": str(path), "screen": "province_admin",
        "label": "Province Administration", "confidence": 0.9,
        "text": "PROVINCE ADMINISTRATION", "reader": "panel OCR",
        "panel": {"box": [100, 100, 1332, 893], "title": "Province Administration",
                  "fraction": 0.5},
        "table": {"status": "read", "rows": len(rows), "reason": ""},
        "province_rows": [dict(row, confidence=confidence, raw=row["name"]) for row in rows],
        "seconds": 0.01,
    }


# ------------------------------------------------------------ top bar
def test_top_bar_resolution_independent():
    expected = {
        FAR: ([30000, 3200, 3700, 661, 5500, 1000, 2173],
              [2131, 348, 656, 652, 585, 1500]),
        OLD_FRAMES / "frame-0001.jpg": ([9600, 2800, 5900, 622, 4900, 1600, 973],
                                        [2128, 346, 656, 651, 585, 1500]),
        OLD_FRAMES / "frame-0004.jpg": ([9600, 2800, 5900, 638, 4900, 1600, 973],
                                        [2128, 346, 656, 651, 585, 1500]),
        OLD_FRAMES / "frame-0008.jpg": ([9600, 2800, 5900, 646, 4900, 1700, 973],
                                        [2128, 346, 656, 651, 585, 1500]),
        OLD_FRAMES / "frame-0011.jpg": ([9700, 2800, 5900, 652, 4900, 1700, 973],
                                        [2128, 346, 656, 651, 585, 1500]),
    }
    for path, (stocks, productions) in expected.items():
        with Image.open(path) as image:
            rgb = image.convert("RGB")
        top = mapvis.read_top_bar(rgb)
        slots = top["slots"]
        check(f"{path.name}: top bar reads all seven values",
              [int(item["stockpile"]) for item in slots] == stocks,
              str([(item["slot"], item["stockpile"]) for item in slots]))
        check(f"{path.name}: production indicators are separate and exact",
              [item.get("production") for item in slots[:6]] == productions,
              str([(item["slot"], item.get("production")) for item in slots]))
        check(f"{path.name}: capacity is separate from stockpile",
              slots[5].get("capacity") == 36000 and slots[5]["stockpile"] == stocks[5],
              str(slots[5]))
        check(f"{path.name}: top bar layout is valid with no rejected values",
              top["rejected"] == [], str(top["rejected"]))
        check(f"{path.name}: resource names are not invented",
              all(item.get("resource_name") is None for item in slots[:6])
              and slots[6].get("resource_name") == "gold",
              str([(item["slot"], item.get("resource_name")) for item in slots]))
        check(f"{path.name}: stockpile role is explicit",
              all(item.get("role") == "stockpile" for item in slots),
              str([item.get("role") for item in slots]))

    with Image.open(FAR) as image:
        top = mapvis.read_top_bar(image.convert("RGB"))
    records = mapvis.top_bar_records(top, source=str(FAR))
    check("top bar records keep production out of stockpile records",
          len(records) == 8
          and all(row["attribute"] in ("stockpile", "capacity") for row in records)
          and all("production_per_hour" in row["data"] for row in records),
          str([(row["subject"], row["attribute"]) for row in records]))
    check("top bar records keep stockpile and capacity separate",
          any(row["subject"] == "top bar slot 6" and row["attribute"] == "capacity"
              and row["numeric"] == 36000 for row in records)
          and any(row["subject"] == "top bar slot 6" and row["attribute"] == "stockpile"
                  and row["numeric"] == 1000 for row in records),
          str([(row["subject"], row["attribute"], row["numeric"]) for row in records]))
    blank = Image.new("RGB", (640, 480), (18, 20, 22))
    rejected_top = mapvis.read_top_bar(blank)
    check("missing top bar layout is rejected, not guessed",
          rejected_top["slots"] == []
          and any(item.get("slot") == "layout" for item in rejected_top["rejected"]),
          str(rejected_top))
    check("production parser accepts valid and rejects invalid text",
          mapvis.parse_production("+2,131/h") == 2131
          and mapvis.parse_production("+1,500/h") == 1500
          and mapvis.parse_production("+abc/h") is None
          and mapvis.parse_production("") is None)


# ------------------------------------------------------------ labels
def test_province_fragments_and_roster():
    frame1 = mapvis.read_map(OLD_FRAMES / "frame-0001.jpg")
    names1 = {label["name"] for label in frame1["labels"]}
    rejected1 = frame1["rejected_labels"]
    check("frame 1 accepts the full Fergus Falls label",
          "Fergus Falls" in names1
          and any(label["name"] == "Fergus Falls" and label.get("raw") == "FERGUS FALLS"
                  and isinstance(label.get("box"), list) for label in frame1["labels"]),
          str([(label["name"], label.get("raw")) for label in frame1["labels"]]))
    check("frame 1 accepts Norfolk and rejects Lendive",
          "Norfolk" in names1 and "Lendive" not in names1
          and any(item.get("raw") == "LENDIVE"
                  and "truncated fragment" in item.get("reason", "")
                  and isinstance(item.get("box"), list) for item in rejected1),
          str([(item.get("raw"), item.get("reason"), item.get("box")) for item in rejected1
               if item.get("raw") in ("LENDIVE", "FERGUS", "FALLS", "NORFOL")]))
    check("frame 1 preserves raw OCR text and source box for accepted labels",
          all(label.get("raw") and isinstance(label.get("box"), list)
              for label in frame1["labels"]),
          str(frame1["labels"][:2]))

    frame11 = mapvis.read_map(OLD_FRAMES / "frame-0011.jpg")
    names11 = {label["name"] for label in frame11["labels"]}
    rejected11 = frame11["rejected_labels"]
    check("frame 11 rejects Norfol and Fergus fragments",
          "Norfol" not in names11 and "Fergus" not in names11
          and any(item.get("raw") == "NORFOL"
                  and "truncated fragment of known province Norfolk" in item.get("reason", "")
                  and isinstance(item.get("box"), list) for item in rejected11)
          and any(item.get("raw") == "FERGUS"
                  and "truncated fragment of known province Fergus Falls" in item.get("reason", "")
                  and isinstance(item.get("box"), list) for item in rejected11),
          str([(item.get("raw"), item.get("reason"), item.get("box")) for item in rejected11
               if item.get("raw") in ("NORFOL", "FERGUS")]))
    records = mapvis.map_records(frame11, source=str(OLD_FRAMES / "frame-0011.jpg"))
    province_rows = [row for row in records if row["kind"] == "province"]
    check("province records keep raw OCR text and source box",
          bool(province_rows)
          and all(row["data"].get("raw") and isinstance(row["data"].get("box"), list)
                  for row in province_rows),
          str([(row["subject"], row["data"].get("raw"), row["data"].get("box"))
               for row in province_rows[:2]]))
    check("roster matching rejects fragments and accepts exact names",
          mapvis._fragment_match("Fergus", ["Fergus Falls"]) == "Fergus Falls"
          and mapvis._fragment_match("Norfol", ["Norfolk"]) == "Norfolk"
          and mapvis._fragment_match("Lendive", ["Glendive"]) == "Glendive"
          and mapvis._match_roster("Fergus Falls", ["Fergus Falls"]) == ("Fergus Falls", 1.0)
          and mapvis._match_roster("Fergus", ["Fergus Falls"])[0] is None,
          str(mapvis._match_roster("Fergus", ["Fergus Falls"])))

    path, cid = fresh_db("lwc_phase4_roster_")
    intel.add(cid, [
        {"category": "domestic", "kind": "province", "subject": "Glendive",
         "attribute": "seen", "value": "on the map", "confidence": 0.8,
         "source": "manual", "screen": "strategic_map"},
        {"category": "domestic", "kind": "province", "subject": "Norfolk",
         "attribute": "seen", "value": "on the map", "confidence": 0.8,
         "source": "manual", "screen": "strategic_map"},
    ], session="manual", path=path)
    roster = intel.province_roster(cid, path=path)
    check("campaign province roster is available from the shared store",
          set(roster) == {"Glendive", "Norfolk"}, str(roster))


# ------------------------------------------------------------ counters
def test_counter_association_threshold():
    result = mapvis.read_map(NEAR)
    counters = result["counters"]
    holton = [item for item in counters if item.get("nearest_label") == "Holton"]
    check("near capture uses the configured association threshold",
          result.get("association_threshold") == 0.65,
          str(result.get("association_threshold")))
    check("Holton counter is not associated below the threshold",
          bool(holton)
          and all(item["province"] is None and item["association_confidence"] == 0.0
                  for item in holton)
          and all(item["province"] is None for item in counters),
          str([(item["count"], item["province"], item["association_confidence"],
                item.get("nearest_label")) for item in counters]))
    records = mapvis.map_records(result, source=str(NEAR))
    counter_rows = [row for row in records if row["kind"] == "counter"]
    check("uncertain counters keep position and no invented province, unit or owner",
          bool(counter_rows)
          and all(row["subject"].startswith("counter at ")
                  and row["data"].get("province") is None
                  and row["data"].get("unit_type") == "unknown"
                  and row["data"].get("side") == "unknown"
                  for row in counter_rows)
          and any(row["data"].get("nearest_label") == "Holton"
                  and "below threshold" in row["notes"] for row in counter_rows),
          str([(row["subject"], row["data"].get("province"), row["data"].get("nearest_label"))
               for row in counter_rows]))

    labels = [{"name": "Holton", "box": [100, 100, 60, 20], "height": 20}]
    counter = {"count": 1, "box": [200, 105, 14, 10], "confidence": 0.8, "kind": "light"}
    low = mapvis.associate_counters([dict(counter)], labels, threshold=0.65)[0]
    high = mapvis.associate_counters([dict(counter)], labels, threshold=0.55)[0]
    check("association threshold is applied consistently",
          low["province"] is None and low["association_confidence"] == 0.0
          and high["province"] == "Holton" and high["association_confidence"] >= 0.55,
          f"low={low} high={high}")

    path, cid = fresh_db("lwc_phase4_assoc_")
    replay = replay_frames(cid, [NEAR], session="assoc-live", db_path=path,
                           map_recognition=True, min_confidence=0.65)
    rows = intel.records(cid, include_stale=False, path=path)
    live_counters = [row for row in rows if row["kind"] == "counter"]
    check("live engine stores Holton counter without a province below threshold",
          bool(live_counters)
          and all(row["data"].get("province") is None for row in live_counters)
          and any(row["data"].get("nearest_label") == "Holton" for row in live_counters),
          str([(row["subject"], row["data"].get("province"), row["data"].get("nearest_label"))
               for row in live_counters]))
    check("live replay still completes", replay["results"][0]["status"] == "stored",
          str(replay["results"][0]))


# ------------------------------------------------------------ live sessions
def test_live_session_reset_and_report():
    path, cid = fresh_db("lwc_phase4_live_")
    rec_root = Path(tempfile.mkdtemp(prefix="lwc_phase4_rec_"))
    dark = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
    light = Image.effect_noise((320, 200), 90).convert("RGB")
    counter = {"n": 0}

    def fake_capture(window):
        counter["n"] += 1
        return (dark if counter["n"] % 2 else light).copy(), "fake"

    rows = [{"name": "Chicago", "morale": 80, "production": [100, 50]},
            {"name": "Gary", "morale": 70, "production": [40]}]

    def reader(path_arg, tesseract_cmd="tesseract"):
        return province_item(path_arg, rows, confidence=0.8)

    original_capture = capture.capture_window
    original_min = capture.is_minimized
    capture.capture_window = fake_capture
    capture.is_minimized = lambda window: False
    engine = LiveRecon(cid, window=FakeWindow(), root=rec_root, interval=0.4,
                       settle_seconds=0.05, min_confidence=0.65, db_path=path,
                       reader=reader, auto_pause_minimized=True)
    try:
        check("first live session starts", engine.start() is True)
        check("first live session analyses a frame",
              wait_until(lambda: engine.snapshot()["analyzed"] >= 1),
              str(engine.snapshot()))
        first = engine.stop()
        report_path = Path(first.get("report", ""))
        check("stop writes a local session report",
              bool(first.get("report")) and report_path.is_file(), str(first.get("report")))
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        required = ("session", "window", "campaign_id", "started_at", "stopped_at",
                    "frames_captured", "analyzed", "duplicate_frames_skipped",
                    "frames_dropped", "reader_errors", "processing_seconds_total",
                    "processing_seconds_max", "processing_seconds_average",
                    "provisional_records_created", "conflicts_detected", "cache_hits",
                    "in_progress_at_stop", "worker_stopped")
        check("session report has all required diagnostics",
              all(key in report for key in required), str(sorted(report)))
        check("session report values are populated",
              report.get("session") == first.get("session")
              and report.get("campaign_id") == cid
              and "Fake game window" in str(report.get("window"))
              and bool(report.get("started_at")) and bool(report.get("stopped_at"))
              and report.get("frames_captured", 0) >= 1
              and report.get("analyzed", 0) >= 1
              and report.get("provisional_records_created", 0) >= 4
              and report.get("processing_seconds_total", 0) > 0
              and report.get("processing_seconds_max", 0) > 0
              and report.get("processing_seconds_average", 0) > 0
              and report.get("worker_stopped") is True,
              str(report))
        check("session report omits screenshot and recording paths",
              str(rec_root) not in json.dumps(report)
              and "frame-" not in json.dumps(report)
              and "screenshot" not in json.dumps(report).lower(),
              json.dumps(report))

        time.sleep(1.05)
        check("second live session starts", engine.start() is True)
        reset = engine.stats
        check("new session resets all counters",
              reset["frames_seen"] == 0 and reset["analyzed"] == 0
              and reset["errors"] == 0 and reset["provisional_added"] == 0
              and reset["conflicts"] == 0 and reset["map_cache_view_hits"] == 0
              and reset["processing_seconds"] == 0.0
              and reset["processing_count"] == 0,
              str(reset))
        check("second live session analyses a frame",
              wait_until(lambda: engine.snapshot()["analyzed"] >= 1),
              str(engine.snapshot()))
        second = engine.stop()
        second_report = Path(second.get("report", ""))
        check("second session writes its own report",
              second_report.is_file() and second_report != report_path
              and second.get("session") != first.get("session"),
              f"{report_path} -> {second_report}")
        second_data = (json.loads(second_report.read_text(encoding="utf-8"))
                       if second_report.is_file() else {})
        check("second report counts only the new session",
              second_data.get("session") == second.get("session")
              and second_data.get("analyzed", 0) >= 1
              and 0 <= second_data.get("provisional_records_created", -1)
              <= first.get("provisional_added", 0),
              str(second_data))
    finally:
        engine.stop()
        capture.capture_window = original_capture
        capture.is_minimized = original_min

    # Stop during an in-progress analysis must record that state explicitly.
    path2, cid2 = fresh_db("lwc_phase4_inprogress_")
    rec_root2 = Path(tempfile.mkdtemp(prefix="lwc_phase4_rec2_"))
    started = threading.Event()
    release = threading.Event()

    def slow_reader(path_arg, tesseract_cmd="tesseract"):
        started.set()
        release.wait(5.0)
        return province_item(path_arg, rows, confidence=0.8)

    capture.capture_window = fake_capture
    capture.is_minimized = lambda window: False
    slow = LiveRecon(cid2, window=FakeWindow(), root=rec_root2, interval=0.4,
                     settle_seconds=0.01, db_path=path2, reader=slow_reader,
                     auto_pause_minimized=False)
    worker = None
    try:
        slow.start()
        check("slow analysis starts", started.wait(3.0))
        worker = slow._worker
        summary = slow.stop(timeout=0.1)
        check("stop records an in-progress analysis instead of hiding it",
              summary.get("in_progress_at_stop") is True
              and summary.get("worker_stopped") is False
              and bool(summary.get("stop_note")),
              str(summary))
        report = json.loads(Path(summary.get("report", "")).read_text(encoding="utf-8"))
        check("in-progress state is written to the session report",
              report.get("in_progress_at_stop") is True
              and report.get("worker_stopped") is False
              and bool(report.get("stop_note")),
              str(report))
    finally:
        release.set()
        if worker is not None:
            worker.join(timeout=5.0)
        slow.stop()
        capture.capture_window = original_capture
        capture.is_minimized = original_min


def main() -> int:
    tests = (
        test_top_bar_resolution_independent,
        test_province_fragments_and_roster,
        test_counter_association_threshold,
        test_live_session_reset_and_report,
    )
    for test in tests:
        try:
            test()
        except Exception as exc:                 # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:30]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
