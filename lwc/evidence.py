"""M1 test-case evidence store.

Each test case is a screenshot set plus an `expected.json`. The expected values
start as an unverified draft copied from the review list. Only a person can mark
a case as confirmed ground truth. Scoring skips drafts, so OCR or AI output is
never graded against itself.

A case can hold one image or several related images (for example two frames of
a scrolling list). Every image is copied byte for byte with its original file
time, and `expected.json` keeps each source name and capture time. Cases are
stored under `cases/<screen>/<case-id>/`.

A case never touches the campaign database.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from . import classify, paths

DRAFT = "draft"
CONFIRMED = "confirmed"
SCHEMA_VERSION = 2
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp")


def evidence_dir(override: Path | str | None = None) -> Path:
    """Folder for M1 evidence. LWC_EVIDENCE_DIR overrides it (used by tests)."""
    if override:
        base = Path(override)
    else:
        env = os.environ.get("LWC_EVIDENCE_DIR")
        base = Path(env) if env else paths.CODE_DIR / "evidence" / "m1"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _mtime_iso(path: Path) -> str:
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return _now()
    return datetime.fromtimestamp(stamp, timezone.utc).replace(microsecond=0).isoformat()


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def clean_records(records, verified: bool) -> list[dict]:
    """Keep only the fields that describe an expected value."""
    out: list[dict] = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        value = record.get("value")
        out.append({
            "kind": str(record.get("kind") or "").strip(),
            "subject": str(record.get("subject") or "").strip(),
            "attribute": str(record.get("attribute") or "").strip(),
            "value": "" if value is None else str(value).strip(),
            "verified": bool(verified),
        })
    return out


def _decorate(case: dict, folder: Path) -> dict:
    item = dict(case)
    item["folder"] = str(folder)
    item["expected_path"] = str(folder / "expected.json")
    return item


def _valid_case_id(case_id: str) -> bool:
    return bool(case_id) and not any(mark in case_id for mark in ("/", "\\", ".."))


def _read_case_file(folder: Path) -> dict | None:
    path = folder / "expected.json"
    if not path.exists():
        return None
    try:
        case = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(case, dict):
        return None
    case.setdefault("case_id", folder.name)
    return case


def list_cases(evidence_dir_override: Path | str | None = None) -> list[dict]:
    """All saved cases, sorted by screen folder then folder name.

    New cases live in `cases/<screen>/<case-id>/`. Older flat cases directly
    under `cases/` are still found.
    """
    root = evidence_dir(evidence_dir_override)
    cases_root = root / "cases"
    if not cases_root.exists():
        return []
    out: list[dict] = []
    for child in sorted(path for path in cases_root.iterdir() if path.is_dir()):
        case = _read_case_file(child)
        if case is not None:
            out.append(_decorate(case, child))
            continue
        for folder in sorted(path for path in child.iterdir() if path.is_dir()):
            case = _read_case_file(folder)
            if case is not None:
                out.append(_decorate(case, folder))
    return out


def _case_hashes(case: dict) -> list[str]:
    hashes = case.get("image_hashes")
    if isinstance(hashes, list) and hashes:
        return [str(item) for item in hashes]
    if case.get("sha256"):
        return [str(case["sha256"])]
    return []


def find_by_hashes(hashes: list[str], evidence_dir_override: Path | str | None = None) -> dict | None:
    """Existing case with exactly these image hashes in this order, or None."""
    wanted = [str(item) for item in hashes]
    if not wanted:
        return None
    for case in list_cases(evidence_dir_override):
        if _case_hashes(case) == wanted:
            return case
    return None


def find_by_hash(path_or_hash: str | Path, evidence_dir_override: Path | str | None = None) -> dict | None:
    """Existing single-image case with this image hash, or None."""
    text = str(path_or_hash)
    digest = text if re.fullmatch(r"[0-9a-f]{64}", text) else file_sha256(text)
    for case in list_cases(evidence_dir_override):
        if _case_hashes(case) == [digest]:
            return case
    return None


def find_duplicate_for_images(images, evidence_dir_override: Path | str | None = None) -> dict | None:
    """Existing case that holds the same image set as these paths or entries."""
    specs = _image_specs(images=images)
    return find_by_hashes([spec["sha256"] for spec in specs], evidence_dir_override)


def _image_specs(path=None, images=None) -> list[dict]:
    raw = images if images is not None else ([path] if path is not None else [])
    if isinstance(raw, (str, Path)):
        raw = [raw]
    specs: list[dict] = []
    for entry in raw or []:
        if isinstance(entry, dict):
            source = entry.get("path") or entry.get("file")
            frame = entry.get("frame")
            captured = entry.get("captured_at") or entry.get("at")
        else:
            source = entry
            frame = None
            captured = None
        if not source:
            continue
        image_path = Path(source)
        if not image_path.is_file():
            raise FileNotFoundError(f"Screenshot not found: {image_path}")
        if isinstance(captured, (int, float)):
            captured = datetime.fromtimestamp(float(captured), timezone.utc).replace(
                microsecond=0).isoformat()
        specs.append({
            "path": image_path,
            "frame": frame,
            "captured_at": str(captured) if captured else _mtime_iso(image_path),
            "sha256": file_sha256(image_path),
        })
    if not specs:
        raise ValueError("A test case needs at least one screenshot")
    return specs


def _read_case(case_id: str, root: Path) -> tuple[Path, dict]:
    if not _valid_case_id(case_id):
        raise ValueError("Invalid case id")
    for case in list_cases(root):
        if case.get("case_id") == case_id:
            folder = Path(case["folder"])
            stored = _read_case_file(folder)
            if stored is not None:
                return folder, stored
    raise FileNotFoundError(f"Test case not found: {case_id}")


def _write_case(folder: Path, case: dict) -> None:
    path = folder / "expected.json"
    temp = folder / "expected.json.tmp"
    temp.write_text(json.dumps(case, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def update_case(case_id: str, records, confirmed: bool = False, notes: str | None = None,
                evidence_dir_override: Path | str | None = None) -> dict:
    """Replace the expected values of one case. Status follows `confirmed`.

    A draft has status "draft", confirmed false and verified false on every
    record. A confirmed case has status "confirmed", confirmed true and verified
    true on every record.
    """
    root = evidence_dir(evidence_dir_override)
    folder, case = _read_case(case_id, root)
    now = _now()
    status = CONFIRMED if confirmed else DRAFT
    case["status"] = status
    case["confirmed"] = bool(confirmed)
    case["records"] = clean_records(records, bool(confirmed))
    if confirmed:
        case["confirmed_at"] = case.get("confirmed_at") or now
    else:
        case["confirmed_at"] = None
    case["updated_at"] = now
    if notes is not None:
        case["notes"] = str(notes)
    case["schema_version"] = SCHEMA_VERSION
    _write_case(folder, case)
    return {"created": False, "updated": True, "duplicate": True,
            "case": _decorate(case, folder)}


def _suffix_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return suffix
    try:
        with Image.open(path) as image:
            fmt = (image.format or "").lower()
        return {"jpeg": ".jpg"}.get(fmt, f".{fmt}" if fmt else ".png")
    except OSError:
        return ".png"


def save_test_case(path=None, screen: str = "unknown", records=None, confirmed: bool = False,
                   evidence_dir_override: Path | str | None = None, source: str = "",
                   notes: str = "", allow_update: bool = False, images=None) -> dict:
    """Store one screenshot or a related screenshot set as a draft or confirmed case.

    `path` is one image path. `images` can be a list of paths or dicts such as
    {"path": ..., "frame": 3}. Returns {"created", "updated", "duplicate", "case"}.
    If the same image set is already stored, a new case is never created. With
    allow_update the existing case is updated instead.
    """
    root = evidence_dir(evidence_dir_override)
    specs = _image_specs(path=path, images=images)
    hashes = [spec["sha256"] for spec in specs]
    existing = find_by_hashes(hashes, root)
    if existing:
        if allow_update:
            result = update_case(existing["case_id"], records, confirmed=confirmed,
                                 notes=notes, evidence_dir_override=root)
            result["duplicate"] = True
            return result
        return {"created": False, "updated": False, "duplicate": True, "case": existing}

    now = _now()
    screen_key = re.sub(r"[^a-z0-9_]+", "_", (screen or "unknown").lower()).strip("_") or "unknown"
    multi = len(specs) > 1
    signature = (hashlib.sha256("|".join(hashes).encode("ascii")).hexdigest()
                 if multi else hashes[0])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    case_folder_name = f"{stamp}-{screen_key}-{signature[:8]}"
    cases_root = root / "cases" / screen_key
    cases_root.mkdir(parents=True, exist_ok=True)
    folder = cases_root / case_folder_name
    counter = 1
    while folder.exists():
        counter += 1
        case_folder_name = f"{stamp}-{screen_key}-{signature[:8]}-{counter}"
        folder = cases_root / case_folder_name
    folder.mkdir(parents=False)
    saved_names: list[str] = []
    frames: list[dict] = []
    try:
        for index, spec in enumerate(specs, 1):
            source_path = spec["path"]
            suffix = _suffix_for(source_path)
            name = f"screen-{index}{suffix}" if multi else f"screen{suffix}"
            shutil.copy2(source_path, folder / name)
            saved_names.append(name)
            frames.append({
                "image": name,
                "source": str(source_path),
                "source_name": source_path.name,
                "captured_at": spec["captured_at"],
                "frame": spec["frame"],
                "sha256": spec["sha256"],
            })
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    try:
        with Image.open(folder / saved_names[0]) as first_image:
            size = [first_image.width, first_image.height]
    except OSError:
        size = None

    status = CONFIRMED if confirmed else DRAFT
    case = {
        "schema_version": SCHEMA_VERSION,
        "case_id": case_folder_name,
        "screen": screen or "unknown",
        "screen_label": classify.label_for(screen or "unknown"),
        "status": status,
        "confirmed": bool(confirmed),
        "created_at": now,
        "confirmed_at": now if confirmed else None,
        "updated_at": now,
        "source": str(source or ""),
        "image": saved_names[0],
        "images": saved_names,
        "frames": frames,
        "image_hashes": hashes,
        "sha256": signature,
        "size": size,
        "records": clean_records(records, bool(confirmed)),
        "notes": str(notes or ""),
    }
    _write_case(folder, case)
    return {"created": True, "updated": False, "duplicate": False, "case": _decorate(case, folder)}
