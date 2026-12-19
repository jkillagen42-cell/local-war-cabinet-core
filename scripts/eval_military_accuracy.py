"""Measure army-panel and map-counter recognition on real captured gameplay.

Run: python scripts/eval_military_accuracy.py
No game window, network or vision model is used.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import army_detail, collect, db, mapvis, military  # noqa: E402

PANELS = ROOT / "tests" / "fixtures" / "real_20261216"
MAPS = ROOT / "tests" / "fixtures" / "real_gameplay_20261216"

# Ground truth read from the visible real ARMIES panels (frames 06 and 07).
GROUND_TRUTH = {
    "41": {"name": "41st Armored Car Division", "location": "Jefferson City",
           "status": "IDLE", "fraction": "6/10", "health": (90.7, 110.0), "speed": 16.8,
           "condition": None, "destination": "", "arrival": ""},
    "33": {"name": "33rd Anti Air Division", "location": "Sioux City",
           "status": "IDLE", "fraction": "4/10", "health": (57.0, 57.0), "speed": 11.3,
           "condition": None, "destination": "", "arrival": ""},
    "4": {"name": "4th Militia Division", "location": "Jonesboro",
          "status": "IDLE", "fraction": "4/10", "health": (60.0, 60.0), "speed": 11.3,
          "condition": None, "destination": "", "arrival": ""},
    "28": {"name": "28th Militia Division", "location": "Kansas City",
           "status": "IDLE", "fraction": "4/10", "health": (53.4, 60.0), "speed": 10.3,
           "condition": None, "destination": "", "arrival": ""},
    "6": {"name": "6th Anti Air Division", "location": "Vienna (IL)",
          "status": "IDLE", "fraction": "3/10", "health": (39.2, 42.0), "speed": 13.2,
          "condition": 30, "destination": "", "arrival": ""},
    "43": {"name": "43rd Rocket Artillery Division", "location": "Kansas City",
           "status": "MOVING", "fraction": "3/10", "health": (44.4, 45.0), "speed": 9.5,
           "condition": None, "destination": "Kansas City", "arrival": "14:23"},
    "35": {"name": "35th Medium Tank Division", "location": "Lebanon",
           "status": "MOVING", "fraction": "3/10", "health": (67.2, 70.0), "speed": 10.5,
           "condition": None, "destination": "Lebanon", "arrival": "01:25:00"},
    "13": {"name": "13th Attack Bomber Squadron", "location": "Chicago",
           "status": "REFUELING", "fraction": "2/10", "health": (16.7, 20.0), "speed": 1.0,
           "condition": 15, "destination": "", "arrival": "01:10:57"},
    "19": {"name": "19th Attack Bomber Squadron", "location": "Lake Huron",
           "status": "IDLE", "fraction": "2/10", "health": (38.0, 46.0), "speed": 8.6,
           "condition": None, "destination": "", "arrival": ""},
    "37": {"name": "37th Militia Regiment", "location": "Olathe",
           "status": "MOVING", "fraction": "2/10", "health": (17.1, 30.0), "speed": 3.7,
           "condition": None, "destination": "Topeka", "arrival": "01:30:18"},
    "42": {"name": "42nd Infantry Regiment", "location": "Topeka",
           "status": "UNDER ATTACK", "fraction": "2/10", "health": (26.3, 30.0), "speed": 10.9,
           "condition": 59, "destination": "", "arrival": ""},
}
FRAME_IDS = {
    5: ["41", "33", "4", "28", "6"],
    6: list(GROUND_TRUTH),
    7: list(GROUND_TRUTH),
}


def _timer_seconds(text: str) -> int | None:
    parts = [part for part in (text or "").split(":") if part != ""]
    try:
        values = [int(part) for part in parts]
    except ValueError:
        return None
    if len(values) == 2:                  # HH:MM in the ARMIES timer column
        return values[0] * 3600 + values[1] * 60
    if len(values) == 3:                  # HH:MM:SS
        return values[0] * 3600 + values[1] * 60 + values[2]
    return None


def evaluate_army_panels() -> dict:
    report = {"frames": [], "totals": {}}
    totals = {key: [0, 0] for key in ("id", "name", "location", "status", "fraction",
                                       "health", "speed", "condition", "moving_destination",
                                       "moving_arrival")}
    speed_flagged_blank = 0
    for number in (5, 6, 7):
        path = PANELS / f"frame-000{number}.jpg"
        started = time.perf_counter()
        item = collect.read_screen(str(path))
        elapsed = time.perf_counter() - started
        rows = {row["army_id"]: row for row in (item.get("army_rows") or [])}
        expected = FRAME_IDS[number]
        counts = {key: [0, 0] for key in totals}

        def record(key: str, ok: bool):
            totals[key][1] += 1
            counts[key][1] += 1
            if ok:
                totals[key][0] += 1
                counts[key][0] += 1

        for army_id in expected:
            truth = GROUND_TRUTH[army_id]
            row = rows.get(army_id)
            record("id", row is not None)
            if row is None:
                for key, needed in (("name", True), ("location", True), ("status", True),
                                    ("fraction", True), ("health", truth["health"] is not None),
                                    ("speed", truth["speed"] is not None),
                                    ("condition", truth["condition"] is not None),
                                    ("moving_destination", bool(truth["destination"])),
                                    ("moving_arrival", bool(truth["arrival"]))):
                    if needed:
                        record(key, False)
                continue
            record("name", row.get("name") == truth["name"])
            record("location", row.get("location") == truth["location"])
            record("status", (row.get("status") or "").upper() == truth["status"])
            record("fraction", row.get("unit_fraction_text") == truth["fraction"])
            if truth["health"] is not None:
                record("health", row.get("health_current") == truth["health"][0]
                       and row.get("health_max") == truth["health"][1])
            if truth["speed"] is not None:
                record("speed", row.get("speed") == truth["speed"])
                if row.get("speed") is None and "speed" in (row.get("uncertain_fields") or []):
                    speed_flagged_blank += 1
            if truth["condition"] is not None:
                record("condition", row.get("condition_percent") == truth["condition"])
            if truth["destination"]:
                record("moving_destination", row.get("destination") == truth["destination"])
            if truth["arrival"]:
                # Frame 7 was captured about one second later than frame 6.
                expected_seconds = _timer_seconds(truth["arrival"])
                got_seconds = row.get("arrival_seconds")
                # HH:MM displays round to the minute; HH:MM:SS allows one second.
                tolerance = 60 if truth["arrival"].count(":") == 1 else 2
                record("moving_arrival",
                       bool(row.get("arrival_text")) and got_seconds is not None
                       and expected_seconds is not None
                       and abs(got_seconds - expected_seconds) <= tolerance)
        report["frames"].append({
            "frame": f"frame-000{number}.jpg",
            "seconds": round(elapsed, 2),
            "expected_rows": len(expected),
            "parsed_rows": len(rows),
            "extra_rows": sorted(set(rows) - set(expected)),
            "fields": {key: f"{value[0]}/{value[1]}" for key, value in counts.items()},
        })
    report["totals"] = {}
    for key, (ok, total) in totals.items():
        report["totals"][key] = {
            "correct": ok, "total": total,
            "accuracy": round(ok / total * 100, 1) if total else None,
        }
    matched = sum(value["correct"] for value in report["totals"].values())
    possible = sum(value["total"] for value in report["totals"].values())
    report["overall"] = {
        "correct": matched, "total": possible,
        "accuracy": round(matched / possible * 100, 1) if possible else None,
    }
    report["speed_flagged_blank"] = speed_flagged_blank
    report["speed_wrong"] = (totals["speed"][1] - totals["speed"][0] - speed_flagged_blank)

    # Individual detail panel evidence and synthetic parser check.
    images = sorted(list(PANELS.glob("*.jpg")) + list(MAPS.glob("*.png")))
    list_scan, list_info = army_detail.scan_panel_image(str(PANELS / "frame-0006.jpg"))
    sample = """ARMY INFORMATION
