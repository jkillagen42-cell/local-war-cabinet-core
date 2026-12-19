"""Preview and apply safe cleanup of disposable recording sessions.

Preview is the default and deletes nothing. To delete the sessions listed in
the preview, run again with --apply --yes. Protected sessions are skipped:
M1 evidence cases, confirmed intelligence sources, test fixtures, exports and
verified provenance (see lwc/retention.py).

Usage:
    python scripts/cleanup_recordings.py
    python scripts/cleanup_recordings.py --apply --yes
    python scripts/cleanup_recordings.py --days 7 --mb 500 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import retention  # noqa: E402
from lwc.config import Settings  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recordings", default=None, help="Recordings folder override")
    parser.add_argument("--days", type=float, default=None, help="Age limit in days")
    parser.add_argument("--mb", type=float, default=None, help="Total size limit in MB")
    parser.add_argument("--apply", action="store_true", help="Delete the previewed sessions")
    parser.add_argument("--yes", action="store_true", help="Confirm deletion with --apply")
    parser.add_argument("--json", action="store_true", help="Print the plan as JSON")
    args = parser.parse_args(argv)

    settings = Settings.load()
    keep_days = settings.recording_keep_days if args.days is None else args.days
    keep_mb = settings.recording_keep_mb if args.mb is None else args.mb
    plan = retention.plan_cleanup(args.recordings, keep_days=keep_days, keep_mb=keep_mb)
    print(json.dumps(plan, indent=2) if args.json else retention.summary_text(plan))
    if not args.apply:
        return 0
    if not args.yes:
        print("\nPreview only. Run again with --apply --yes to delete the listed sessions.")
        return 2
    result = retention.apply_cleanup(plan, confirm=True)
    print(f"\nDeleted {len(result['deleted'])} session(s), freed "
          f"{result['freed_megabytes']:.2f} MB."
          + (f" Skipped protected: {', '.join(result['skipped_protected'])}"
             if result.get("skipped_protected") else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
