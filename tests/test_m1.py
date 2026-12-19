"""M1 validation checks: test-case evidence store, scoring and UI wiring.

OCR is replaced with fixed results, so no Tesseract run and no Ollama call is
needed. The real parser, classifier and comparison code still run.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = Path(tempfile.mkdtemp(prefix="lwc_m1_data_"))
EVIDENCE = Path(tempfile.mkdtemp(prefix="lwc_m1_env_"))
os.environ["LWC_DATA_DIR"] = str(DATA)
os.environ["LWC_EVIDENCE_DIR"] = str(EVIDENCE)

from PIL import Image  # noqa: E402

from lwc import evidence, m1score, reports  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def make_image(path: Path, colour=(40, 60, 80)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 200), colour).save(path)
    return str(path)


def pump(window, seconds: float = 0.5):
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


def test_evidence_store():
    root = Path(tempfile.mkdtemp(prefix="lwc_m1_store_")) / "m1"
    source = Path(tempfile.mkdtemp(prefix="lwc_m1_src_"))
    first = make_image(source / "province_admin.png", (10, 120, 200))
    second = make_image(source / "espionage.png", (200, 120, 10))
    original_bytes = Path(first).read_bytes()
    records = [
        {"category": "domestic", "kind": "province", "subject": "Springfield",
         "attribute": "morale", "value": "63%", "confidence": 0.8, "source": first},
        {"category": "domestic", "kind": "production", "subject": "Springfield",
         "attribute": "per hour", "value": "4,308, 430", "confidence": 0.7},
    ]

    result = evidence.save_test_case(first, "province_admin", records, confirmed=False,
                                     evidence_dir_override=root, source="recording frame 3")
    case = result["case"]
    folder = Path(case["folder"])
    check("new case is created", result["created"] is True and result["duplicate"] is False)
    check("case folder and image exist", folder.is_dir() and (folder / "screen.png").exists(),
          str(folder))
    check("expected.json written", (folder / "expected.json").exists())
    check("original screenshot is preserved byte for byte",
          Path(first).read_bytes() == original_bytes
          and (folder / "screen.png").read_bytes() == original_bytes)
    check("original file stays in place", Path(first).exists())
    check("draft is unverified", case["status"] == "draft" and case["confirmed"] is False
          and case["confirmed_at"] is None, str(case["status"]))
    check("draft records are marked unverified",
          all(record["verified"] is False for record in case["records"]), str(case["records"]))
    check("hash is stored", case["sha256"] == evidence.file_sha256(first), case.get("sha256", ""))

    again = evidence.save_test_case(first, "province_admin", records, confirmed=True,
                                    evidence_dir_override=root)
    check("same image never makes a second case",
          again["duplicate"] is True and again["created"] is False
          and len(evidence.list_cases(root)) == 1, str(len(evidence.list_cases(root))))
    check("duplicate without update keeps the draft",
          evidence.list_cases(root)[0]["status"] == "draft",
          evidence.list_cases(root)[0]["status"])

    confirmed = evidence.update_case(case["case_id"], [
        {"kind": "province", "subject": "Springfield", "attribute": "morale", "value": "64%"},
    ], confirmed=True, evidence_dir_override=root)
    saved = confirmed["case"]
    check("confirmed case is marked as ground truth",
          saved["status"] == "confirmed" and saved["confirmed"] is True
          and saved["confirmed_at"] is not None, str(saved["status"]))
    check("confirmed records are verified and corrected",
          len(saved["records"]) == 1 and saved["records"][0]["verified"] is True
          and saved["records"][0]["value"] == "64%", str(saved["records"]))

    replaced = evidence.save_test_case(first, "province_admin", records, confirmed=False,
                                       evidence_dir_override=root, allow_update=True)
    check("update replaces in place without a duplicate",
          replaced["updated"] is True and replaced["duplicate"] is True
          and len(evidence.list_cases(root)) == 1, str(replaced.get("updated")))
    check("an update back to draft is unverified again",
          replaced["case"]["status"] == "draft"
          and all(record["verified"] is False for record in replaced["case"]["records"])
          and replaced["case"]["confirmed_at"] is None, str(replaced["case"]))

    other = evidence.save_test_case(second, "espionage", records, confirmed=False,
                                    evidence_dir_override=root)
    check("a different image makes a second case",
          other["created"] is True and len(evidence.list_cases(root)) == 2,
          str(len(evidence.list_cases(root))))
    check("find by hash returns the stored case",
          (evidence.find_by_hash(first, root) or {}).get("case_id") == case["case_id"])
    try:
        evidence.update_case("../escape", [], evidence_dir_override=root)
        blocked = False
    except ValueError:
        blocked = True
    check("path escape in case id is rejected", blocked)

    old_env = os.environ.get("LWC_EVIDENCE_DIR")
    os.environ["LWC_EVIDENCE_DIR"] = str(root)
    try:
        check("evidence folder can be overridden for tests",
              evidence.evidence_dir().resolve() == root.resolve(),
              str(evidence.evidence_dir()))
    finally:
        if old_env is None:
            os.environ.pop("LWC_EVIDENCE_DIR", None)
        else:
            os.environ["LWC_EVIDENCE_DIR"] = old_env


def test_multi_image_case_preserves_sources_and_times():
    from datetime import datetime, timezone

    root = Path(tempfile.mkdtemp(prefix="lwc_m1_multi_")) / "m1"
    src = Path(tempfile.mkdtemp(prefix="lwc_m1_multi_src_"))
    one = Path(make_image(src / "first.png", (1, 2, 3)))
    two = Path(make_image(src / "second.png", (4, 5, 6)))
    older = 1765000000
    newer = older + 3725
    os.utime(one, (older, older))
    os.utime(two, (newer, newer))
    original = (one.read_bytes(), two.read_bytes())
    records = [{"kind": "province", "subject": "Springfield", "attribute": "morale",
                "value": "63%"}]
    result = evidence.save_test_case(
        images=[{"path": str(one), "frame": 2}, {"path": str(two), "frame": 9}],
        screen="province_admin", records=records, confirmed=False,
        evidence_dir_override=root, source="recording")
    case = result["case"]
    folder = Path(case["folder"])
    check("multi-image case folder sits under the screen type",
          folder.parent.name == "province_admin", folder.parent.name)
    check("all images are copied unchanged",
          [(folder / name).read_bytes() for name in case.get("images", [])] == list(original),
          str(case.get("images")))
    check("originals stay in place", one.exists() and two.exists())
    frames = case.get("frames") or []
    check("each frame keeps its source name and frame number",
          len(frames) == 2 and frames[0]["source_name"] == "first.png"
          and frames[1]["source_name"] == "second.png"
          and [frame.get("frame") for frame in frames] == [2, 9], str(frames))
    expected_old = datetime.fromtimestamp(older, timezone.utc).replace(microsecond=0).isoformat()
    check("capture time comes from the source file",
          frames and frames[0]["captured_at"] == expected_old
          and frames[1]["captured_at"] != frames[0]["captured_at"], str(frames[:1]))
    check("copied files keep the original modified time",
          int((folder / "screen-1.png").stat().st_mtime) == older
          and int((folder / "screen-2.png").stat().st_mtime) == newer,
          str((folder / "screen-1.png").stat().st_mtime))
    check("draft multi case is unverified",
          case["status"] == "draft" and case["confirmed"] is False
          and all(not record["verified"] for record in case["records"]))
    duplicate = evidence.find_duplicate_for_images([str(one), str(two)], root)
    check("same image set is found as a duplicate",
          duplicate is not None and duplicate["case_id"] == case["case_id"],
          str(duplicate and duplicate.get("case_id")))
    check("single-image lookup does not match a multi-image case",
          evidence.find_by_hash(str(one), root) is None)
    same = evidence.save_test_case(images=[str(one), str(two)], screen="province_admin",
                                   records=[], confirmed=True, evidence_dir_override=root)
    check("duplicate image set creates no second case",
          same["duplicate"] is True and len(evidence.list_cases(root)) == 1,
          str(len(evidence.list_cases(root))))
    updated = evidence.save_test_case(
        images=[{"path": str(one)}, {"path": str(two)}], screen="province_admin",
        records=records, confirmed=True, evidence_dir_override=root, allow_update=True)
    check("multi-image update confirms in place",
          updated["case"]["status"] == "confirmed" and updated["case"]["confirmed"] is True
          and len(evidence.list_cases(root)) == 1
          and updated["case"]["frames"][0]["source_name"] == "first.png",
          str(updated["case"]["status"]))


PROVINCE_TEXT = """Province Administration
Springfield 63% +4,308 +430
Chicago 79% +4,601 +501
Rockford 65% +4,950 +430
"""

PA_TEXT_ONE = """Province Administration
Springfield 63% +4,308 +430
Chicago 79% +4,601 +501
Albany 55% +1,000 +100
"""

PA_TEXT_TWO = """Province Administration
Denver 40% +1,500 +150
Columbus 65% +2,000 +200
Austin 70% +2,500 +250
"""

PA_TEXT_TWO_WRONG = """Province Administration
Denver 41% +1,500 +150
Columbus 65% +2,000 +200
Austin 70% +2,500 +250
"""

ESPIONAGE_ONE = """Espionage
12.03.2026
South Quebec
Dartmouth
Building level 1
Morale decreased by 10
"""

ESPIONAGE_TWO = """South Quebec
Dartmouth
Building level 1
Morale decreased by 10
13.03.2026
South Quebec
Sherbrooke
Building levels 1, 3 and 1
4,399 units of metal destroyed
"""


def test_scoring_deterministic():
    from lwc import collect

    root = Path(tempfile.mkdtemp(prefix="lwc_m1_score_")) / "m1"
    source = Path(tempfile.mkdtemp(prefix="lwc_m1_score_src_"))
    img_confirmed = make_image(source / "confirmed.png", (20, 90, 40))
    img_draft = make_image(source / "draft.png", (90, 20, 40))
    expected_records = [
        {"kind": "province", "subject": "Springfield", "attribute": "morale", "value": "63%"},
        {"kind": "production", "subject": "Springfield", "attribute": "per hour",
         "value": "4,308, 430"},
        {"kind": "province", "subject": "Chicago", "attribute": "morale", "value": "79%"},
        {"kind": "production", "subject": "Chicago", "attribute": "per hour",
         "value": "4,500, 500"},
        {"kind": "province", "subject": "Des Moines", "attribute": "morale", "value": "40%"},
        {"kind": "province", "subject": "Rockfort", "attribute": "morale", "value": "65%"},
    ]
    confirmed = evidence.save_test_case(img_confirmed, "province_admin", expected_records,
                                        confirmed=True, evidence_dir_override=root,
                                        source="test fixture")["case"]
    evidence.save_test_case(img_draft, "province_admin", expected_records,
                            confirmed=False, evidence_dir_override=root)["case"]

    calls = {"n": 0}
    original = collect.read_screen

    def fake_read_screen(path, tesseract_cmd="tesseract"):
        calls["n"] += 1
        return {"path": str(path), "screen": "province_admin",
                "label": "Province Administration", "confidence": 0.9,
                "text": PROVINCE_TEXT, "records": [], "seconds": 0.25, "error": None}

    collect.read_screen = fake_read_screen
    try:
        report = m1score.score_cases(root)
    finally:
        collect.read_screen = original

    overall = report["overall"]
    result = report["cases"][0] if report["cases"] else {}
    check("only the confirmed case is read", calls["n"] == 1, str(calls["n"]))
    check("draft cases are skipped", report["cases_scored"] == 1
          and report["cases_skipped_drafts"] == 1, str(report["cases_scored"]))
    check("deterministic run does not use AI", report["use_ai"] is False
          and result.get("ai_used") is False)
    check("expected field count matches", result.get("expected") == 6, str(result.get("expected")))
    check("correct fields counted", result.get("correct") == 3, str(result.get("correct")))
    check("missed fields counted", result.get("missed_count") == 2,
          str(result.get("missed_count")))
    check("wrong value counted", result.get("wrong_count") == 1, str(result.get("wrong_count")))
    check("invented value counted", result.get("invented_count") == 1,
          str(result.get("invented_count")))
    check("name error detected", result.get("name_error_count") == 1
          and any(item.get("name_error") for item in result.get("missed", [])),
          str(result.get("missed")))
    check("recall is correct / expected", abs((result.get("recall") or 0) - 0.5) < 1e-9,
          str(result.get("recall")))
    check("precision includes wrong and invented claims",
          result.get("precision") is not None and abs(result["precision"] - 0.6) < 1e-9,
          str(result.get("precision")))
    check("classification is scored", result.get("screen_correct") is True
          and overall["classification_correct"] == 1, str(result.get("screen_actual")))
    check("processing time is recorded", result.get("seconds") == 0.25,
          str(result.get("seconds")))
    check("overall totals add up", overall["fields_correct"] == 3
          and overall["fields_expected"] == 6 and overall["invented"] == 1
          and overall["missed"] == 2 and overall["wrong_value"] == 1,
          str(overall))
    check("errors are attributed to the screen type",
          report["by_screen"].get("province_admin", {}).get("errors") == 4
          and report["worst_screens"] and report["worst_screens"][0]["screen"] == "province_admin",
          str(report["worst_screens"]))
    check("draft id listed as skipped", confirmed["case_id"] not in report["draft_case_ids"]
          and len(report["draft_case_ids"]) == 1, str(report["draft_case_ids"]))

    paths = m1score.write_report(report, root)
    check("markdown report written", Path(paths["md"]).exists(), paths["md"])
    check("json report written", Path(paths["json"]).exists(), paths["json"])
    markdown = Path(paths["md"]).read_text(encoding="utf-8")
    check("report names the screen type", "province_admin" in markdown)
    check("report lists each error kind", "MISSED (name error)" in markdown
          and "WRONG VALUE" in markdown and "INVENTED" in markdown, markdown[:400])
    check("report names the worst screen type", "Screen types with the most errors" in markdown)
    saved_json = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    check("json report has case detail", saved_json["cases_scored"] == 1
          and saved_json["cases"][0]["case_id"] == confirmed["case_id"])


def test_scoring_espionage_frames_and_confusion():
    from lwc import collect

    root = Path(tempfile.mkdtemp(prefix="lwc_m1_esp_")) / "m1"
    src = Path(tempfile.mkdtemp(prefix="lwc_m1_esp_src_"))
    esp_one = make_image(src / "esp-1.png", (10, 10, 10))
    esp_two = make_image(src / "esp-2.png", (20, 20, 20))
    merged = reports.reconstruct_espionage([ESPIONAGE_ONE, ESPIONAGE_TWO])
    recs = reports.report_records(merged, source="fixture")
    expected = [{"kind": rec["kind"], "subject": rec["subject"],
                 "attribute": rec["attribute"], "value": rec["value"]} for rec in recs]
    saved = evidence.save_test_case(
        images=[{"path": esp_one, "frame": 4}, {"path": esp_two, "frame": 7}],
        screen="espionage", records=expected, confirmed=True, evidence_dir_override=root,
        source="recording test")["case"]
    esp_folder = Path(saved["folder"])
    check("multi-frame case saved without manual JSON",
          len(saved.get("images") or []) == 2 and saved.get("sha256"), str(saved.get("images")))
    check("multi-frame case keeps each frame number",
          [frame.get("frame") for frame in saved.get("frames", [])] == [4, 7],
          str(saved.get("frames")))

    map_folder = root / "cases" / "20261216-map-test"
    map_folder.mkdir(parents=True)
    make_image(map_folder / "screen.png", (30, 90, 30))
    make_image(map_folder / "ignored.png", (40, 90, 40))
    map_case = {
        "schema_version": 1, "case_id": map_folder.name, "screen": "strategic_map",
        "status": "confirmed", "confirmed": True, "confirmed_at": "2026-12-16T10:00:00+00:00",
        "image": "screen.png",
        "records": [{"kind": "province", "subject": "Cleveland", "attribute": "seen",
                     "value": "63%", "verified": True}],
    }
    (map_folder / "expected.json").write_text(json.dumps(map_case), encoding="utf-8")

    original = collect.read_screen

    def fake_read_screen(path, tesseract_cmd="tesseract"):
        name = Path(path).name
        if "espionage" in Path(path).parent.name:
            text = ESPIONAGE_ONE if name.endswith("1.png") else ESPIONAGE_TWO
            return {"path": str(path), "screen": "espionage", "label": "Espionage Reports",
                    "confidence": 0.9, "text": text, "records": [], "seconds": 0.1,
                    "error": None}
        return {"path": str(path), "screen": "unknown", "label": "Unknown screen",
                "confidence": 0.1, "text": "", "records": [], "seconds": 0.1, "error": None}

    collect.read_screen = fake_read_screen
    try:
        report = m1score.score_cases(root)
    finally:
        collect.read_screen = original

    by_id = {case["case_id"]: case for case in report["cases"]}
    esp_result = by_id.get(esp_folder.name, {})
    map_result = by_id.get(map_folder.name, {})
    check("multi-frame espionage case is scored", esp_result.get("status") == "scored",
          str(esp_result.get("status", esp_result)))
    check("all merged espionage records match", bool(expected)
          and esp_result.get("correct") == len(expected)
          and esp_result.get("missed_count") == 0 and esp_result.get("invented_count") == 0,
          str({k: esp_result.get(k) for k in ("correct", "expected", "missed_count",
                                              "invented_count")}))
    check("classification mismatch is recorded", map_result.get("screen_correct") is False
          and report["confusions"] and report["confusions"][0]["expected"] == "strategic_map"
          and report["confusions"][0]["actual"] == "unknown", str(report["confusions"]))
    check("missed field counted on the misclassified case",
          map_result.get("missed_count") == 1 and map_result.get("recall") == 0.0,
          str({k: map_result.get(k) for k in ("missed_count", "recall")}))
    check("classification accuracy is 1 of 2",
          report["overall"]["classification_correct"] == 1
          and report["overall"]["classification_total"] == 2,
          str(report["overall"]["classification_correct"]))
    check("worst screen list names the map case",
          report["worst_screens"][0]["screen"] == "strategic_map",
          str(report["worst_screens"]))
    check("no confirmed cases path is still reported",
          m1score.score_cases(Path(tempfile.mkdtemp(prefix="lwc_m1_empty_")))["cases_scored"] == 0)


def test_score_cli():
    from lwc import collect

    script = ROOT / "scripts" / "m1_score.py"
    spec = importlib.util.spec_from_file_location("lwc_m1_score_cli", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    root = Path(tempfile.mkdtemp(prefix="lwc_m1_cli_")) / "m1"
    source = Path(tempfile.mkdtemp(prefix="lwc_m1_cli_src_"))
    img = make_image(source / "province.png", (70, 70, 70))
    evidence.save_test_case(img, "province_admin", [
        {"kind": "province", "subject": "Springfield", "attribute": "morale", "value": "63%"},
        {"kind": "production", "subject": "Springfield", "attribute": "per hour",
         "value": "4,308, 430"},
        {"kind": "province", "subject": "Chicago", "attribute": "morale", "value": "79%"},
        {"kind": "production", "subject": "Chicago", "attribute": "per hour",
         "value": "4,601, 501"},
        {"kind": "province", "subject": "Rockford", "attribute": "morale", "value": "65%"},
        {"kind": "production", "subject": "Rockford", "attribute": "per hour",
         "value": "4,950, 430"},
    ], confirmed=True, evidence_dir_override=root)

    original = collect.read_screen

    def fake_read_screen(path, tesseract_cmd="tesseract"):
        return {"path": str(path), "screen": "province_admin",
                "label": "Province Administration", "confidence": 0.9,
                "text": PROVINCE_TEXT,
                "records": [], "seconds": 0.05, "error": None}

    collect.read_screen = fake_read_screen
    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output):
            code = cli.main(["--evidence", str(root)])
    finally:
        collect.read_screen = original
    text = output.getvalue()
    check("cli exits 0 with confirmed cases", code == 0, str(code))
    check("cli prints the summary and report path", "Fields correct: 6 of 6" in text
          and "Report:" in text, text[:300])
    check("cli report says no AI was used", "no AI" in text, text[:200])
    check("cli wrote report files under evidence/reports",
          len(list((root / "reports").glob("*-score.md"))) == 1
          and len(list((root / "reports").glob("*-score.json"))) == 1,
          str(list((root / "reports").glob("*"))))

    empty_root = Path(tempfile.mkdtemp(prefix="lwc_m1_cli_empty_")) / "m1"
    img2 = make_image(source / "draft.png", (80, 80, 80))
    evidence.save_test_case(img2, "province_admin", [], confirmed=False,
                            evidence_dir_override=empty_root)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli.main(["--evidence", str(empty_root)])
    check("cli returns 2 when only drafts exist", code == 2, str(code))
    check("cli says no confirmed cases", "No confirmed test cases" in output.getvalue(),
          output.getvalue()[:200])


def test_ui_save_and_report():
    from lwc import collect as collect_module
    from lwc import intel
    from lwc.ui import intel_center as ic_module

    data = Path(tempfile.mkdtemp(prefix="lwc_m1_ui_data_"))
    evid = Path(tempfile.mkdtemp(prefix="lwc_m1_ui_ev_"))
    os.environ["LWC_DATA_DIR"] = str(data)
    os.environ["LWC_EVIDENCE_DIR"] = str(evid)

    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    pump(app, 0.8)
    center = app.intel_center
    button_texts = find_button_texts(center)
    check("M1 report button exists in the toolbar",
          "M1 accuracy report" in button_texts, str(button_texts))
    check("save and group buttons exist in the review panel",
          "Save as test case" in button_texts and "Group selected" in button_texts,
          str(button_texts))
    image = make_image(data / "pending.png", (11, 22, 33))
    records = [{
        "category": "domestic", "kind": "province", "subject": "Springfield",
        "attribute": "morale", "value": "63%", "confidence": 0.8,
        "evidence_class": "observed", "source": image, "screen": "province_admin",
    }]
    item = {"path": image, "screen": "province_admin", "label": "Province Administration",
            "confidence": 0.9, "records": records, "status": "pending", "session": "rec",
            "frame": 3, "text": "Province Administration\nSpringfield 63% +4,308"}
    center.pending.append(item)
    center._render_pending()
    center.pending_tree.selection_set("0")
    center._select_pending()
    pump(app, 0.2)

    answers = [False]
    original_dialog = ic_module.messagebox.askyesnocancel
    ic_module.messagebox.askyesnocancel = lambda *args, **kwargs: answers.pop(0)
    try:
        center.save_test_case()
        cases = evidence.list_cases(evid)
        check("save button stores a draft", len(cases) == 1 and cases[0]["status"] == "draft"
              and cases[0]["confirmed"] is False, str(cases[:1]))
        check("saved draft is unverified", cases and all(not record["verified"]
                                                         for record in cases[0]["records"]))
        check("saving a test case leaves the campaign database alone",
              intel.records(app.campaign_id, limit=10) == [],
              str(intel.records(app.campaign_id, limit=10)))
        check("original screenshot stays in place", Path(image).exists())
        check("pending item shows the draft state",
              item.get("test_case", {}).get("status") == "draft", str(item.get("test_case")))

        item["records"][0]["value"] = "64%"
        answers.append(True)
        center.save_test_case()
        cases = evidence.list_cases(evid)
        check("confirming updates the same case without duplicates",
              len(cases) == 1 and cases[0]["status"] == "confirmed"
              and cases[0]["confirmed"] is True, str(len(cases)))
        check("correction becomes confirmed ground truth",
              cases[0]["records"][0]["value"] == "64%"
              and cases[0]["records"][0]["verified"] is True, str(cases[0]["records"]))
        check("pending list shows the confirmed state",
              item.get("test_case", {}).get("status") == "confirmed",
              str(item.get("test_case")))
        check("confirming a test case still leaves the campaign database alone",
              intel.records(app.campaign_id, limit=10) == [])

        original_read = collect_module.read_screen

        def fake_read_screen(path, tesseract_cmd="tesseract"):
            return {"path": str(path), "screen": "province_admin",
                    "label": "Province Administration", "confidence": 0.9,
                    "text": "Province Administration\nSpringfield 64% +4,308\n",
                    "records": [], "seconds": 0.05, "error": None}

        collect_module.read_screen = fake_read_screen
        try:
            center.generate_m1_report()
            deadline = time.time() + 6
            while time.time() < deadline and (
                    center._m1_busy or not list((evid / "reports").glob("*-score.md"))):
                pump(app, 0.1)
            pump(app, 0.4)
            report_files = list((evid / "reports").glob("*-score.md"))
            check("report button writes a markdown report", len(report_files) == 1,
                  str(report_files))
            dialogs = [child for child in center.winfo_children()
                       if isinstance(child, tk.Toplevel)]
            check("report window opens in the app", len(dialogs) >= 1, str(dialogs))
            for dialog in dialogs:
                dialog.destroy()
            markdown = report_files[0].read_text(encoding="utf-8") if report_files else ""
            check("report from the button includes the score", "province_admin" in markdown
                  and "Fields correct" in markdown, markdown[:200])
        finally:
            collect_module.read_screen = original_read
    finally:
        ic_module.messagebox.askyesnocancel = original_dialog
    app._on_close()


def test_pending_grouping_and_report_end_to_end():
    from lwc import collect as collect_module
    from lwc import intel
    from lwc.ui import intel_center as ic_module

    data = Path(tempfile.mkdtemp(prefix="lwc_m1_grp_data_"))
    evid = Path(tempfile.mkdtemp(prefix="lwc_m1_grp_ev_"))
    src = Path(tempfile.mkdtemp(prefix="lwc_m1_grp_src_"))
    os.environ["LWC_DATA_DIR"] = str(data)
    os.environ["LWC_EVIDENCE_DIR"] = str(evid)
    pa1 = make_image(src / "pa1.png", (10, 20, 30))
    pa2 = make_image(src / "pa2.png", (40, 50, 60))
    duplicate_path = src / "pa1-copy.png"
    duplicate_path.write_bytes(Path(pa1).read_bytes())
    os.utime(pa1, (1765000100, 1765000100))
    os.utime(pa2, (1765000200, 1765000200))
    esp1 = make_image(src / "esp1.png", (70, 10, 10))
    esp2 = make_image(src / "esp2.png", (10, 70, 10))

    original_read = collect_module.read_screen

    def fake_read_screen(path, tesseract_cmd="tesseract"):
        name = Path(path).name
        parent = Path(path).parent.name
        is_first = name in ("pa1.png", "screen-1.png")
        if "espionage" in parent or name.startswith("esp"):
            text = ESPIONAGE_ONE if is_first else ESPIONAGE_TWO
            screen, label = "espionage", "Espionage Reports"
        else:
            if is_first:
                text = PA_TEXT_ONE
            elif name in ("pa2.png", "screen.png"):
                text = PA_TEXT_TWO
            else:
                text = PA_TEXT_TWO_WRONG
            screen, label = "province_admin", "Province Administration"
        return {"path": str(path), "screen": screen, "label": label, "confidence": 0.9,
                "text": text, "records": [], "seconds": 0.05, "error": None}

    answers = [True]
    original_dialog = ic_module.messagebox.askyesnocancel
    ic_module.messagebox.askyesnocancel = lambda *args, **kwargs: answers.pop(0)
    collect_module.read_screen = fake_read_screen
    app = None
    try:
        from lwc.ui.app import CabinetApp
        app = CabinetApp()
        app.withdraw()
        pump(app, 0.8)
        center = app.intel_center
        paths = [pa1, str(duplicate_path), pa2, esp1, esp2]
        frames = [{"path": path, "index": index + 1, "hash": 0}
                  for index, path in enumerate(paths)]
        center._start_processing(frames, "rec-group", {})
        deadline = time.time() + 8
        while time.time() < deadline and (center.processing or not center.pending):
            pump(app, 0.1)
        pump(app, 0.3)
        screens = [item.get("screen") for item in center.pending]
        check("related screens become two review items",
              len(center.pending) == 2 and set(screens) == {"province_admin", "espionage"},
              str(screens))
        prov = next((item for item in center.pending
                     if item.get("screen") == "province_admin"), {})
        esp = next((item for item in center.pending if item.get("screen") == "espionage"), {})
        sources = prov.get("source_paths") or []
        check("duplicate capture is skipped",
              len(sources) == 2 and all("copy" not in Path(entry["path"]).name
                                        for entry in sources), str(sources))
        check("province frames auto-group with merged records",
              prov.get("grouped") is True and prov.get("group_size") == 2
              and len(prov.get("records") or []) == 12,
              str((prov.get("group_size"), len(prov.get("records") or []))))
        check("espionage frames keep all source images",
              len(esp.get("source_paths") or []) == 2 and esp.get("grouped") is True,
              str(esp.get("source_paths")))
        check("grouping does not approve anything into the campaign",
              intel.records(app.campaign_id, limit=20) == [],
              str(intel.records(app.campaign_id, limit=20)))

        index = center.pending.index(prov)
        center.pending_tree.selection_set(str(index))
        center._select_pending()
        pump(app, 0.2)
        center.save_test_case()
        pump(app, 0.2)
        cases = evidence.list_cases(evid)
        case = cases[0] if cases else {}
        check("grouped item saves as one confirmed case",
              len(cases) == 1 and case.get("status") == "confirmed"
              and len(case.get("images") or []) == 2, str(len(cases)))
        frames_saved = case.get("frames") or []
        check("saved grouped case keeps both image times and names",
              len({frame.get("captured_at") for frame in frames_saved}) == 2
              and [frame.get("source_name") for frame in frames_saved] == ["pa1.png", "pa2.png"],
              str(frames_saved))
        check("saved grouped case is filed under its screen type",
              Path(case.get("folder", "")).parent.name == "province_admin",
              case.get("folder", ""))
        check("confirmed grouped records are marked verified",
              len(case.get("records") or []) == 12
              and all(record.get("verified") for record in case.get("records") or []))
        check("saving the grouped case leaves the campaign database alone",
              intel.records(app.campaign_id, limit=20) == [])

        map_one = make_image(src / "map1.png", (70, 80, 90))
        map_two = make_image(src / "map2.png", (90, 80, 70))
        rec_a = {"kind": "province", "subject": "Cleveland", "attribute": "seen",
                 "value": "63%"}
        rec_b = {"kind": "province", "subject": "Pittsburgh", "attribute": "seen",
                 "value": "58%"}
        item_one = {"path": map_one, "screen": "strategic_map", "label": "Strategic Map",
                    "confidence": 0.5, "records": [dict(rec_a), dict(rec_b)],
                    "status": "pending", "frame": 1, "session": "s", "text": ""}
        item_two = {"path": map_two, "screen": "strategic_map", "label": "Strategic Map",
                    "confidence": 0.5, "records": [dict(rec_b), {
                        "kind": "province", "subject": "Erie", "attribute": "seen",
                        "value": "61%"}], "status": "pending", "frame": 2,
                    "session": "s", "text": ""}
        center.pending.extend([item_one, item_two])
        center._render_pending()
        before = len(center.pending)
        center.pending_tree.selection_set(str(before - 2), str(before - 1))
        center.group_selected()
        pump(app, 0.2)
        merged = center.selected_item or {}
        check("manual group makes one item from two selected screens",
              len(center.pending) == before - 1 and merged.get("group_size") == 2
              and len(merged.get("source_paths") or []) == 2,
              str((len(center.pending), merged.get("group_size"))))
        check("manual group merges records without duplicates",
              len(merged.get("records") or []) == 3,
              str([record.get("subject") for record in merged.get("records") or []]))
        check("manual group stays unconfirmed",
              merged.get("status") in ("pending", "needs AI") and "test_case" not in merged,
              str(merged.get("status")))

        center.generate_m1_report()
        deadline = time.time() + 8
        while time.time() < deadline and (
                center._m1_busy or not list((evid / "reports").glob("*-score.md"))):
            pump(app, 0.1)
        pump(app, 0.3)
        report_files = list((evid / "reports").glob("*-score.md"))
        check("report generated from grouped confirmed case", len(report_files) == 1,
              str(report_files))
        for child in center.winfo_children():
            if isinstance(child, tk.Toplevel):
                child.destroy()
        if report_files:
            json_files = list((evid / "reports").glob("*-score.json"))
            report_json = json.loads(json_files[0].read_text(encoding="utf-8")) if json_files else {}
            overall = report_json.get("overall", {})
            check("end-to-end scoring reads both grouped images",
                  report_json.get("cases_scored") == 1
                  and overall.get("fields_expected") == 12, str(overall))
            check("recognition error in the grouped case is identified",
                  overall.get("fields_correct") == 11 and overall.get("wrong_value") == 1
                  and overall.get("invented") == 0 and overall.get("missed") == 0,
                  str(overall))
            check("precision reflects the wrong value",
                  abs((overall.get("precision") or 0) - 11 / 12) < 1e-9,
                  str(overall.get("precision")))
            markdown = report_files[0].read_text(encoding="utf-8")
            check("report is readable and names the wrong value",
                  "WRONG VALUE" in markdown and "Denver" in markdown
                  and "province_admin" in markdown, markdown[:300])
            check("report says no AI was used", "no ai" in markdown.lower(), markdown[:200])
    finally:
        collect_module.read_screen = original_read
        ic_module.messagebox.askyesnocancel = original_dialog
        if app is not None:
            app._on_close()


def main() -> int:
    for test in (test_evidence_store, test_multi_image_case_preserves_sources_and_times,
                 test_scoring_deterministic,
                 test_scoring_espionage_frames_and_confusion, test_score_cli,
                 test_ui_save_and_report, test_pending_grouping_and_report_end_to_end):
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
