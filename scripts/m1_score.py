"""Score the saved M1 test cases against the current screen readers.

The default run is deterministic: OCR, the screen classifier and the text
parsers only. It never contacts Ollama. Vision is used only with --ai.

Usage:
    python scripts/m1_score.py
    python scripts/m1_score.py --evidence evidence/m1 --ai --json

Only cases marked as confirmed ground truth are scored. Draft cases are skipped.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import m1score  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Score saved Local War Cabinet M1 test cases. No AI is called unless --ai is given.")
    parser.add_argument("--evidence", help="evidence folder (default: evidence/m1 in the project)")
    parser.add_argument("--ai", action="store_true",
                        help="also ask the local vision model through Ollama (off by default)")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    args = parser.parse_args(argv)

    report = m1score.score_cases(args.evidence, use_ai=args.ai)
    paths = m1score.write_report(report, args.evidence)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(m1score.summary_text(report))
    print(f"Report: {paths['md']}")
    print(f"JSON:   {paths['json']}")
    if report["cases_scored"] == 0:
        print("No confirmed test cases yet. Save and confirm one in the Intelligence Center.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