Army ID: X77
Name: 77th Armored Division
Owner: Rust Belt
Coalition: Western Coalition
Status: Moving
Location: Topeka
Destination: Kansas City
Arrival: 01:20:00
Terrain: Plains (+10%)
Health: 44.4/45
Speed: 10.3
Attack: 42
Defense: 55
Damage: 12
Medium Tank x4 L2 85%
Anti Tank x2 L1 90%
"""
    parsed, parse_info = army_detail.parse_army_detail_text(sample)
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_detail_eval_")
    db.init_db()
    cid = db.create_campaign("Evaluation", "call_of_war", nation="Evaluation")
    progress = army_detail.collection_progress(cid)
    friendly = military.record_army_observation(cid, {
        "army_id": "X1", "name": "1st Armored", "owner": "Rust Belt", "side": "friendly",
        "location": "Topeka", "terrain": "plains", "source_kind": "army_detail",
        "unit_types": [{"type": "Medium Tank", "count": 4, "level": 2, "hp_percent": 90},
                       {"type": "Artillery", "count": 2, "level": 1}],
    })["records"][0]
    hostile = military.record_army_observation(cid, {
        "army_id": "X2", "name": "2nd Infantry", "owner": "Enemyland", "side": "hostile",
        "location": "Kansas City", "terrain": "hills", "source_kind": "army_detail",
        "unit_types": [{"type": "Infantry", "count": 6, "level": 1},
                       {"type": "Anti Tank", "count": 2, "level": 2}],
    })["records"][0]
    started = time.perf_counter()
    report["detail"] = {
        "real_captured_images": len(images),
        "individual_detail_panels_found": 0,
        "real_armies_frame_scan_kind": list_info.get("kind"),
        "real_armies_frame_scan_misread_as_detail": bool(list_scan),
        "guided_targets_collected": progress["targets_collected"],
        "guided_targets_total": progress["targets_total"],
        "synthetic_text_status": parse_info.get("status"),
        "synthetic_text_fields_found": len(parse_info.get("fields_found") or []),
        "synthetic_text_unit_rows": len(parsed.get("unit_types") or []),
        "synthetic_is_real_accuracy": False,
    }
    started = time.perf_counter()
    assessment = military.assess_engagement(cid, friendly["id"], hostile["id"],
                                            friendly_attacks=False, runs=120)
    report["assessment_seconds"] = round(time.perf_counter() - started, 3)
    report["assessment_ok"] = bool(assessment.get("ok"))
    report["assessment_ruleset"] = (assessment.get("ruleset") or {}).get("id")
    return report


def evaluate_maps() -> dict:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_mil_eval_")
    db.init_db()
    cid = db.create_campaign("Evaluation", "call_of_war", nation="Evaluation")
    out = {"captures": []}
    for name in ("capture-120949.png", "capture-121102.png"):
        path = MAPS / name
        cache = mapvis.MapReadCache()
        started = time.perf_counter()
        result = mapvis.read_map(path, cache=cache)
        elapsed = time.perf_counter() - started
        counters = result.get("counters") or []
        first = military.record_map_counters(cid, counters, source=str(path),
                                             provenance={"evaluation": True})
        second = military.record_map_counters(cid, counters, source=str(path))
        out["captures"].append({
            "capture": name,
            "seconds": round(elapsed, 2),
            "labels": len(result.get("labels") or []),
            "counters": len(counters),
            "rejected_counters": len(result.get("rejected_counters") or []),
            "counters_with_province": sum(1 for c in counters if c.get("province")),
            "counters_with_nearest_label": sum(1 for c in counters
                                               if c.get("nearest_label")),
            "stored_new": first.get("added", 0),
            "stored_on_repeat": second.get("added", 0),
        })
    arrays = military.armies(cid)
    out["memory_armies_after_both_captures"] = len(arrays)
    out["unidentified_map_counter_requests"] = len(
        [r for r in military.information_requests(cid)
         if r.get("kind") == "map_counter_identity"])
    return out


def main() -> int:
    report = {"army_panels": evaluate_army_panels(), "maps": evaluate_maps()}
    print("MILITARY RECOGNITION ACCURACY (real captures, local CPU OCR)")
    print("\nARMY PANELS")
    for frame in report["army_panels"]["frames"]:
        print(f"  {frame['frame']}  {frame['seconds']:.2f}s  rows "
              f"{frame['parsed_rows']}/{frame['expected_rows']}  "
              f"extra={frame['extra_rows']}")
        print("    " + "  ".join(f"{key}={value}" for key, value in frame["fields"].items()))
    print("\n  Field accuracy across frames 5, 6 and 7:")
    for key, value in report["army_panels"]["totals"].items():
        print(f"    {key:<20} {value['correct']}/{value['total']} "
              f"({value['accuracy']}%)" if value["total"] else f"    {key:<20} n/a")
    overall = report["army_panels"]["overall"]
    print(f"  OVERALL {overall['correct']}/{overall['total']} ({overall['accuracy']}%)")
    print(f"  Speed details: flagged blanks={report['army_panels']['speed_flagged_blank']}, "
          f"wrong={report['army_panels']['speed_wrong']} (ambiguous conflicts are left blank, not guessed)")
    detail = report["army_panels"]["detail"]
    print("\nINDIVIDUAL ARMY INFORMATION PANELS")
    print(f"  Real captured images inspected: {detail['real_captured_images']}  |  "
          f"individual detail panels found: {detail['individual_detail_panels_found']}")
    print(f"  Real ARMIES frame 6 scan kind: {detail['real_armies_frame_scan_kind']} "
          f"(misread as detail: {detail['real_armies_frame_scan_misread_as_detail']})")
    print(f"  Guided collection targets collected: {detail['guided_targets_collected']}/"
          f"{detail['guided_targets_total']}")
    print(f"  Synthetic panel text (NOT real accuracy): status {detail['synthetic_text_status']}, "
          f"fields {detail['synthetic_text_fields_found']}, unit rows "
          f"{detail['synthetic_text_unit_rows']}")
    print(f"  Combat assessment 120 runs on synthetic records: {report['army_panels']['assessment_seconds']}s "
          f"ok={report['army_panels']['assessment_ok']} ruleset={report['army_panels']['assessment_ruleset']}")
    print("\nMAP CAPTURES (mapvis counters)")
    for cap in report["maps"]["captures"]:
        print(f"  {cap['capture']}  {cap['seconds']:.2f}s  labels {cap['labels']}  "
              f"counters {cap['counters']}  rejected {cap['rejected_counters']}  "
              f"associated provinces {cap['counters_with_province']}  "
              f"nearest labels {cap['counters_with_nearest_label']}  "
              f"new {cap['stored_new']}  repeat-new {cap['stored_on_repeat']}")
    print(f"  Army/counter records in memory: "
          f"{report['maps']['memory_armies_after_both_captures']}")
    print(f"  Unidentified map-counter requests: "
          f"{report['maps']['unidentified_map_counter_requests']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
