"""Score the saved M1 test cases against the current screen readers.

The default path is deterministic: OCR, the screen classifier and the text
parsers. It never contacts Ollama. The local vision model is used only when the
caller asks for it with use_ai=True.

Only cases marked as confirmed ground truth are scored. Draft cases are listed
as skipped. Values are compared as claims: (kind, subject, attribute) -> value.
"""
from __future__ import annotations

import difflib
import json
import re
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import collect, evidence, reports

NAME_SIMILARITY = 0.75


# --------------------------------------------------------------------- compare

def norm_text(text) -> str:
    value = str(text if text is not None else "").replace("\u00a0", " ").lower()
    return re.sub(r"\s+", " ", value).strip()


def norm_key(record: dict) -> tuple[str, str, str]:
    return (norm_text(record.get("kind")), norm_text(record.get("subject")),
            norm_text(record.get("attribute")))


def norm_value(value) -> tuple[str, ...]:
    """Compare values as a set of simple pieces.

    Case, spaces, the percent sign and thousands separators are ignored.
    "4,308, 430" and "4308; 430" become the same value.
    """
    text = norm_text(value).replace("%", " ")
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    parts = []
    for part in re.split(r"[;,/|]+", text):
        part = re.sub(r"\s+", " ", part).strip(" .:")
        if part:
            parts.append(part)
    return tuple(sorted(parts))


