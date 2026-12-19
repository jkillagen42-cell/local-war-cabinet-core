"""Import a real recording session as unverified M1 draft test cases.

Every frame is copied byte for byte into the evidence store as a draft case.
The records are the reader output at import time. They are NOT ground truth:
status is draft and every record has verified=false. Scoring skips drafts.

Usage:
    python scripts/import_session_evidence.py --session <recording folder>
    python scripts/import_session_evidence.py --session <folder> --json-out result.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import collect, evidence  # noqa: E402


def _captured_at(session_id: str, offset: float | None) -> str | None:
    if offset is None:
        return None
    try:
        start = datetime.strptime(session_id, "%Y%m%d-%H%M%S")
    except ValueError:
        return None
    stamp = start + timedelta(seconds=float(offset))
    return stamp.astimezone().replace(microsecond=0).isoformat()


def import_session(session_dir: Path, evidence_dir: Path | None = None) -> list[dict]:
    session_dir = Path(session_dir)
    index_path = session_dir / "index.json"
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        frames = index.get("frames") or []
        session_id = index.get("session") or session_dir.name
    else:
        frames = [{"index": n, "path": str(path), "at": None}
                  for n, path in enumerate(sorted(session_dir.glob("frame-*.jpg")), 1)]
        session_id = session_dir.name
    if not frames:
        raise SystemExit(f"No frames found in {session_dir}")

    out: list[dict] = []
    for frame in sorted(frames, key=lambda item: int(item.get("index", 0))):
        path = Path(frame["path"])
        if not path.exists():
            path = session_dir / path.name
        if not path.exists():
            out.append({"frame": frame.get("index"), "error": f"missing file {path}"})
            continue
        item = collect.read_screen(path)
        item["frame"] = frame.get("index")
        records = collect.records_from(item)
        entry = {
            "path": str(path),
            "frame": frame.get("index"),
            "captured_at": _captured_at(session_id, frame.get("at")),
        }
        result = evidence.save_test_case(
            images=[entry], screen=item.get("screen") or "unknown", records=records,
            confirmed=False, evidence_dir_override=evidence_dir,
            source=f"recording {session_id} frame {frame.get('index')}",
            notes=("Imported from a real Call of War recording as an unverified draft. "
                   "Records are reader output, not verified ground truth."),
            allow_update=False)
        out.append({
            "frame": frame.get("index"),
            "file": path.name,
            "screen": item.get("screen"),
            "label": item.get("label"),
            "confidence": item.get("confidence"),
            "seconds": item.get("seconds"),
            "records": len(records),
            "status": result["case"].get("status"),
            "case_id": result["case"].get("case_id"),
            "duplicate": result.get("duplicate", False),
        })
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, help="Recording session folder")
    parser.add_argument("--evidence", default=None, help="Evidence folder override")
    parser.add_argument("--json-out", default=None, help="Write the result list as JSON")
    args = parser.parse_args(argv)
    result = import_session(Path(args.session), Path(args.evidence) if args.evidence else None)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.json_out:
        Path(args.json_out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
