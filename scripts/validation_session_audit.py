"""Write the real gameplay evidence audit and guided validation session.

Reads only local manifest, fixture files and the offline ruleset. Does not open
the game, click anything, or call a network service. Writes
docs/real_evidence_audit.json, docs/real_evidence_report.md and
docs/validation_session.md.

Usage: python scripts/validation_session_audit.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_validation_doc_")

from lwc import db, gameplay_evidence  # noqa: E402

DOCS = ROOT / "docs"
DOCS.mkdir(exist_ok=True)


def main() -> int:
    db.init_db()
    campaign_id = db.create_campaign("Validation planning", "call_of_war")
    evidence = gameplay_evidence.audit()
    plan = gameplay_evidence.validation_plan(campaign_id)
    army = gameplay_evidence.evaluate_real_army_panels()

    evidence_json = DOCS / "real_evidence_audit.json"
    evidence_json.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
    plan_json = DOCS / "validation_session.json"
    plan_json.write_text(json.dumps(plan, indent=2, default=str, ensure_ascii=False),
                         encoding="utf-8")

    report = [
        "# Real gameplay evidence audit",
        "",
        f"Audited: {evidence['audited_at']} | Manifest verified: {evidence['manifest_verified_on']}",
        "",
        "## Summary",
        "",
        f"- Real gameplay images found: **{evidence['real_images_found']}**",
        f"- Validated on real gameplay: **{len(evidence['validated_real'])} systems**",
        f"- Partially validated on real gameplay: "
        f"**{len(evidence['partially_validated_real'])} system**",
        f"- Not validated on real gameplay: **{len(evidence['not_validated_real'])} systems**",
        f"- Interface preview screenshots (not gameplay proof): "
        f"**{evidence['interface_screenshots']['count']}**",
        f"- Individual Army Information panel real screenshots: "
        f"**{army['found']}** — {army['note']}",
        "",
        "## Validation status by system",
        "",
    ]
    for item in evidence["systems"]:
        report.append(f"### {item.get('label')} — `{item.get('status')}`")
        report.append("")
        report.append(f"- Measured: {item.get('measured')}")
        report.append(f"- Evidence files found: {item.get('evidence_files_found', 0)}")
        report.append(f"- Evaluation script: {item.get('eval_script') or 'none'}")
        report.append(f"- Limit: {item.get('limits')}")
        report.append("")
    report.append("## Audit text")
    report.append("")
    report.append("```text")
    report.append(gameplay_evidence.audit_text(evidence))
    report.append("```")
    report.append("")
    report_path = DOCS / "real_evidence_report.md"
    report_path.write_text("\n".join(report), encoding="utf-8")

    session = [
        "# Guided real-gameplay validation session",
        "",
        "Manual navigation only. The app never clicks, scrolls or sends keys.",
        "Synthetic parser checks prove code paths only and are not real gameplay proof.",
        "",
        "## Session outline",
        "",
    ]
    for index, step in enumerate(plan["steps"], 1):
        req = "required" if step["required"] else "optional"
        session.append(f"## {index}. {step['title']} [{step['priority']} / {req}]")
        session.append("")
        session.append(f"- Status: **{step['status']}**")
        session.append(f"- Panel/area: {', '.join(step['panels'])} — {step['area']}")
        session.append(f"- Why it matters: {step['why']}")
        session.append(f"- Existing evidence: {step['evidence_available']}")
        session.append("- Manual steps:")
        for line in step["manual_steps"]:
            session.append(f"  - {line}")
        session.append(f"- Fields to capture: {', '.join(step['fields_to_capture'])}")
        session.append(f"- Acceptance: {step['acceptance']}")
        session.append("")
    session.extend(["## Full validation text", "", "```text", plan["text"], "```", ""])
    session_path = DOCS / "validation_session.md"
    session_path.write_text("\n".join(session), encoding="utf-8")

    print(f"saved {evidence_json}")
    print(f"saved {plan_json}")
    print(f"saved {report_path}")
    print(f"saved {session_path}")
    print(f"real_images={evidence['real_images_found']} validated_real={len(evidence['validated_real'])} "
          f"partial={len(evidence['partially_validated_real'])} "
          f"not_validated={len(evidence['not_validated_real'])} "
          f"required_outstanding={plan['outstanding']}/{plan['required_total']} "
          f"army_real_found={army['found']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