def compare_records(expected_records: list[dict], actual_records: list[dict]) -> dict:
    """Compare expected claims with claims returned by the readers."""
    expected = [record for record in (expected_records or []) if isinstance(record, dict)]
    actual = [record for record in (actual_records or []) if isinstance(record, dict)]
    used = [False] * len(actual)
    correct = 0

    # 1. Exact matches: same key and same value.
    unmatched_expected: list[dict] = []
    for exp in expected:
        key = norm_key(exp)
        value = norm_value(exp.get("value"))
        match = None
        for index, act in enumerate(actual):
            if not used[index] and norm_key(act) == key and norm_value(act.get("value")) == value:
                match = index
                break
        if match is not None:
            used[match] = True
            correct += 1
        else:
            unmatched_expected.append(exp)

    # 2. A key came back with another value -> wrong value.
    wrong: list[dict] = []
    pending_missed: list[dict] = []
    for exp in unmatched_expected:
        key = norm_key(exp)
        indexes = [i for i, act in enumerate(actual)
                   if not used[i] and norm_key(act) == key]
        if indexes:
            for i in indexes:
                used[i] = True
            wrong.append({"expected": exp, "actual": [actual[i] for i in indexes]})
        else:
            pending_missed.append(exp)

    # 3. Right value, wrong or cut name -> missed with a name-error note.
    missed: list[dict] = []
    name_errors: list[dict] = []
    for exp in pending_missed:
        ekey = norm_key(exp)
        evalue = norm_value(exp.get("value"))
        found = None
        for index, act in enumerate(actual):
            if used[index]:
                continue
            akey = norm_key(act)
            if akey[0] != ekey[0] or akey[2] != ekey[2]:
                continue
            if norm_value(act.get("value")) != evalue:
                continue
            ratio = difflib.SequenceMatcher(None, ekey[1], akey[1]).ratio()
            if ratio >= NAME_SIMILARITY:
                found = (index, act, round(ratio, 2))
                break
        if found:
            used[found[0]] = True
            name_errors.append({"expected": exp, "actual": found[1], "similarity": found[2]})
            item = dict(exp)
            item["name_error"] = True
            item["actual_subject"] = found[1].get("subject")
            missed.append(item)
        else:
            item = dict(exp)
            item["name_error"] = False
            missed.append(item)

    # 4. Everything else the reader returned is an invented claim.
    invented = [actual[i] for i in range(len(actual)) if not used[i]]

    return {
        "expected": len(expected),
        "correct": correct,
        "missed": missed,
        "wrong": wrong,
        "invented": invented,
        "name_errors": name_errors,
        "missed_count": len(missed),
        "wrong_count": len(wrong),
        "invented_count": len(invented),
        "name_error_count": len(name_errors),
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator else None


def _precision(correct: int, wrong: int, invented: int) -> float | None:
    total = correct + wrong + invented
    return (correct / total) if total else None


# ----------------------------------------------------------------- score a case

def _images_of(case: dict) -> list[str]:
    images = case.get("images") or [case.get("image")]
    return [str(name) for name in images if name]


def score_case(case: dict, use_ai: bool = False, tesseract_cmd: str = "tesseract",
               client=None, settings=None) -> dict:
    """Run the real readers on one confirmed case and compare the result."""
    folder = Path(case.get("folder") or ".")
    images = _images_of(case)
    if not images:
        raise ValueError("Case has no image")

    results: list[dict] = []
    total_seconds = 0.0
    texts: list[str] = []
    read_errors: list[str] = []
    actual_screen = "unknown"
    confidence = 0.0
    for index, name in enumerate(images):
        item = collect.read_screen(folder / name, tesseract_cmd)
        total_seconds += float(item.get("seconds") or 0.0)
        texts.append(item.get("text") or "")
        results.append(item)
        if item.get("error"):
            read_errors.append(str(item["error"]))
        if index == 0:
            actual_screen = item.get("screen") or "unknown"
            confidence = float(item.get("confidence") or 0.0)

    expected_screen = case.get("screen") or "unknown"
    item = results[0]
    item.setdefault("frame", 1)
    if len(results) > 1 and expected_screen == "espionage":
        merged = reports.reconstruct_espionage(texts)
        actual_records = collect.espionage_records(merged, source=str(folder / images[0]))
    elif len(results) > 1:
        combined: list[dict] = []
        seen: set[tuple] = set()
        for frame_item in results:
            frame_item.setdefault("frame", 1)
            for record in collect.records_from(frame_item):
                key = (record.get("kind"), record.get("subject"), record.get("attribute"),
                       record.get("value"))
                if key in seen:
                    continue
                seen.add(key)
                combined.append(record)
        actual_records = combined
    else:
        actual_records = collect.records_from(item)

    ai_used = False
    ai_error = None
    if use_ai:
        ai_used = True
        try:
            from .config import Settings
            from .ollama import Ollama
            settings = settings or Settings.load()
            client = client or Ollama(settings.ollama_url)
            result = collect.vision_records(
                item, client, settings.vision_model,
                num_ctx=settings.vision_num_ctx, keep_loaded=settings.keep_model_loaded,
                image_width=settings.vision_image_width)
            actual_records = list(actual_records) + list(result.get("records") or [])
            ai_error = result.get("error")
        except Exception as exc:                 # noqa: BLE001 - reported, not hidden
            ai_error = f"{type(exc).__name__}: {exc}"

    comparison = compare_records(case.get("records") or [], actual_records)
    precision = _precision(comparison["correct"], comparison["wrong_count"],
                           comparison["invented_count"])
    return {
        "case_id": case.get("case_id", folder.name),
        "images": len(images),
        "screen_expected": expected_screen,
        "screen_actual": actual_screen,
        "screen_correct": actual_screen == expected_screen,
        "screen_confidence": confidence,
        "expected": comparison["expected"],
        "correct": comparison["correct"],
        "missed": comparison["missed"],
        "wrong": comparison["wrong"],
        "invented": comparison["invented"],
        "name_errors": comparison["name_errors"],
        "missed_count": comparison["missed_count"],
        "wrong_count": comparison["wrong_count"],
        "invented_count": comparison["invented_count"],
        "name_error_count": comparison["name_error_count"],
        "recall": _ratio(comparison["correct"], comparison["expected"]),
        "precision": precision,
        "seconds": round(total_seconds, 2),
        "ai_used": ai_used,
        "ai_error": ai_error,
        "read_errors": read_errors,
        "status": "scored",
    }


def _failed_case(case: dict, exc: Exception) -> dict:
    records = [record for record in (case.get("records") or []) if isinstance(record, dict)]
    return {
        "case_id": case.get("case_id", ""),
        "images": len(_images_of(case)),
        "screen_expected": case.get("screen") or "unknown",
        "screen_actual": "error",
        "screen_correct": False,
        "screen_confidence": 0.0,
        "expected": len(records),
        "correct": 0,
        "missed": [dict(record, name_error=False) for record in records],
        "wrong": [],
        "invented": [],
        "name_errors": [],
        "missed_count": len(records),
        "wrong_count": 0,
        "invented_count": 0,
        "name_error_count": 0,
        "recall": 0.0 if records else None,
        "precision": None,
        "seconds": 0.0,
        "ai_used": False,
        "ai_error": None,
        "read_errors": [f"{type(exc).__name__}: {exc}"],
        "status": "error",
        "error": f"{type(exc).__name__}: {exc}",
    }


# ----------------------------------------------------------------- aggregate

def _median(values: list[float]) -> float | None:
    values = [value for value in values if value is not None]
    return round(statistics.median(values), 2) if values else None


def _aggregate(results: list[dict], drafts: int, all_cases: int, root: Path,
               use_ai: bool, model: str | None) -> dict:
    fields_expected = sum(result["expected"] for result in results)
    fields_correct = sum(result["correct"] for result in results)
    missed = sum(result["missed_count"] for result in results)
    wrong = sum(result["wrong_count"] for result in results)
    invented = sum(result["invented_count"] for result in results)
    name_errors = sum(result["name_error_count"] for result in results)
    classified = sum(1 for result in results if result["screen_correct"])

    groups: dict[str, list[dict]] = defaultdict(list)
    for result in results:
        groups[result["screen_expected"]].append(result)

    by_screen: dict[str, dict] = {}
    for screen, items in groups.items():
        exp = sum(item["expected"] for item in items)
        cor = sum(item["correct"] for item in items)
        mis = sum(item["missed_count"] for item in items)
        wro = sum(item["wrong_count"] for item in items)
        inv = sum(item["invented_count"] for item in items)
        nam = sum(item["name_error_count"] for item in items)
        cls = sum(1 for item in items if item["screen_correct"])
        by_screen[screen] = {
            "cases": len(items),
            "classification_correct": cls,
            "classification_accuracy": _ratio(cls, len(items)),
            "fields_expected": exp,
            "fields_correct": cor,
            "missed": mis,
            "wrong_value": wro,
            "invented": inv,
            "name_errors": nam,
            "recall": _ratio(cor, exp),
            "precision": _precision(cor, wro, inv),
            "median_seconds": _median([item["seconds"] for item in items]),
            "errors": mis + wro + inv,
            "classification_errors": len(items) - cls,
        }

    worst = sorted(
        ({"screen": screen, **{key: data[key] for key in
                               ("cases", "fields_expected", "fields_correct", "missed",
                                "wrong_value", "invented", "name_errors", "recall",
                                "precision", "errors", "classification_errors")}}
         for screen, data in by_screen.items()),
        key=lambda row: (-(row["errors"] + row["classification_errors"]),
                         row["recall"] if row["recall"] is not None else 1.0, row["screen"]))

    confusions = [
        {"case_id": result["case_id"], "expected": result["screen_expected"],
         "actual": result["screen_actual"]}
        for result in results if not result["screen_correct"]
    ]

    overall = {
        "cases": len(results),
        "cases_total": all_cases,
        "cases_skipped_drafts": drafts,
        "cases_error": sum(1 for result in results if result["status"] == "error"),
        "fields_expected": fields_expected,
        "fields_correct": fields_correct,
        "missed": missed,
        "wrong_value": wrong,
        "invented": invented,
        "name_errors": name_errors,
        "recall": _ratio(fields_correct, fields_expected),
        "precision": _precision(fields_correct, wrong, invented),
        "classification_correct": classified,
        "classification_total": len(results),
        "classification_accuracy": _ratio(classified, len(results)),
        "median_seconds": _median([result["seconds"] for result in results]),
        "total_seconds": round(sum(result["seconds"] for result in results), 2),
    }
    return {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "evidence_dir": str(root),
        "use_ai": bool(use_ai),
        "ai_model": model if use_ai else None,
        "human_confirmed_only": True,
        "cases_total": all_cases,
        "cases_scored": len(results),
        "cases_skipped_drafts": drafts,
        "draft_case_ids": [],
        "overall": overall,
        "by_screen": by_screen,
        "worst_screens": worst,
        "confusions": confusions,
        "cases": results,
    }


def score_cases(evidence_dir_override: Path | str | None = None, use_ai: bool = False,
                tesseract_cmd: str = "tesseract", client=None,
                settings=None) -> dict:
    """Score every confirmed case. Draft cases are counted but never graded."""
    root = evidence.evidence_dir(evidence_dir_override)
    all_cases = evidence.list_cases(root)
    confirmed = [case for case in all_cases
                 if case.get("confirmed") is True and case.get("status") == evidence.CONFIRMED]
    drafts = [case for case in all_cases if case not in confirmed]
    results: list[dict] = []
    for case in confirmed:
        try:
            results.append(score_case(case, use_ai=use_ai, tesseract_cmd=tesseract_cmd,
                                      client=client, settings=settings))
        except Exception as exc:                 # noqa: BLE001 - keep scoring other cases
            results.append(_failed_case(case, exc))
    model = None
    if use_ai and settings is not None:
        model = getattr(settings, "vision_model", None)
    report = _aggregate(results, len(drafts), len(all_cases), root, use_ai, model)
    report["draft_case_ids"] = [case.get("case_id") for case in drafts]
    return report


# --------------------------------------------------------------------- reports

def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def _claim(record: dict) -> str:
    value = record.get("value")
    return (f"{record.get('kind') or '-'} / {record.get('subject') or '-'} / "
            f"{record.get('attribute') or '-'} -> {value if value is not None else '-'}")


def render_markdown(report: dict) -> str:
    overall = report["overall"]
    lines = [
        "# Local War Cabinet - M1 accuracy report",
        "",
        f"Generated: {report['generated_at']}",
        f"Evidence folder: `{report['evidence_dir']}`",
        ("Mode: OCR and text parsers only (no AI, no Ollama call)" if not report["use_ai"]
         else f"Mode: OCR and parsers, plus local vision model `{report.get('ai_model')}`"),
        f"Confirmed cases scored: {report['cases_scored']} "
        f"(drafts skipped: {report['cases_skipped_drafts']})",
        "",
        "Only human-confirmed cases are scored. Draft cases are never graded, so OCR or AI "
        "output is not compared against itself.",
        "",
        "## Overall",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Confirmed cases scored | {overall['cases']} |",
        f"| Cases with a read error | {overall['cases_error']} |",
        f"| Fields expected | {overall['fields_expected']} |",
        f"| Fields correct | {overall['fields_correct']} |",
        f"| Recall (correct / expected) | {overall['fields_correct']} of "
        f"{overall['fields_expected']} = {_pct(overall['recall'])} |",
        f"| Precision (correct / returned + invented) | {_pct(overall['precision'])} |",
        f"| Missed fields | {overall['missed']} |",
        f"| Wrong values | {overall['wrong_value']} |",
        f"| Invented values (not in expected set) | {overall['invented']} |",
        f"| Name errors (right value, cut or wrong name) | {overall['name_errors']} |",
        f"| Screen classified correctly | {overall['classification_correct']} of "
        f"{overall['classification_total']} = {_pct(overall['classification_accuracy'])} |",
        f"| Median time per case | {overall['median_seconds'] if overall['median_seconds'] is not None else '-'} s |",
        "",
    ]
    if report["cases_scored"] == 0:
        lines += ["No confirmed test cases yet. Save a test case in the Intelligence Center, "
                  "check every value against the screenshot, and mark it as confirmed.", ""]
    if report["use_ai"] and report["cases"] and any(case.get("ai_error") for case in report["cases"]):
        lines += ["Some AI reads reported an error. See the case list below.", ""]

    lines += [
        "## Accuracy by screen type",
        "",
        "| Screen | Cases | Screen right | Expected | Correct | Missed | Wrong value | "
        "Invented | Name errors | Recall | Precision | Median s |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for screen, data in sorted(report["by_screen"].items()):
        lines.append(
            f"| {screen} | {data['cases']} | {data['classification_correct']}/{data['cases']} | "
            f"{data['fields_expected']} | {data['fields_correct']} | {data['missed']} | "
            f"{data['wrong_value']} | {data['invented']} | {data['name_errors']} | "
            f"{_pct(data['recall'])} | {_pct(data['precision'])} | "
            f"{data['median_seconds'] if data['median_seconds'] is not None else '-'} |")
    lines.append("")

    lines += ["## Screen types with the most errors", ""]
    worst = [row for row in report["worst_screens"]
             if row["errors"] or row["classification_errors"]]
    if not worst:
        lines.append("No field or classification errors in the scored cases.")
    else:
        for index, row in enumerate(worst, 1):
            lines.append(
                f"{index}. **{row['screen']}** - {row['errors']} field error(s) "
                f"({row['missed']} missed, {row['wrong_value']} wrong value, "
                f"{row['invented']} invented), {row['classification_errors']} wrong screen name; "
                f"recall {_pct(row['recall'])}, precision {_pct(row['precision'])}.")
    lines.append("")

    lines += ["## Screen classification mistakes", ""]
    if report["confusions"]:
        for item in report["confusions"]:
            lines.append(f"- `{item['case_id']}`: expected `{item['expected']}`, "
                         f"classifier said `{item['actual']}`.")
    else:
        lines.append("None in the scored cases.")
    lines.append("")

    lines += ["## Field errors by case", ""]
    any_errors = False
    for case in report["cases"]:
        problems: list[str] = []
        for record in case.get("missed", []):
            note = " (name error)" if record.get("name_error") else ""
            problems.append(f"  - MISSED{note}: {_claim(record)}")
        for item in case.get("wrong", []):
            actual = "; ".join(_claim(record) for record in item.get("actual", []))
            problems.append(f"  - WRONG VALUE: expected {_claim(item['expected'])}; "
                            f"got {actual}")
        for record in case.get("invented", []):
            problems.append(f"  - INVENTED: {_claim(record)}")
        if case.get("error"):
            problems.append(f"  - ERROR: {case['error']}")
        if case.get("read_errors"):
            for error in case["read_errors"]:
                if error != case.get("error"):
                    problems.append(f"  - READ ERROR: {error}")
        if case.get("ai_error"):
            problems.append(f"  - AI ERROR: {case['ai_error']}")
        if not problems:
            continue
        any_errors = True
        lines.append(f"### {case['case_id']} (expected `{case['screen_expected']}`, "
                     f"classifier said `{case['screen_actual']}`)")
        lines += problems
        lines.append("")
    if not any_errors and report["cases_scored"]:
        lines += ["No field errors in the scored cases.", ""]

    if report.get("draft_case_ids"):
        lines += ["## Draft cases skipped", ""]
        for case_id in report["draft_case_ids"]:
            lines.append(f"- `{case_id}`")
        lines.append("")

    lines += [
        "## Method",
        "",
        "- A field claim is (kind, subject, attribute) -> value. Values compare after",
        "  ignoring case, extra spaces, the percent sign and thousands separators.",
        "- Missed = an expected field the reader did not return.",
        "- Wrong value = same field returned with a different value.",
        "- Invented = a value returned by the reader that is not in the confirmed expected set.",
        "- Name error = right value but the name was cut or spelled differently.",
        "- Percentages on a small set are indicators only. Read the raw counts too.",
        "- The deterministic run does not start Ollama and does not call any model.",
        "",
    ]
    return "\n".join(lines)


def summary_text(report: dict) -> str:
    """Short plain-text summary for the in-app report window and the CLI."""
    overall = report["overall"]
    lines = [
        f"M1 accuracy report - {report['generated_at']}",
        ("Mode: OCR and text parsers only (no AI)" if not report["use_ai"]
         else f"Mode: OCR and parsers plus AI model {report.get('ai_model')}"),
        f"Confirmed cases scored: {report['cases_scored']}    "
        f"Draft cases skipped: {report['cases_skipped_drafts']}",
        "",
    ]
    if report["cases_scored"] == 0:
        lines += [
            "No confirmed test cases yet.",
            "In Pending review: select a screen, check every value against the screenshot,",
            "then press 'Save as test case' and choose Yes (confirmed ground truth).",
            "Draft cases are never scored.",
        ]
        return "\n".join(lines)
    lines += [
        f"Fields correct: {overall['fields_correct']} of {overall['fields_expected']} "
        f"(recall {_pct(overall['recall'])})",
        f"Precision: {_pct(overall['precision'])}    Missed: {overall['missed']}    "
        f"Wrong value: {overall['wrong_value']}    Invented: {overall['invented']}    "
        f"Name errors: {overall['name_errors']}",
        f"Screen classified right: {overall['classification_correct']} of "
        f"{overall['classification_total']} ({_pct(overall['classification_accuracy'])})",
        f"Median time per case: {overall['median_seconds']} s",
        "",
    ]
    worst = [row for row in report["worst_screens"]
             if row["errors"] or row["classification_errors"]]
    if worst:
        lines.append("Screen types with the most errors:")
        for row in worst[:6]:
            lines.append(f"  {row['screen']}: {row['errors']} field error(s), "
                         f"{row['classification_errors']} wrong screen name, "
                         f"recall {_pct(row['recall'])}, precision {_pct(row['precision'])}")
    else:
        lines.append("No errors in the scored cases.")
    lines.append("")
    for case in report["cases"][:12]:
        if not (case["missed_count"] or case["wrong_count"] or case["invented_count"]
                or not case["screen_correct"] or case.get("error")):
            continue
        lines.append(f"{case['case_id']}: {case['correct']}/{case['expected']} fields, "
                     f"screen {case['screen_actual']} (expected {case['screen_expected']}), "
                     f"{case['missed_count']} missed, {case['wrong_count']} wrong, "
                     f"{case['invented_count']} invented")
    if report.get("draft_case_ids"):
        lines.append("")
        lines.append("Draft cases skipped (confirm them to include them):")
        for case_id in report["draft_case_ids"][:12]:
            lines.append(f"  {case_id}")
    return "\n".join(lines)


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for counter in range(2, 1000):
        candidate = path.with_name(f"{path.stem}-{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{path.stem}-{datetime.now().strftime('%H%M%S%f')}{path.suffix}")


def write_report(report: dict, evidence_dir_override: Path | str | None = None) -> dict:
    """Write the JSON and Markdown report under <evidence>/reports/."""
    root = Path(report.get("evidence_dir") or evidence.evidence_dir(evidence_dir_override))
    folder = root / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    json_path = _unique(folder / f"{stamp}-score.json")
    md_path = _unique(folder / f"{stamp}-score.md")
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "md": str(md_path)}
