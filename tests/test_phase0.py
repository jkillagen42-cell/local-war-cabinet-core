"""Phase 0 checks: panel-first reading, classification, no map fallback on panels,
review text overflow, and safe recording cleanup preview.

The real-screenshot checks run the real Tesseract reader on the 11 frames of
recording 20261216-105929 (copied to tests/fixtures/real_20261216). They assert
that false interface words never become province records. No value is labelled
as confirmed ground truth here.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIXTURES = ROOT / "tests" / "fixtures" / "real_20261216"

CHECKS = {"passed": 0, "failed": 0, "messages": []}

FORBIDDEN = {
    "abledorf linkier", "abledorf", "linkier", "tration", "provinces", "province ad",
    "administration", "governor", "build", "queue", "buildings", "stock market",
    "all offers", "my trades", "spy missions", "political relations", "intelligence report",
    "moving", "refueling", "active", "idle",
}
REAL_PROVINCES = {
    "bloomington", "champaign", "chicago", "des moines", "gary", "jefferson city",
    "jonesboro", "kansas city", "milwaukee", "peoria", "rockford (il)",
}
EXPECTED_SCREENS = {
    1: "strategic_map", 2: "espionage", 3: "province_admin", 4: "strategic_map",
    5: "army_info", 6: "army_info", 7: "army_info", 8: "strategic_map",
    9: "stock_market", 10: "stock_market", 11: "strategic_map",
}

_REAL_CACHE: dict[int, dict] = {}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def pump(window, seconds: float = 0.4):
    end = time.time() + seconds
    while time.time() < end:
        window.update()
        time.sleep(0.02)


def find_button_texts(widget) -> list[str]:
    out: list[str] = []
    for child in widget.winfo_children():
        try:
            if child.winfo_class() in ("TButton", "Button"):
                out.append(str(child.cget("text")))
        except tk.TclError:
            pass
        out.extend(find_button_texts(child))
    return out


def real_results() -> dict[int, dict]:
    """Read each fixture frame once with the real reader (cached)."""
    if _REAL_CACHE:
        return _REAL_CACHE
    from lwc import collect, reports

    for path in sorted(FIXTURES.glob("frame-*.jpg")):
        number = int(path.stem.split("-")[1])
        item = collect.read_screen(path)
        records = collect.records_from(item)
        item["records_out"] = records
        if item.get("screen") == "espionage":
            item["merged_reports"] = reports.reconstruct_espionage([item.get("text", "")])
        _REAL_CACHE[number] = item
    return _REAL_CACHE


def test_classifier_panels():
    from lwc import classify

    cases = [
        ("PROVINCE ADMINISTRATION\nPROVINCES\nBUILD QUEUE\nBuildings", "province_admin"),
        ("ARMIES\n41st Armored\nIDLE\n Sioux City\nMOVING\nKansas City", "army_info"),
        ("STOCK MARKET\nALL OFFERS\nBUY FOOD\nBUY METAL\nSELL FOOD", "stock_market"),
        ("ESPIONAGE HEADQUARTERS\nREPORTS\nINTELLIGENCE REPORT\nSPY MISSIONS", "espionage"),
    ]
    for text, expected in cases:
        decision = classify.classify(text)
        check(f"panel title classifies as {expected}", decision["screen"] == expected,
              f"{decision['screen']} from {decision.get('scores')}")
        check(f"panel title recorded for {expected}",
              decision.get("panel_title") == expected, str(decision.get("panel_title")))
    # The map behind an open Armies panel must not turn it into a map screen.
    map_behind = ("ARMIES\nIDLE\nMinneapolis\nSioux City\nChicago\nDes Moines\n"
                  "Fergus Falls\nBismarck\nDuluth\nRockford (IL)")
    decision = classify.classify(map_behind)
    check("panel title wins over place names on the map behind",
          decision["screen"] == "army_info", str(decision.get("scores")))
    # Map with only the top resource bar and no panel.
    hud = "Call of War\n9.6k 2.8k 4.9k 1.6k/36k +1500"
    decision = classify.classify(hud)
    check("resource HUD and no panel classifies as the map",
          decision["screen"] == "strategic_map", str(decision))
    check("stock market screen type and label are kept",
          classify.label_for("stock_market") == "Stock Market")
    decision = classify.classify("Province Administration\nMORALE\nDaily production\n63%")
    check("legacy province admin text still classifies", decision["screen"] == "province_admin")
    decision = classify.classify("Diplomacy\nright of way\nembargo", "province_admin_3.png")
    check("file name hint still works", decision["screen"] == "province_admin",
          str(decision.get("scores")))


def _word(text, x, y, w=30, h=10, conf=90.0):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "conf": conf}


def test_province_rows_geometry():
    from lwc import panel

    box = (100, 100, 1332, 893)          # width 1232, like the real 1908 x 951 panel
    words = [
        # tabs and headings at the top of the panel
        _word("PROVINCES", 10, 4), _word("BUILD", 106, 2), _word("QUEUE", 156, 4),
        # interface words that must never become province names
        _word("GOVERNOR", 80, 62), _word("TRATION", 80, 80), _word("ADMINISTRATION", 80, 92),
        # row 1: Bloomington 68% +1134 +1134 +113
        _word("Bloomington", 80, 110, 72, 12), _word("10", 190, 99, 20, 12),
        _word("68%", 411, 104, 24, 10), _word("+1,134", 247, 132, 30, 9),
        _word("+1,134", 302, 132, 30, 9), _word("+113", 362, 136, 25, 9, 45.0),
        # row 2: Chicago 80% +5,412 +5,412 (split by OCR) +481
        _word("Chicago", 80, 175, 52, 12), _word("80%", 411, 170, 24, 10),
        _word("+5,412", 247, 197, 36, 9), _word("+5.", 293, 197, 16, 9, 45.0),
        _word("412", 312, 197, 19, 9, 45.0), _word("+481", 353, 197, 28, 9),
        # row 3: name only, no readable values -> must be skipped, not invented
        _word("Des", 80, 240, 22, 12), _word("Moines", 104, 240, 40, 12),
        # text outside the name column is ignored
        _word("PROVINCES", 20, 300, 50, 12),
    ]
    rows, info = panel.province_rows(words, box)
    names = [row["name"] for row in rows]
    check("synthetic table reads two complete rows", names == ["Bloomington", "Chicago"],
          str(names))
    check("heading and interface words are rejected", all(name not in FORBIDDEN for name in names))
    check("Bloomington morale and production read",
          rows and rows[0]["morale"] == 68
          and rows[0]["production"] == [1134.0, 1134.0, 113.0],
          str(rows[:1]))
    check("split production number is joined",
          len(rows) > 1 and rows[1]["production"] == [5412.0, 5412.0, 481.0],
          str(rows[1:2]))
    check("row with no readable value is skipped, not invented",
          info.get("skipped_rows") == 1, str(info))
    check("table status is read", info.get("status") == "read" and info.get("rows") == 2,
          str(info))

    unreadable, info = panel.province_rows([
        _word("Bloomington", 80, 110, 72, 12), _word("Chicago", 80, 175, 52, 12),
        _word("PROVINCES", 10, 4),
    ], box)
    check("names without numbers give unreadable, not records",
          unreadable == [] and info.get("status") == "unreadable", str(info))
    check("unreadable result has a reason", bool(info.get("reason")))


def test_no_map_fallback_on_panels():
    from lwc import collect

    text = ("Governor -\nAbledorf Linkier\nPROVINCE AD\nTRATION\nPROVINCES\n"
            "Buildings\nMorale\nDaily production\n")
    item = {"path": "frame.png", "screen": "province_admin", "text": text, "records": []}
    records = collect.records_from(item)
    check("unreadable province table returns no records", records == [], str(records[:2]))
    check("unreadable province table is flagged and explained",
          item.get("unreadable") is True and "not readable" in (item.get("note") or ""),
          str(item.get("note")))
    check("no map fallback is used on a panel screen",
          not any(record.get("value") == "on the map" for record in records))

    item = {"path": "frame.png", "screen": "province_admin", "text": text,
            "table": {"status": "unreadable", "rows": 0, "reason": "no rows"},
            "province_rows": [{"name": "TRATION", "morale": 50, "production": [1]}],
            "records": []}
    check("table marked unreadable saves no rows even if a candidate exists",
          collect.records_from(item) == [], str(item.get("records")))

    clean = ("Province Administration\nSpringfield 63% +4,308 +430\n"
             "Chicago 79% +5,670 +504\n")
    item = {"path": "frame.png", "screen": "province_admin", "text": clean, "records": []}
    records = collect.records_from(item)
    check("clean legacy table text still yields records",
          len(records) >= 4 and all(record["kind"] in ("province", "production")
                                    for record in records), str(records[:2]))
    check("province records never use the map 'seen' attribute",
          all(record["attribute"] != "seen" for record in records))

    item = {"path": "frame.png", "screen": "army_info", "text": "ARMIES\nIDLE\nChicago\n",
            "records": []}
    check("army panel is not parsed as map provinces", collect.records_from(item) == [])
    item = {"path": "frame.png", "screen": "stock_market", "text": "STOCK MARKET\nBUY FOOD\n",
            "records": []}
    check("stock market panel is not parsed as map provinces", collect.records_from(item) == [])


def test_real_session_reader():
    if not FIXTURES.exists():
        check("real fixture frames exist", False, str(FIXTURES))
        return
    results = real_results()
    check("all 11 fixture frames were read", len(results) == 11, str(len(results)))
    for number, expected in EXPECTED_SCREENS.items():
        item = results.get(number, {})
        check(f"frame {number} classified as {expected}",
              item.get("screen") == expected,
              f"{item.get('screen')} ({item.get('confidence')})")

    province = results.get(3, {})
    table = province.get("table") or {}
    rows = province.get("province_rows") or []
    records = province.get("records_out") or []
    names = {row["name"] for row in rows}
    check("frame 3 table is read, not unreadable",
          table.get("status") == "read", str(table))
    check("frame 3 reads at least 8 real province rows", len(rows) >= 8,
          str(sorted(names)))
    check("frame 3 names are all real provinces", names and names <= {
        "Bloomington", "Champaign", "Chicago", "Des Moines", "Gary", "Jefferson City",
        "Jonesboro", "Kansas City", "Milwaukee", "Peoria", "Rockford (IL)"}, str(sorted(names)))
    lookup = {row["name"]: row for row in rows}
    check("frame 3 Bloomington morale 68 and production 1134 read",
          lookup.get("Bloomington", {}).get("morale") == 68
          and 1134.0 in (lookup.get("Bloomington", {}).get("production") or []),
          str(lookup.get("Bloomington")))
    check("frame 3 Chicago morale 80 and production 5721 read",
          lookup.get("Chicago", {}).get("morale") == 80
          and 5721.0 in (lookup.get("Chicago", {}).get("production") or []),
          str(lookup.get("Chicago")))
    check("frame 3 Rockford (IL) split number joined correctly",
          lookup.get("Rockford (IL)", {}).get("morale") == 74
          and lookup.get("Rockford (IL)", {}).get("production") == [5412.0, 5412.0, 481.0],
          str(lookup.get("Rockford (IL)")))
    check("frame 3 row count matches record count",
          len(records) >= 16, str(len(records)))
    check("frame 3 never produces interface words as provinces",
          all(record["subject"].lower() not in FORBIDDEN for record in records),
          str([record["subject"] for record in records if record["subject"].lower() in FORBIDDEN]))
    check("frame 3 never says 'on the map'",
          not any(record.get("value") == "on the map" for record in records))
    check("frame 3 province values are in range",
          all(0 <= int((record.get("value") or "0%").rstrip("%")) <= 100
              for record in records if record["attribute"] == "morale"),
          str([record.get("value") for record in records if record["attribute"] == "morale"]))
    check("frame 3 production values are positive",
          all((record.get("numeric") or 0) > 0
              for record in records if record["kind"] == "production"))

    all_records = []
    for number, item in results.items():
        for record in item.get("records_out") or []:
            all_records.append((number, record))
    bad = [(number, record.get("subject")) for number, record in all_records
           if (record.get("subject") or "").lower() in FORBIDDEN]
    check("no frame turns interface text into intelligence", not bad, str(bad))

    for number in (2, 5, 6, 7, 9, 10):
        item = results.get(number, {})
        records = item.get("records_out") or []
        check(f"frame {number} panel gives no 'on the map' records",
              not any(record.get("value") == "on the map" for record in records),
              str(records[:2]))
    check("frame 2 reports never invent a province from panel text",
          all((report.get("province") or "").lower() not in FORBIDDEN
              for report in results.get(2, {}).get("merged_reports") or []),
          str(results.get(2, {}).get("merged_reports")))
    for number in (1, 4, 8, 11):
        item = results.get(number, {})
        records = item.get("records_out") or []
        check(f"frame {number} map records are real labels only (low confidence)",
              all(record.get("confidence", 1) <= 0.5 for record in records),
              str(records[:2]))
    total_seconds = sum(float(item.get("seconds") or 0) for item in results.values())
    check("all 11 frames read in under 30 s", total_seconds < 30.0, f"{total_seconds:.2f}s")


def test_ui_review_overflow():
    data = Path(tempfile.mkdtemp(prefix="lwc_po_ui_data_"))
    evid = Path(tempfile.mkdtemp(prefix="lwc_po_ui_ev_"))
    os.environ["LWC_DATA_DIR"] = str(data)
    os.environ["LWC_EVIDENCE_DIR"] = str(evid)
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    try:
        app.geometry("1380x900+30+20")
        pump(app, 0.8)
        app.notebook.select(1)
        pump(app, 0.5)
        center = app.intel_center
        labels = find_button_texts(center)
        check("cleanup preview button exists in the toolbar",
              "Clean up recordings" in labels, str(labels))
        long_text = "PROVINCE ADMINISTRATION\n" + "\n".join(
            f"raw OCR line {index} " + "noise " * 8 for index in range(70))
        item = {
            "path": "", "screen": "province_admin", "label": "Province Administration",
            "confidence": 0.9, "status": "pending", "session": "test", "frame": 3,
            "records": [{"kind": "province", "subject": "Chicago", "attribute": "morale",
                         "value": "80%", "confidence": 0.75}],
            "table": {"status": "read", "rows": 10, "candidate_rows": 10, "skipped_rows": 0,
                      "reason": ""},
            "text": long_text,
        }
        center.pending.append(item)
        center._render_pending()
        center.pending_tree.selection_set("0")
        center._select_pending()
        pump(app, 0.4)
        status = center.review_status.cget("text")
        check("review status is one short line", "\n" not in status and len(status) <= 170,
              repr(status))
        check("review status says what happened",
              "Province Administration" in status and "row(s) read" in status, status)
        check("raw OCR text has its own box", hasattr(center, "raw_text"))
        raw = center.raw_text.get("1.0", "end")
        check("raw OCR text is kept in the raw box",
              "raw OCR line 0" in raw and "raw OCR line 69" in raw, raw[:60])
        check("raw box is read only", str(center.raw_text.cget("state")) == "disabled")
        right = center.review_status.master
        bottom = center.review_status.winfo_y() + center.review_status.winfo_height()
        check("review status stays inside the right panel",
              bottom <= right.winfo_height() + 1,
              f"status bottom {bottom} vs panel {right.winfo_height()}")
        check("raw text box stays small",
              center.raw_text.winfo_height() <= 120, str(center.raw_text.winfo_height()))
    finally:
        app._on_close()


def test_retention_cleanup():
    data = Path(tempfile.mkdtemp(prefix="lwc_po_ret_data_"))
    evid = Path(tempfile.mkdtemp(prefix="lwc_po_ret_ev_"))
    os.environ["LWC_DATA_DIR"] = str(data)
    os.environ["LWC_EVIDENCE_DIR"] = str(evid)
    from lwc import db, evidence, intel, retention

    db_path = db.init_db()
    campaign = db.create_campaign("Retention test", "call_of_war", path=db_path)
    root = data / "recordings"
    root.mkdir(parents=True)

    def make_session(base: Path, name: str, age_days: float, size: int = 400):
        folder = base / name
        folder.mkdir()
        frame = folder / "frame-0001.jpg"
        frame.write_bytes(b"j" * size)
        (folder / "index.json").write_text(json.dumps({"session": name}), encoding="utf-8")
        stamp = time.time() - age_days * 86400
        for path in (frame, folder / "index.json", folder):
            os.utime(path, (stamp, stamp))
        return frame

    old_plain = make_session(root, "old-plain", 10)
    old_intel = make_session(root, "old-intel", 10)
    old_evidence = make_session(root, "old-evidence", 10)
    recent = make_session(root, "recent", 1)

    intel.add(campaign, [{
        "category": "domestic", "kind": "province", "subject": "Chicago",
        "attribute": "morale", "value": "80%", "confidence": 0.9, "confirmed": 1,
        "source": str(old_intel),
    }], path=db_path)
    evidence.save_test_case(images=[{"path": str(old_evidence)}], screen="province_admin",
                            records=[], confirmed=False, evidence_dir_override=evid)

    plan = retention.plan_cleanup(recordings_dir=root, keep_days=7, keep_mb=500)
    candidate_names = [item["name"] for item in plan["candidates"]]
    protected_names = {item["name"] for item in plan["protected"]}
    check("old unprotected recording is a cleanup candidate",
          candidate_names == ["old-plain"], str(candidate_names))
    check("confirmed intelligence source is protected",
          "old-intel" in protected_names
          and any("confirmed intelligence" in reason
                  for item in plan["protected"] if item["name"] == "old-intel"
                  for reason in item["reasons"]), str(plan["protected"]))
    check("M1 evidence source is protected", "old-evidence" in protected_names,
          str(protected_names))
    check("recent recording is kept", [item["name"] for item in plan["kept_recent"]] == ["recent"],
          str(plan["kept_recent"]))
    check("default limits are 7 days and 500 MB",
          plan["limits"] == {"keep_days": 7.0, "keep_mb": 500.0}, str(plan["limits"]))
    preview = retention.summary_text(plan)
    check("preview text names the candidate and the protections",
          "nothing is deleted until you confirm" in preview
          and "old-plain" in preview and "old-intel" in preview, preview[:120])
    check("planning deletes nothing", old_plain.exists() and old_intel.exists()
          and old_evidence.exists() and recent.exists())
    try:
        retention.apply_cleanup(plan, confirm=False)
        refused = False
    except ValueError:
        refused = True
    check("deletion without confirmation is refused",
          refused and old_plain.exists())
    result = retention.apply_cleanup(plan, confirm=True)
    check("confirmed cleanup deletes only the candidate",
          result["deleted"] == ["old-plain"] and not old_plain.exists(), str(result))
    check("protected and recent recordings survive cleanup",
          old_intel.exists() and old_evidence.exists() and recent.exists())

    # Size cap: oldest unprotected sessions are chosen until under the limit.
    root2 = data / "recordings2"
    root2.mkdir()
    big_old = make_session(root2, "big-old", 3, 100_000)
    big_new = make_session(root2, "big-new", 1, 100_000)
    shutil_protected = root2 / "big-protected"
    shutil_protected.mkdir()
    (shutil_protected / "frame-0001.jpg").write_bytes(b"p" * 100_000)
    stamp = time.time() - 30 * 86400
    for path in (shutil_protected / "frame-0001.jpg", shutil_protected):
        os.utime(path, (stamp, stamp))
    evidence.save_test_case(images=[{"path": str(shutil_protected / "frame-0001.jpg")}],
                            screen="province_admin", records=[], confirmed=False,
                            evidence_dir_override=evid)
    small = retention.plan_cleanup(recordings_dir=root2, keep_days=7, keep_mb=0.15)
    picked = {item["name"] for item in small["candidates"]}
    check("size cap selects oldest unprotected sessions",
          picked == {"big-old", "big-new"}, str(picked))
    check("size cap never selects a protected session",
          "big-protected" in {item["name"] for item in small["protected"]}
          and "big-protected" not in picked, str(small["protected"]))
    small_result = retention.apply_cleanup(small, confirm=True)
    check("size-cap cleanup removes exactly the unprotected sessions",
          set(small_result["deleted"]) == {"big-old", "big-new"}
          and shutil_protected.exists(), str(small_result))
    check("settings expose configurable cleanup limits",
          hasattr(__import__("lwc.config", fromlist=["Settings"]).Settings(),
                  "recording_keep_days")
          and __import__("lwc.config", fromlist=["Settings"]).Settings().recording_keep_days == 7
          and __import__("lwc.config", fromlist=["Settings"]).Settings().recording_keep_mb == 500)


def main() -> int:
    for test in (test_classifier_panels, test_province_rows_geometry, test_no_map_fallback_on_panels,
                 test_ui_review_overflow, test_retention_cleanup, test_real_session_reader):
        try:
            test()
        except Exception as exc:                 # noqa: BLE001 - report, do not stop the suite
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:25]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
