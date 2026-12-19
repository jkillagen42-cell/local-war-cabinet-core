"""Measure persistent geographic memory on real map captures and pan/zoom views.

Run: python scripts/eval_geography.py
No game window, network or vision model is used. All work is local CPU OCR and
SQLite. The script prints duplicate detection, geographic matching accuracy,
memory use and processing timings.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import army_detail, db, geography, mapvis  # noqa: E402

MAPS = ROOT / "tests" / "fixtures" / "real_gameplay_20261216"
DETAIL_DIR = ROOT / "tests" / "fixtures" / "real_army_detail"


def _copy_label(label: dict, dx: float = 0.0, dy: float = 0.0, scale: float = 1.0) -> dict:
    box = label.get("box") or [0, 0, 0, 0]
    x, y, w, h = [float(v) for v in box]
    return {
        **label,
        "box": [x * scale + dx, y * scale + dy, w * scale, h * scale],
        "height": max(1.0, h * scale),
    }


def _copy_counter(counter: dict, dx: float = 0.0, dy: float = 0.0, scale: float = 1.0) -> dict:
    box = counter.get("box") or [0, 0, 0, 0]
    x, y, w, h = [float(v) for v in box]
    return {**counter, "box": [x * scale + dx, y * scale + dy, w * scale, h * scale]}


def _relation_map(cid: int) -> dict[tuple[str, str], tuple[float, float, int]]:
    return {(row["from_key"], row["to_key"]): (float(row["dx"]), float(row["dy"]),
                                               int(row["observations"]))
            for row in geography.relations(cid)}


def evaluate() -> dict:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_geo_eval_")
    db.init_db()
    cid = db.create_campaign("Geography evaluation", "call_of_war", nation="Evaluation")
    report: dict = {"captures": [], "duplicate_detection": {}, "geographic_accuracy": {},
                    "performance": {}, "memory": {}, "detail": {}}
    first_visual = None
    for name in ("capture-120949.png", "capture-121102.png"):
        path = MAPS / name
        cache = mapvis.MapReadCache()
        started = time.perf_counter()
        visual = mapvis.read_map(path, cache=cache)
        read_seconds = time.perf_counter() - started
        if first_visual is None:
            first_visual = visual
        tracemalloc.start()
        started = time.perf_counter()
        first = geography.observe_map(cid, visual, source=str(path))
        observe_seconds = time.perf_counter() - started
        _current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        started = time.perf_counter()
        repeat = geography.observe_map(cid, visual, source=str(path))
        repeat_seconds = time.perf_counter() - started
        report["captures"].append({
            "capture": name,
            "map_read_seconds": round(read_seconds, 2),
            "labels": len(visual.get("labels") or []),
            "counters": len(visual.get("counters") or []),
            "observe_seconds": round(observe_seconds, 4),
            "repeat_observe_seconds": round(repeat_seconds, 4),
            "first": first,
            "repeat": repeat,
            "peak_memory_kb": round(peak / 1024.0, 1),
        })
        report["memory"].setdefault("observe_map_peak_kb", []).append(round(peak / 1024.0, 1))

    # Duplicate detection and geographic matching across camera pan and zoom.
    if first_visual and len(first_visual.get("labels") or []) >= 2:
        labels = first_visual.get("labels") or []
        counters = first_visual.get("counters") or []
        before_relations = _relation_map(cid)
        before_layout = geography.layout(cid)
        pan_visual = {
            **first_visual,
            "labels": [_copy_label(label, dx=140, dy=90) for label in labels],
            "counters": [_copy_counter(counter, dx=140, dy=90) for counter in counters],
        }
        pan = geography.observe_map(cid, pan_visual, source="synthetic-pan.png")
        after_pan_relations = _relation_map(cid)
        after_pan_layout = geography.layout(cid)
        zoom_visual = {
            **first_visual,
            "labels": [_copy_label(label, scale=2.0) for label in labels],
            "counters": [_copy_counter(counter, scale=2.0) for counter in counters],
            "zoom": {"bucket": "near",
                     "median_label_height": (first_visual.get("zoom") or {}).get(
                         "median_label_height", 14.0) * 2.0},
        }
        zoom = geography.observe_map(cid, zoom_visual, source="synthetic-zoom.png")
        after_zoom_relations = _relation_map(cid)
        after_zoom_layout = geography.layout(cid)
        max_offset_error = 0.0
        for key, (dx, dy, _obs) in before_relations.items():
            if key in after_zoom_relations:
                zdx, zdy, _zobs = after_zoom_relations[key]
                max_offset_error = max(max_offset_error, abs(dx - zdx), abs(dy - zdy))
        max_layout_error = 0.0
        for key, pos in before_layout.items():
            if key in after_zoom_layout and pos.get("placed") and after_zoom_layout[key].get("placed"):
                max_layout_error = max(
                    max_layout_error,
                    abs(pos["x"] - after_zoom_layout[key]["x"]),
                    abs(pos["y"] - after_zoom_layout[key]["y"]))
        label_count = len(labels)
        report["duplicate_detection"] = {
            "repeat_same_view_duplicate": bool(repeat.get("duplicate_view")),
            "repeat_new_provinces": repeat.get("new_provinces"),
            "repeat_new_counters": repeat.get("counters_new"),
            "pan_duplicate_view": bool(pan.get("duplicate_view")),
            "pan_new_relations": pan.get("relations_new"),
            "pan_new_counters": pan.get("counters_new"),
            "zoom_duplicate_view": bool(zoom.get("duplicate_view")),
            "zoom_new_provinces": zoom.get("new_provinces"),
            "zoom_relations_updated": zoom.get("relations_updated"),
        }
        report["geographic_accuracy"] = {
            "labels_in_reference_view": label_count,
            "pan_matched_labels": pan.get("matched_provinces"),
            "pan_label_identity_percent": round(
                100.0 * (pan.get("matched_provinces") or 0) / label_count, 1),
            "zoom_matched_labels": zoom.get("matched_provinces"),
            "zoom_label_identity_percent": round(
                100.0 * (zoom.get("matched_provinces") or 0) / label_count, 1),
            "max_relative_offset_error_label_heights": round(max_offset_error, 4),
            "max_layout_error_label_heights": round(max_layout_error, 4),
            "relative_relations": len(before_relations),
            "note": ("Relative offsets are normalised by label height. Accuracy is label "
                     "identity matching and offset stability, not world-coordinate accuracy."),
        }

    # Processing performance and memory for the read-only geographic views.
    timings = {"layout": [], "coverage": [], "planning": [], "map_state": []}
    for _ in range(5):
        for name, function in (("layout", geography.layout),
                               ("coverage", geography.coverage),
                               ("planning", geography.planning),
                               ("map_state", geography.map_state)):
            started = time.perf_counter()
            function(cid)
            timings[name].append(time.perf_counter() - started)
    report["performance"] = {
        name: {"average_seconds": round(sum(values) / len(values), 4),
               "max_seconds": round(max(values), 4)}
        for name, values in timings.items()
    }
    tracemalloc.start()
    geography.map_state(cid)
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report["memory"]["map_state_peak_kb"] = round(peak / 1024.0, 1)
    report["memory"]["provinces"] = len(geography.provinces(cid))
    report["memory"]["relations"] = len(geography.relations(cid))
    report["memory"]["sightings"] = len(geography.sightings(cid))
    report["memory"]["coverage_percent"] = geography.coverage(cid)["percent"]

    # Real individual Army Information panels, when the user has captured any.
    detail_images = sorted(DETAIL_DIR.glob("*")) if DETAIL_DIR.exists() else []
    detail_images = [path for path in detail_images
                     if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".webp")]
    detail_results = []
    for path in detail_images:
        try:
            parsed, info = army_detail.scan_panel_image(str(path))
            detail_results.append({
                "image": path.name, "kind": info.get("kind"),
                "fields_present": len([key for key, value in parsed.items()
                                       if value not in (None, "", [], {})]),
                "unit_rows": len(parsed.get("unit_types") or []),
                "missing_fields": len(info.get("missing") or []),
                "uncertain_fields": len(info.get("uncertain_fields") or []),
                "status": info.get("status"),
            })
        except Exception as exc:              # noqa: BLE001
            detail_results.append({"image": path.name, "error": str(exc)})
    report["detail"] = {
        "real_individual_detail_panels_found": len(detail_images),
        "results": detail_results,
        "note": ("Guided Army Collection is preserved. Put real individual Army Information "
                 "screenshots in tests/fixtures/real_army_detail/ to evaluate the detail parser."),
    }
    return report


def main() -> int:
    report = evaluate()
    print("PERSISTENT STRATEGIC MAP EVALUATION (local CPU OCR, SQLite, no model)")
    print("\nREAL MAP CAPTURES")
    for item in report["captures"]:
        print(f"  {item['capture']}: {item['labels']} labels, {item['counters']} counters, "
              f"map read {item['map_read_seconds']} s, observe {item['observe_seconds']} s, "
              f"repeat {item['repeat_observe_seconds']} s, peak {item['peak_memory_kb']} KB")
        print(f"    first: {item['first']}")
        print(f"    repeat: {item['repeat']}")
    print("\nDUPLICATE DETECTION")
    for key, value in report["duplicate_detection"].items():
        print(f"  {key}: {value}")
    print("\nGEOGRAPHIC MATCHING ACROSS PAN AND ZOOM")
    for key, value in report["geographic_accuracy"].items():
        print(f"  {key}: {value}")
    print("\nPROCESSING PERFORMANCE (5 runs)")
    for key, value in report["performance"].items():
        print(f"  {key}: average {value['average_seconds']} s, max {value['max_seconds']} s")
    print("\nMEMORY AND STORED KNOWLEDGE")
    for key, value in report["memory"].items():
        print(f"  {key}: {value}")
    print("\nREAL INDIVIDUAL ARMY INFORMATION PANELS")
    print(f"  found: {report['detail']['real_individual_detail_panels_found']}")
    for item in report["detail"]["results"]:
        print(f"  {item}")
    print(f"  note: {report['detail']['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
