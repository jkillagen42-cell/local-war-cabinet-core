"""Intelligence store, parsers, classifier, recorder, advisor and collection tests."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("LWC_DATA_DIR", str(Path(tempfile.gettempdir()) / "lwc_tests_intel"))

from lwc import advisor, classify, collect, db, intel, mapread, reports  # noqa: E402
from lwc.recorder import Recorder, dhash, hamming, is_duplicate  # noqa: E402

from PIL import Image  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def fresh_db():
    path = Path(tempfile.mkdtemp(prefix="lwc_intel_")) / "cabinet.db"
    db.init_db(path=path)
    with db.connect(path) as conn:
        first = conn.execute(
            "INSERT INTO campaign(name, game, created_at, updated_at) VALUES (?,?,?,?)",
            ("Alpha", "call_of_war", db.now_iso(), db.now_iso())).lastrowid
        second = conn.execute(
            "INSERT INTO campaign(name, game, created_at, updated_at) VALUES (?,?,?,?)",
            ("Beta", "call_of_war", db.now_iso(), db.now_iso())).lastrowid
    return path, first, second


# ----------------------------------------------------------------- store tests

def test_store_history_and_staleness():
    path, alpha, beta = fresh_db()
    base = {"category": "domestic", "kind": "province", "subject": "Springfield",
            "attribute": "morale", "confidence": 0.8}
    result = intel.add(alpha, [dict(base, value="63%", numeric=63)], session="s1", path=path)
    check("first record added", result["added"] == 1, str(result))
    result = intel.add(alpha, [dict(base, value="55%", numeric=55)], session="s2", path=path)
    check("changed value is a new row", result["added"] == 1 and result["stale"] == 1, str(result))
    rows = intel.records(alpha, path=path)
    check("both observations kept", len(rows) == 2, f"{len(rows)} rows")
    live = intel.records(alpha, include_stale=False, path=path)
    check("only the newest is live", len(live) == 1 and live[0]["value"] == "55%",
          str([row["value"] for row in live]))
    history = intel.history(alpha, "Springfield", path=path)
    check("history lists old and new", len(history) == 2, str(len(history)))
    result = intel.add(alpha, [dict(base, value="55%", numeric=55)], session="s3", path=path)
    check("same value updates instead of duplicating", result["added"] == 0 and result["updated"] == 1,
          str(result))

    intel.add(beta, [dict(base, value="10%", numeric=10)], session="s1", path=path)
    beta_live = intel.records(beta, include_stale=False, path=path)
    check("campaigns stay separate", len(beta_live) == 1 and beta_live[0]["value"] == "10%",
          str([row["value"] for row in beta_live]))
    alpha_live = intel.records(alpha, include_stale=False, path=path)
    check("alpha unchanged by beta", alpha_live[0]["value"] == "55%", str(alpha_live[0]["value"]))

    intel.confirm([alpha_live[0]["id"]], path=path)
    confirmed = intel.records(alpha, include_stale=False, path=path)[0]
    check("confirm marks the user's value", confirmed["confirmed"] == 1
          and confirmed["evidence_class"] == "manual", str(dict(confirmed)))

    intel.add(alpha, [dict(base, kind="resource", subject="food", attribute="stockpile",
                           value="21,000", numeric=21000)], session="s1", path=path)
    summary = intel.completeness(alpha, path=path)
    check("completeness counts covered groups", summary["covered"] == 2, str(summary["basis"]))
    check("completeness explains its basis", "information groups" in summary["basis"],
          summary["basis"])
    gaps = intel.missing(alpha, path=path)
    check("missing list names what to collect", any(g["state"] == "missing" for g in gaps),
          str([g["state"] for g in gaps]))
    sessions = intel.sessions(alpha, path=path)
    check("collection history lists sessions", len(sessions) >= 2, str(sessions))


# ------------------------------------------------------------- parser tests

PROVINCE_TEXT = """Province Administration
Springfield        63%   +4,308  +430
Chicago            79%   +5,670  +504
Des Moines         40%   +1,166  +81
Rockford (IL)      65%   +4,950  +430
Barracks level 2
"""


def test_province_admin_parser():
    rows = reports.parse_province_admin(PROVINCE_TEXT)
    names = {row["name"].lower(): row for row in rows}
    check("four province rows read", len(rows) >= 4, str([row["name"] for row in rows]))
    springfield = names.get("springfield")
    check("Springfield morale read", springfield and springfield["morale"] == 63,
          str(springfield))
    check("Springfield production read", springfield and 4308 in springfield["production"],
          str(springfield and springfield["production"]))
    check("low morale province kept", names.get("des moines", {}).get("morale") == 40,
          str(names.get("des moines")))
    records = reports.province_records(rows, source="province.png")
    morale_rows = [row for row in records if row["attribute"] == "morale"]
    check("records created for morale", len(morale_rows) >= 4, str(len(morale_rows)))
    check("record value has a percent sign", "%" in morale_rows[0]["value"], morale_rows[0]["value"])


ESPIONAGE_FRAME_ONE = """Espionage
12.03.2026
South Quebec
Dartmouth
Building level 1
Morale decreased by 10
"""

ESPIONAGE_FRAME_TWO = """South Quebec
Dartmouth
Building level 1
Morale decreased by 10
13.03.2026
South Quebec
Sherbrooke
Building levels 1, 3 and 1
4,399 units of metal destroyed
"""


def test_espionage_parser_and_reconstruction():
    first = reports.parse_espionage(ESPIONAGE_FRAME_ONE, frame=1)
    check("first frame yields one report", len(first) == 1, str(first))
    report = first[0]
    check("country read", report["country"] is not None and "South Quebec" in report["country"],
          str(report))
    check("province read", (report["province"] or "").startswith("Dartmouth"), str(report))
    check("date read", report["date"] == "2026-03-12", str(report["date"]))
    check("morale change read", report["morale_change"] == 10, str(report["morale_change"]))
    check("building level read", 1 in report["levels"], str(report["levels"]))

    merged = reports.reconstruct_espionage([ESPIONAGE_FRAME_ONE, ESPIONAGE_FRAME_TWO])
    check("two frames give two unique reports", len(merged) == 2,
          str([(m["country"], m["province"]) for m in merged]))
    sherbrooke = [m for m in merged if (m["province"] or "").startswith("Sherbrooke")]
    check("second report found", len(sherbrooke) == 1, str(sherbrooke))
    if sherbrooke:
        check("levels merged from one line", sorted(sherbrooke[0]["levels"]) == [1, 3],
              str(sherbrooke[0]["levels"]))
        check("destroyed amount parsed",
              sherbrooke[0]["destroyed"] and sherbrooke[0]["destroyed"]["amount"] == 4399,
              str(sherbrooke[0]["destroyed"]))
    backward = reports.reconstruct_espionage([ESPIONAGE_FRAME_TWO, ESPIONAGE_FRAME_ONE,
                                              ESPIONAGE_FRAME_TWO])
    check("scrolling backward adds no duplicates", len(backward) == 2,
          str([(b["province"], b["frames"]) for b in backward]))

    incomplete = reports.reconstruct_espionage(["Morale decreased by 10\nbuilding level 2"])
    check("incomplete report preserved and marked",
          len(incomplete) == 1 and incomplete[0].get("partial") is True, str(incomplete))
    records = reports.report_records(merged, source="esp.png", observed_at=db.now_iso())
    check("espionage records created", len(records) >= 2, str(len(records)))
    check("records say what changed", any("morale changed" in (r["value"] or "") for r in records),
          str([r["value"] for r in records]))


def test_classifier():
    decision = classify.classify("Province Administration\nMORALE\nDaily production\n63%")
    check("province admin recognised", decision["screen"] == "province_admin", str(decision))
    decision = classify.classify("Espionage\nspy agent\nreports\nmission")
    check("espionage recognised", decision["screen"] == "espionage", str(decision))
    decision = classify.classify("Research\ntechnology tree\ndoctrine")
    check("research recognised", decision["screen"] == "research", str(decision))
    decision = classify.classify("\x01\x02 meaningless")
    check("unknown text is not forced into a category",
          decision["screen"] == "unknown" and decision["confidence"] <= 0.35, str(decision))
    decision = classify.classify("Diplomacy\nright of way\nembargo", "province_admin_3.png")
    check("file name helps the classifier", decision["screen"] == "province_admin", str(decision))
    map_text = ("CLEVELAND\nPITTSBURGH\nHARRISBURG\nPHILADELPHIA\nSPRINGFIELD\n"
                "MORALE 63%\nDaily production\n+4,308")
    decision = classify.classify(map_text)
    check("map with a province panel is not a table", decision["screen"] == "strategic_map",
          str(decision))
    table_text = ("Province Administration\nSpringfield 63%\nChicago 79%\n"
                  "Des Moines 40%\nRockford 65%")
    decision = classify.classify(table_text)
    check("real table still recognised", decision["screen"] == "province_admin", str(decision))


def test_map_reader():
    text = "CLEVELAND\n10\nPITTSBURGH\nHARRISBURG\nSpringfield\n63%\nWorld News\n25%"
    found = mapread.find_provinces(text)
    names = {item["name"].lower() for item in found}
    check("map province from label", "springfield" in names, str(found))
    check("menu words are not provinces", "world news" not in names, str(names))
    check("morale value kept", any(item["morale"] == 63 for item in found), str(found))
    records = mapread.province_records(found, source="map.png")
    check("map records marked as text-read", records and records[0]["confidence"] <= 0.5,
          str(records[:1]))
    labels = mapread.find_provinces("CLEVELAND\nPITTSBURGH\nWARREN\nMORALE")
    check("labels alone give low-confidence province rows",
          {item["name"] for item in labels} >= {"CLEVELAND", "PITTSBURGH"}
          and all(item["morale"] is None for item in labels), str(labels))
    label_records = mapread.province_records(labels, source="map.png")
    check("label-only rows say just that the province was seen",
          label_records and label_records[0]["attribute"] == "seen", str(label_records[:1]))


# ------------------------------------------------------------- recorder tests

def test_hashes_and_duplicates():
    flat = Image.linear_gradient("L").resize((200, 120)).convert("RGB")
    other = Image.effect_noise((200, 120), 64).convert("RGB")
    check("same picture same hash", dhash(flat) == dhash(flat.copy()))
    check("different picture different hash", hamming(dhash(flat), dhash(other)) > 10,
          str(hamming(dhash(flat), dhash(other))))
    check("near duplicate detected", is_duplicate(dhash(flat), dhash(flat.copy())) is True)
    check("change breaks the duplicate test", is_duplicate(dhash(flat), dhash(other)) is False)


def test_recorder_with_fake_capture():
    import lwc.capture as capture_module

    folder = Path(tempfile.mkdtemp(prefix="lwc_record_"))
    dark = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
    light = Image.effect_noise((320, 200), 90).convert("RGB")
    frames = [dark, dark.copy(), light, light.copy(), dark.copy()]
    state = {"index": 0}

    class FakeWindow:
        def label(self):
            return "Fake game window  [fake.exe]  320x200"

    def fake_capture(window):
        index = min(state["index"], len(frames) - 1)
        state["index"] += 1
        return frames[index].copy(), "fake"

    original = capture_module.capture_window
    capture_module.capture_window = fake_capture
    try:
        recorder = Recorder(FakeWindow(), folder, interval=0.05, change_limit=3,
                            max_frames=5)
        recorder.start()
        deadline = 5.0
        import time as _time
        started = _time.time()
        while (recorder.captures < 4 or len(recorder.frames) < 2) and _time.time() - started < deadline:
            _time.sleep(0.05)
        summary = recorder.stop()
    finally:
        capture_module.capture_window = original

    check("recorder keeps changed frames only", summary["kept"] == 2, str(summary["kept"]))
    check("recorder counts duplicates", summary["duplicates"] >= 1, str(summary["duplicates"]))
    check("frames written to disk", all(Path(frame["path"]).exists() for frame in summary["frames"]),
          summary["frames"])
    check("session index written", (folder / summary["session"] / "index.json").exists())
    check("frame count limited", len(summary["frames"]) <= 5)


# --------------------------------------------------------------- advisor tests

def test_advisor_uses_the_store():
    path, alpha, _beta = fresh_db()
    now = db.now_iso()
    intel.add(alpha, [
        {"category": "domestic", "kind": "province", "subject": "Springfield",
         "attribute": "morale", "value": "31%", "numeric": 31, "confidence": 0.9,
         "observed_at": now},
        {"category": "domestic", "kind": "resource", "subject": "food",
         "attribute": "stockpile", "value": "0", "numeric": 0, "confidence": 0.8,
         "observed_at": now},
        {"category": "foreign", "kind": "espionage", "subject": "Dartmouth",
         "attribute": "South Quebec", "value": "morale changed by 10", "confidence": 0.7,
         "observed_at": now, "report_date": "2026-03-12"},
    ], session="s1", path=path)
    recs = advisor.advise(alpha, path=path)
    titles = [rec["title"] for rec in recs]
    check("advisor sees low morale", any("morale" in title.lower() for title in titles), str(titles))
    check("advisor sees an empty resource", any("run out" in title.lower() for title in titles),
          str(titles))
    check("advisor uses the espionage report", any("Dartmouth" in rec["evidence"] for rec in recs),
          str([rec["evidence"] for rec in recs][:4]))
    check("advisor names its sources", all(isinstance(rec.get("sources"), list) for rec in recs))
    check("advisor says what is missing", any(rec.get("missing") for rec in recs), str(recs[0]))
    check("advisor flags missing collection", any("gaps" in title.lower() for title in titles),
          str(titles))
    for rec in recs:
        for field in ("priority", "observation" if False else "evidence", "action", "risk",
                      "confidence", "missing"):
            check(f"recommendation has {field}", rec.get(field) is not None, str(rec)[:120])
        break

    from lwc.advisor import retrieve, context_for
    rows = retrieve(alpha, "What is the morale of Springfield?", path=path)
    check("retrieval finds the named province", rows and rows[0]["subject"] == "Springfield",
          str([row["subject"] for row in rows][:3]))
    context = context_for(alpha, "morale", path=path)
    check("context lists record ids", "#" in context, context[:120])


def test_collect_records_from_state():
    state = {
        "armies": [{"owner": "France", "relation": "enemy", "province": "Normandy",
                    "units": [{"type": "Infantry", "count": 20}], "confidence": 0.8,
                    "evidence_class": "observed"}],
        "provinces": [{"name": "Springfield", "relation": "self", "morale": 63,
                       "confidence": 0.9}],
        "diplomacy": [{"nation": "Italy", "relation": "alliance", "confidence": 0.8}],
        "resources": {"food": 21000, "goods": None},
    }
    records = collect.records_from_state(state, source="live.png")
    kinds = [record["kind"] for record in records]
    check("state yields army, province, diplomacy and resource rows",
          {"army", "province", "diplomacy", "resource"} <= set(kinds), str(kinds))
    check("empty resource is skipped", all(record["value"] != "None" for record in records),
          str(records))
    check("self province is domestic", any(record["kind"] == "province"
                                           and record["category"] == "domestic"
                                           for record in records), str(records))


def main() -> int:
    tests = [test_store_history_and_staleness, test_province_admin_parser,
             test_espionage_parser_and_reconstruction, test_classifier, test_map_reader,
             test_hashes_and_duplicates, test_recorder_with_fake_capture,
             test_advisor_uses_the_store, test_collect_records_from_state]
    for test in tests:
        try:
            test()
        except Exception as exc:                 # noqa: BLE001 - report, do not stop the suite
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:20]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
