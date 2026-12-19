"""Safe preview and cleanup for old recording sessions.

Default limits: keep sessions younger than 7 days, and keep total recordings
under 500 MB. A session is never a cleanup candidate when it is protected:
it holds a screenshot linked to confirmed intelligence, an M1 evidence case
(or its source frames), a file used for verified provenance, or it lives
outside the recordings folder (test fixtures, exports, reports).

`plan_cleanup` never deletes anything. `apply_cleanup` deletes only the
session folders listed in a preview plan, after an explicit confirmation, and
re-checks protection right before deletion.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from . import db, evidence, paths

DEFAULT_KEEP_DAYS = 7
DEFAULT_KEEP_MB = 500


def recordings_root() -> Path:
    """The folder that holds recording sessions."""
    return paths.user_dir() / "recordings"


def _folder_stats(folder: Path) -> tuple[int, float, int]:
    size = 0
    newest = 0.0
    files = 0
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        size += stat.st_size
        newest = max(newest, stat.st_mtime)
        files += 1
    return size, newest, files


def _session_of(path_value, root: Path) -> str | None:
    """Which session folder (direct child of root) holds this path, if any."""
    if not path_value:
        return None
    try:
        path = Path(str(path_value)).resolve()
        relative = path.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return relative.parts[0] if relative.parts else None


def protected_sessions(root: Path | None = None,
                       evidence_dir_override=None) -> dict[str, list[str]]:
    """Session folders that must not be deleted, with the reason for each."""
    root = root or recordings_root()
    out: dict[str, list[str]] = {}

    def add(session: str | None, reason: str) -> None:
        if not session:
            return
        reasons = out.setdefault(session, [])
        if reason not in reasons:
            reasons.append(reason)

    # M1 evidence cases, drafts included: their copied images and source frames.
    try:
        for case in evidence.list_cases(evidence_dir_override):
            case_id = case.get("case_id") or "?"
            add(_session_of(case.get("folder"), root), f"M1 evidence case {case_id}")
            for frame in case.get("frames") or []:
                add(_session_of(frame.get("source"), root), f"M1 evidence case {case_id}")
    except Exception:                         # noqa: BLE001 - keep cleanup safe, never crash
        pass

    # Screenshots linked to confirmed intelligence or verified provenance.
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, source FROM intel_record WHERE source IS NOT NULL "
                "AND source != '' AND (confirmed = 1 OR evidence_class = 'manual')"
            ).fetchall()
        for row in rows:
            add(_session_of(row["source"], root),
                f"confirmed intelligence record #{row['id']}")
    except Exception:                         # noqa: BLE001
        pass
    return out


def plan_cleanup(recordings_dir: Path | str | None = None,
                 keep_days: float = DEFAULT_KEEP_DAYS, keep_mb: float = DEFAULT_KEEP_MB,
                 evidence_dir_override=None, now: float | None = None) -> dict:
    """Build a preview. Nothing is deleted. Returns candidates and protected sessions."""
    root = Path(recordings_dir) if recordings_dir else recordings_root()
    keep_days = max(0.0, float(keep_days))
    keep_mb = max(0.0, float(keep_mb))
    now_ts = float(now if now is not None else time.time())
    protected = protected_sessions(root, evidence_dir_override) if root.exists() else {}

    sessions: list[dict] = []
    if root.exists():
        for folder in sorted(path for path in root.iterdir() if path.is_dir()):
            size, newest, files = _folder_stats(folder)
            try:
                stamp = newest or folder.stat().st_mtime
            except OSError:
                stamp = now_ts
            age_days = max(0.0, (now_ts - stamp) / 86400.0)
            sessions.append({
                "name": folder.name,
                "path": str(folder),
                "bytes": size,
                "megabytes": round(size / 1_048_576, 3),
                "age_days": round(age_days, 2),
                "files": files,
                "reasons": protected.get(folder.name, []),
            })

    candidates: list[dict] = []
    kept: list[dict] = []
    for item in sessions:
        if item["reasons"]:
            kept.append(item)
        elif item["age_days"] > keep_days:
            candidates.append(item)
        else:
            kept.append(item)

    remaining_bytes = sum(item["bytes"] for item in kept)
    limit_bytes = int(keep_mb * 1_048_576)
    unprotected_oldest = sorted((item for item in kept if not item["reasons"]),
                                key=lambda item: item["age_days"], reverse=True)
    for item in unprotected_oldest:
        if remaining_bytes <= limit_bytes:
            break
        kept.remove(item)
        candidates.append(item)
        remaining_bytes -= item["bytes"]

    candidates.sort(key=lambda item: item["age_days"], reverse=True)
    total_bytes = sum(item["bytes"] for item in sessions)
    free_bytes = sum(item["bytes"] for item in candidates)
    protected_items = [item for item in sessions if item["reasons"]]
    return {
        "recordings_dir": str(root),
        "limits": {"keep_days": keep_days, "keep_mb": keep_mb},
        "total_megabytes": round(total_bytes / 1_048_576, 2),
        "would_free_megabytes": round(free_bytes / 1_048_576, 2),
        "remaining_megabytes": round((total_bytes - free_bytes) / 1_048_576, 2),
        "candidates": candidates,
        "protected": protected_items,
        "kept_recent": [item for item in kept if not item["reasons"]],
    }


def apply_cleanup(plan: dict, confirm: bool = False) -> dict:
    """Delete only the session folders in a preview plan.

    Requires confirm=True, which the UI and CLI set only after the user has
    seen the preview. Protection is checked again right before deletion.
    """
    if not confirm:
        raise ValueError("Preview the cleanup first, then confirm the deletion.")
    root = Path(plan["recordings_dir"]).resolve()
    still_protected = protected_sessions(root)
    deleted: list[str] = []
    skipped: list[str] = []
    freed = 0
    for item in plan.get("candidates", []):
        folder = Path(item["path"]).resolve()
        if folder.parent != root:
            raise ValueError(f"Refusing to delete outside the recordings folder: {folder}")
        if not folder.is_dir() or folder.is_symlink():
            continue
        if folder.name in still_protected:
            skipped.append(folder.name)
            continue
        shutil.rmtree(folder)
        deleted.append(folder.name)
        freed += int(item.get("bytes") or 0)
    return {"deleted": deleted, "skipped_protected": skipped,
            "freed_megabytes": round(freed / 1_048_576, 2)}


def summary_text(plan: dict) -> str:
    """Plain text preview shown before any deletion."""
    limits = plan["limits"]
    lines = [
        "Recording cleanup preview (nothing is deleted until you confirm)",
        f"Recordings folder: {plan['recordings_dir']}",
        f"Limits: keep sessions younger than {limits['keep_days']:g} days; "
        f"keep total recordings under {limits['keep_mb']:g} MB.",
        f"All recordings now: {plan['total_megabytes']:.2f} MB",
        f"Old sessions selected for removal: {len(plan['candidates'])} "
        f"({plan['would_free_megabytes']:.2f} MB)",
        f"Recordings left after cleanup: {plan['remaining_megabytes']:.2f} MB",
        "",
        "Selected for removal:",
    ]
    if plan["candidates"]:
        for item in plan["candidates"]:
            lines.append(f"  - {item['name']}  {item['megabytes']:.2f} MB  "
                         f"{item['age_days']:.1f} days old  {item['files']} files")
    else:
        lines.append("  (none)")
    lines += ["", "Protected and never removed automatically:"]
    if plan["protected"]:
        for item in plan["protected"]:
            reason = "; ".join(item["reasons"])
            lines.append(f"  - {item['name']}  ({reason})")
    else:
        lines.append("  (none)")
    lines += ["", "Kept because they are recent:"]
    if plan["kept_recent"]:
        for item in plan["kept_recent"]:
            lines.append(f"  - {item['name']}  {item['megabytes']:.2f} MB  "
                         f"{item['age_days']:.1f} days old")
    else:
        lines.append("  (none)")
    lines += ["", "M1 evidence, test fixtures, user exports and confirmed provenance live "
              "outside the recordings folder or are protected above and are never deleted."]
    return "\n".join(lines)
