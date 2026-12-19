"""Audit real gameplay evidence and build a guided manual validation session.

The audit reads the local evidence manifest and checks that every listed real
screenshot still exists. It separates systems validated on real gameplay from
systems checked only with synthetic text or synthetic views. Synthetic checks
are never reported as real gameplay accuracy.

The guided session tells the player which game panels to open manually and what
to capture. The app never clicks, navigates, scrolls or sends keys.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = Path(__file__).resolve().parent / "data" / "real_evidence.json"
FIXTURES = ROOT / "tests" / "fixtures"
DOCS = ROOT / "docs"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
MANUAL_ONLY = "none — the player opens every panel manually; the app never clicks or sends keys"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_manifest(path: Path | str | None = None) -> dict:
    target = Path(path) if path else MANIFEST_PATH
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _images(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(path for path in folder.rglob("*")
                  if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES)


def evaluate_real_army_panels(folder: Path | str | None = None) -> dict:
    """Evaluate individual Army Information screenshots when any exist.

    Uses the local detail-panel parser only. No synthetic image is counted as
    real gameplay evidence.
    """
    target = Path(folder) if folder else FIXTURES / "real_army_detail"
    images = _images(target)
    results = []
    if images:
        try:
            from . import army_detail
        except Exception as exc:              # noqa: BLE001 - keep audit usable
            return {"folder": str(target), "found": len(images), "results": [],
                    "status": "evaluation unavailable", "error": str(exc),
                    "real_accuracy_claimed": False}
        for path in images:
            try:
                parsed, info = army_detail.scan_panel_image(str(path))
                results.append({
                    "image": path.name,
                    "kind": info.get("kind"),
                    "status": info.get("status"),
                    "fields_present": len([key for key, value in parsed.items()
                                           if value not in (None, "", [], {})]),
                    "unit_rows": len(parsed.get("unit_types") or []),
                    "missing_fields": len(info.get("missing") or []),
                    "uncertain_fields": len(info.get("uncertain_fields") or []),
                    "real_accuracy_claimed": False,
                })
            except Exception as exc:          # noqa: BLE001
                results.append({"image": path.name, "error": str(exc),
                                "real_accuracy_claimed": False})
    return {
        "folder": str(target),
        "found": len(images),
        "results": results,
        "status": "screenshots found — manual ground-truth review needed" if images
        else "missing",
        "note": ("No individual Army Information panel screenshots in "
                 "tests/fixtures/real_army_detail/. Synthetic parser checks are not "
                 "real gameplay proof." if not images else
                 "Evaluate the listed screenshots against values read by hand. "
                 "Synthetic checks are not real gameplay proof."),
        "real_accuracy_claimed": False,
    }


def audit(manifest_path: Path | str | None = None,
          fixtures_root: Path | str | None = None) -> dict:
    """List available real evidence and which recognition systems it validates."""
    manifest = load_manifest(manifest_path)
    fixture_root = Path(fixtures_root) if fixtures_root else FIXTURES
    known_files: set[str] = set()
    sessions = []
    for session in manifest.get("sessions") or []:
        folder = ROOT / str(session.get("folder") or "")
        if fixtures_root is not None:
            # Allow tests to point at a temporary fixture tree.
            folder = fixture_root / Path(str(session.get("folder") or "")).name
        frames = session.get("frames") or []
        present, missing = [], []
        for frame in frames:
            rel = f"{session.get('folder')}/{frame.get('file')}"
            known_files.add(f"{session.get('id')}/{frame.get('file')}")
            file_path = folder / str(frame.get("file"))
            if file_path.exists():
                present.append({"file": frame.get("file"), "screen": frame.get("screen"),
                                "zoom": frame.get("zoom"), "note": frame.get("note"),
                                "path": str(file_path)})
            else:
                missing.append(frame.get("file"))
        index_info = {}
        index_path = folder / "index.json"
        if index_path.exists():
            try:
                index = json.loads(index_path.read_text(encoding="utf-8"))
                for key in ("captures", "kept", "duplicates", "errors", "bytes", "elapsed",
                            "session"):
                    if key in index:
                        if key == "captures" and isinstance(index[key], list):
                            index_info["captures"] = len(index[key])
                            index_info["capture_views"] = [
                                item.get("view") for item in index[key]
                                if isinstance(item, dict) and item.get("view")]
                        else:
                            index_info[key] = index[key]
            except (OSError, json.JSONDecodeError):
                index_info = {}
        sessions.append({
            "id": session.get("id"),
            "folder": str(folder),
            "exists": folder.exists(),
            "source": session.get("source"),
            "frames_listed": len(frames),
            "frames_present": len(present),
            "frames_missing": missing,
            "frames": present,
            "index": index_info,
        })

    # Any real fixture images not listed in the manifest need classification.
    manifest_paths = set()
    for session in sessions:
        for frame in session["frames"]:
            manifest_paths.add(Path(frame["path"]).resolve())
    unclassified = []
    real_fixture_images = []
    if fixture_root.exists():
        for path in _images(fixture_root):
            resolved = path.resolve()
            real_fixture_images.append(path)
            if resolved not in manifest_paths:
                if path.parent.name == "real_army_detail":
                    continue
                unclassified.append(str(path.relative_to(fixture_root)))

    detail = evaluate_real_army_panels(
        (fixture_root / "real_army_detail") if fixtures_root is not None
        else FIXTURES / "real_army_detail")

    systems = []
    for system in manifest.get("systems") or []:
        item = dict(system)
        required = list(system.get("required_files") or [])
        present_files = []
        for rel in required:
            if fixtures_root is not None:
                file_path = fixture_root / Path(rel).parent.name / Path(rel).name
            else:
                file_path = ROOT / rel
            if file_path.exists():
                present_files.append(rel)
        item["required_files_present"] = present_files
        item["evidence_files_found"] = len(present_files)
        item["evidence_files_expected"] = len(required)
        if required and len(present_files) < len(required):
            item["manifest_status"] = item.get("status")
            item["status"] = "evidence missing"
        else:
            item["manifest_status"] = item.get("status")
        if item.get("key") == "individual_army_information_panel" and detail["found"]:
            item["status"] = "real screenshots available — evaluate manually"
            item["required_files_present"] = [str(Path(detail["folder"]) / row.get("image", ""))
                                              for row in detail.get("results") or []]
            item["evidence_files_found"] = detail["found"]
            item["evidence_files_expected"] = detail["found"]
        item["real_accuracy_claimed"] = item.get("status") == "validated_real"
        systems.append(item)

    by_key = {item["key"]: item for item in systems}
    validated = [item["key"] for item in systems if item["status"] == "validated_real"]
    partial = [item["key"] for item in systems if item["status"] in (
        "partial_real", "real screenshots available — evaluate manually")]
    not_validated = [item["key"] for item in systems if item["status"] == "not_validated_real"]
    missing_evidence = [item["key"] for item in systems if item["status"] == "evidence missing"]
    docs_images = _images(DOCS) if DOCS.exists() else []
    real_count = sum(session["frames_present"] for session in sessions) + detail["found"]
    return {
        "audited_at": _now(),
        "manifest_verified_on": manifest.get("verified_on", ""),
        "manifest_note": manifest.get("note", ""),
        "sessions": sessions,
        "systems": systems,
        "by_key": by_key,
        "real_images_found": real_count,
        "unclassified_real_images": unclassified,
        "real_army_detail": detail,
        "validated_real": validated,
        "partially_validated_real": partial,
        "not_validated_real": not_validated,
        "missing_evidence": missing_evidence,
        "interface_screenshots": {
            "count": len(docs_images),
            "note": ("docs/ interface preview screenshots are application images, not real "
                     "gameplay evidence. They never count as recognition proof."),
        },
        "synthetic_checks_note": (
            "Synthetic parser and synthetic pan/zoom checks verify code paths only. They are "
            "not evidence of real gameplay accuracy."),
        "note": ("Real evidence audit. Status is based on existing local files and the "
                 "dated manifest; no missing evidence is claimed as validated."),
    }


def _step(step_id: str, priority: str, title: str, status: str, required: bool,
          panels: list[str], area: str, manual_steps: list[str],
          fields: list[str], why: str, acceptance: str, evidence: str,
          automation: str = MANUAL_ONLY) -> dict:
    return {
        "id": step_id, "priority": priority, "title": title, "status": status,
        "required": required, "panels": panels, "area": area,
        "manual_steps": manual_steps, "fields_to_capture": fields,
        "why": why, "acceptance": acceptance, "evidence_available": evidence,
        "automation": automation,
    }


def validation_plan(campaign_id: int | None = None, path=None,
                    manifest_path: Path | str | None = None,
                    fixtures_root: Path | str | None = None) -> dict:
    """Simple guided manual validation session for the missing real evidence."""
    evidence = audit(manifest_path=manifest_path, fixtures_root=fixtures_root)
    by_key = evidence["by_key"]
    army_progress = {}
    if campaign_id is not None:
        try:
            from . import army_detail
            army_progress = army_detail.collection_progress(campaign_id, path=path)
        except Exception:                     # noqa: BLE001
            army_progress = {}
    army_status = "missing"
    army_evidence = "0 real individual Army Information panels; synthetic parser check only."
    if evidence["real_army_detail"]["found"]:
        army_status = "screenshots available"
        army_evidence = (f"{evidence['real_army_detail']['found']} real panel screenshot(s) "
                         "found; review parsed fields manually against the image.")
    elif army_progress.get("detailed_armies", 0):
        army_status = "partial"
        army_evidence = (f"Campaign memory has {army_progress.get('detailed_armies')} detailed "
                         "army record(s) from imported panels; real fixture evaluation still "
                         "needs the source screenshots.")

    queue_sys = by_key.get("economic_queues", {})
    diplo_sys = by_key.get("diplomacy", {})
    province_sys = by_key.get("province_administration", {})
    market_offers = by_key.get("stock_market_offers", {})
    market_trades = by_key.get("stock_market_trades", {})
    map_sys = by_key.get("strategic_map_geometry", {})
    resource_sys = by_key.get("resource_overview_panel", {})
    battle_sys = by_key.get("battle_reports", {})

    map_evidence = map_sys.get("measured") or "No real map evidence."
    if evidence["sessions"]:
        map_frames = [frame for session in evidence["sessions"]
                      for frame in session["frames"] if frame.get("screen") == "strategic_map"]
        if map_frames:
            map_evidence += f" Frames present: {len(map_frames)}."
    province_validated = province_sys.get("status") == "validated_real"
    market_validated = (market_offers.get("status") == "validated_real"
                        and market_trades.get("status") == "validated_real")

    steps = [
        _step(
            "army_information_panels", "High", "Individual Army Information panels",
            army_status, True, ["Army Information panel"],
            "One friendly army, one confirmed hostile army, and one neutral or unknown army",
            [
                "Play normally and select an army on the map or in the ARMIES list.",
                "Keep the Army Information panel open so the unit table, owner, health, speed, terrain and stats are visible.",
                "Capture with Win+Shift+S (or PrtSc) and save the screenshot locally.",
                "Import it in Military Intelligence -> Guided Collection -> 'Import Army Information panel(s)'.",
                "Check Armies & Memory and correct any ambiguous field by hand.",
            ],
            ["Army name/ID", "owning nation and coalition", "unit types, quantities and levels",
             "army health and movement speed", "terrain and any modifier", "combat status and visible stats",
             "destination and arrival time when moving"],
            ("Composition, unit levels and health drive combat estimates, threat capability and "
             "production decisions. The ARMIES list does not show unit types or levels."),
            "All target relation types show collected/partial with fields reviewed by hand; 0 wrong guesses preferred over guessed values.",
            army_evidence),
        _step(
            "economic_queues", "High", "Construction, research and military production queues",
            "missing" if queue_sys.get("status") != "validated_real" else "validated", True,
            ["Construction queue", "Research queue", "Military production queue"],
            "One province with an active build and an active research project",
            [
                "Open a city and its build menu so current construction or unit production is visible with remaining time.",
                "Open the Research panel and show the project in progress with its research tree.",
                "Capture one screenshot per queue while the text is steady; include timers and progress.",
                "Analyse or upload them in Intelligence Center; confirm parsed values in Economic Intelligence -> Missing Info & Corrections.",
            ],
            ["building or unit/project name", "level", "remaining time", "progress percentage",
             "queue order if shown", "research project and category"],
            ("Queue commitments show what is already being paid for, how long until completion, "
             "and whether a new plan competes for the same resources or production time."),
            "Construction, research and military production screenshots are read with no guessed rows; timers and names match the screen.",
            (queue_sys.get("measured") or "0 real queue screenshots.")),
        _step(
            "diplomacy_panel", "High", "Diplomacy and coalition relations",
            "missing" if diplo_sys.get("status") != "validated_real" else "validated", True,
            ["Diplomacy / Coalition panel"], "All nations visible in the diplomacy list and your coalition members",
            [
                "Open the Diplomacy / Coalition panel manually.",
                "Show the relation status for each visible nation (war, peace, alliance, right of way, neutral).",
                "Open the coalition member list if you are in a coalition and capture it too.",
                "Compare with your Campaign Command Center agreements; correct statuses by hand in Command Center -> Corrections.",
            ],
            ["nation or coalition names", "official relation status", "coalition members",
             "any expiry or pacts shown", "right-of-way or shared-map permissions"],
            ("Official relations confirm who is protected or hostile, prevent advice against "
             "agreement partners, and support threat classification by intent rather than capability."),
            "Every visible relation and coalition member matches the panel; suspect changes are corrected manually, not assumed.",
            (diplo_sys.get("measured") or "0 real diplomacy screenshots.")),
        _step(
            "province_administration", "Medium", "Province Administration and province panel details",
            "partial" if province_validated else "missing", True,
            ["Province Administration", "Province panel"],
            "One owned production city and one border province with fortifications",
            [
                "Open Province Administration and keep the province rows visible.",
                "Open one production city's province panel to show production resource names/icons, buildings, fortifications and victory points.",
                "Capture both screens separately; keep icons visible beside numbers so resource identities are clear.",
                "Upload in Intelligence Center and confirm resource identities and fortifications by hand if needed.",
            ],
            ["province name, owner and morale", "production per resource with its label/icon",
             "industrial buildings and levels", "infrastructure level", "fortification or bunker level",
             "victory points if shown"],
            ("Province production, morale and fortifications feed economic sustainability, forecasts "
             "and geographic vulnerability planning. Numeric rows without resource labels stay unidentified."),
            "Province rows and panel fields match the screen; each production number has a verified resource identity; fortification levels are recorded.",
            (province_sys.get("measured") or "0 real province captures.")),
        _step(
            "stock_market", "Medium", "Stock Market All Offers and My Trades",
            "validated" if market_validated else "missing", not market_validated,
            ["Stock Market — All Offers", "Stock Market — My Trades"], "Current market offers and recent executed trades",
            [
                "Open Stock Market and capture All Offers with resource names and prices visible.",
                "Open My Trades and capture executed orders and spending totals.",
                "Upload to verify the current layout; check prices and totals in Economic Intelligence -> Corrections if needed.",
            ],
            ["resource name and offer side", "price per unit", "quantity", "sold/bought totals",
             "money spent", "fee if shown"],
            ("Observed prices and spending show whether a resource shortage can be covered by trade "
             "and how much cash has already been spent."),
            "Buy/sell offers and transaction/spending totals match the screen; unknown traded resources stay unidentified.",
            (market_offers.get("measured", "") + " " + market_trades.get("measured", "")).strip()),
        _step(
            "map_zoom_levels", "Medium", "Strategic map at far, medium and near zoom",
            "partial" if map_sys.get("status") == "partial_real" else "missing", True,
            ["Strategic map"], "Your home theater, contested borders, and one pan across a neighbouring region",
            [
                "Open the strategic map and capture the zoomed-out view with the resource top bar visible.",
                "Zoom to a medium level where province labels are readable; capture the same region.",
                "Zoom in near one contested border and capture a second region; pan once sideways and capture the overlapping labels.",
                "Upload the captures to Strategic Map / Intelligence Center and check gaps and uncovered areas.",
            ],
            ["province names (including partial labels)", "resource top bar", "map counters and counts",
             "visible ownership colours/borders", "same province labels across zoom and pan"],
            ("Geographic memory needs labels seen together, stable province matching across zoom levels "
             "and counters tied to provinces. Only two real views exist today."),
            "Same provinces match across far/medium/near views without duplicate rows; positions stay relative; counters keep unknown side until confirmed.",
            map_evidence),
        _step(
            "resource_overview_panel", "Medium", "Resource overview panel (production and consumption)",
            "missing" if resource_sys.get("status") != "validated_real" else "validated", True,
            ["Resource overview / economy overview"], "All main resources and money/manpower rows",
            [
                "Open the resource overview or economy details panel manually.",
                "Show stockpile, capacity, hourly production and hourly consumption for each resource if listed.",
                "Capture one screen with all rows visible; ingest via Intelligence Center / Economic Intelligence.",
            ],
            ["resource name and icon", "stockpile", "capacity", "production per hour",
             "consumption per hour", "manpower stockpile/capacity", "money or war bonds if shown"],
            ("Hourly production and consumption factors drive shortage forecasts, affordability checks "
             "and economic sustainability. The map top bar validates stockpiles only."),
            "Stockpile, production and consumption rows match the screen with correct resource identities; missing fields stay blank.",
            (resource_sys.get("measured") or "0 real resource overview screenshots.")),
        _step(
            "battle_reports", "Low", "Battle report or combat outcome (optional)",
            "missing" if battle_sys.get("status") != "validated_real" else "validated", False,
            ["Newspaper / Battle reports"], "One battle you fought where you can read the outcome and losses",
            [
                "Open the battle report or newspaper entry for one finished battle.",
                "Capture the outcome, rounds and losses if shown.",
                "Keep your earlier combat estimate and compare it with the real result by hand.",
            ],
            ["attacker and defender", "unit types and levels", "round count", "losses or survivors", "winner"],
            "Optional: compares combat simulations with real outcomes. Combat estimates are currently validated on the local ruleset only, not on real battles.",
            "Real outcome recorded by hand beside the earlier estimate; no random combat roll treated as certain.",
            (battle_sys.get("measured") or "0 real battle report screenshots.")),
    ]
    order = {"High": 0, "Medium": 1, "Low": 2}
    steps.sort(key=lambda item: (order.get(item["priority"], 9), not item["required"], item["id"]))
    outstanding = [item for item in steps if item["required"]
                   and item["status"] not in ("validated",)]
    completed = [item for item in steps if item["status"] == "validated"]
    data = {
        "campaign_id": campaign_id,
        "generated_at": _now(),
        "steps": steps,
        "outstanding": len(outstanding),
        "completed": len(completed),
        "required_total": sum(1 for item in steps if item["required"]),
        "evidence": evidence,
        "evidence_summary": {
            "real_images_found": evidence["real_images_found"],
            "validated_real": len(evidence["validated_real"]),
            "partially_validated_real": len(evidence["partially_validated_real"]),
            "not_validated_real": len(evidence["not_validated_real"]),
            "unclassified_real_images": len(evidence["unclassified_real_images"]),
        },
        "how_to_import": [
            "Open each game panel manually. The app never navigates or clicks the game.",
            "Capture with Win+Shift+S or PrtSc and save the PNG/JPG locally.",
            "For individual Army Information panels use Military Intelligence -> Guided Collection -> 'Import Army Information panel(s)'.",
            "For economy, map, province and market screens use Intelligence Center -> Analyse / Upload screenshot, then review provisional rows.",
            "Correct any wrong value by hand in the matching correction screen; evidence is preserved.",
        ],
        "advisory_only": True,
        "automation": "none",
        "why_it_matters": ("Real gameplay validation proves the readers work on the real UI. "
                           "Synthetic checks prove code paths only and are never counted as real accuracy."),
    }
    data["text"] = validation_text(data)
    return data


def validation_text(data: dict | None = None) -> str:
    if data is None:
        data = validation_plan()
    ev = data["evidence"]
    summary = data["evidence_summary"]
    lines = [
        "GUIDED REAL-GAMEPLAY VALIDATION SESSION (manual navigation only)",
        f"Generated: {data['generated_at']} | Required steps outstanding: {data['outstanding']}/"
        f"{data['required_total']} | Completed: {data['completed']}",
        f"Real evidence: {summary['real_images_found']} image(s); "
        f"validated real systems {summary['validated_real']}, partial {summary['partially_validated_real']}, "
        f"not validated real {summary['not_validated_real']}.",
        "",
        "WHAT IS VALIDATED ON REAL GAMEPLAY",
    ]
    for item in ev["systems"]:
        mark = {"validated_real": "REAL", "partial_real": "PARTIAL"}.get(item.get("status"), "NOT VALIDATED")
        lines.append(f"[{mark}] {item.get('label')}: {item.get('measured', '')}")
        if item.get("limits"):
            lines.append(f"    Limit: {item['limits']}")
    lines.append("")
    lines.append("GUIDED SESSION — DO THESE MANUALLY")
    for index, item in enumerate(data["steps"], 1):
        req = "required" if item["required"] else "optional"
        lines.append(f"{index}. [{item['priority']}/{req}] {item['title']} — status: {item['status'].upper()}")
        lines.append(f"   Panel/area: {', '.join(item['panels'])} | Area: {item['area']}")
        lines.append(f"   Why: {item['why']}")
        for step in item["manual_steps"]:
            lines.append(f"   - {step}")
        lines.append(f"   Fields to capture: {', '.join(item['fields_to_capture'])}")
        lines.append(f"   Acceptance: {item['acceptance']}")
        lines.append(f"   Existing evidence: {item['evidence_available']}")
    lines.append("")
    lines.append("HOW TO IMPORT CAPTURES")
    for step in data["how_to_import"]:
        lines.append(f"- {step}")
    lines.append("")
    lines.append(ev["synthetic_checks_note"])
    lines.append(ev["note"])
    return "\n".join(lines)


def audit_text(data: dict | None = None) -> str:
    report = data or audit()
    lines = [
        "REAL GAMEPLAY EVIDENCE AUDIT",
        f"Audited: {report['audited_at']} | Manifest verified: {report['manifest_verified_on']}",
        f"Real images found: {report['real_images_found']} | Interface screenshots (not gameplay proof): "
        f"{report['interface_screenshots']['count']}",
        "",
        "REAL SESSIONS",
    ]
    for session in report["sessions"]:
        idx = session.get("index") or {}
        detail = ""
        if idx:
            parts = [f"captures={idx.get('captures')}"]
            if idx.get("kept") is not None:
                parts.append(f"kept={idx.get('kept')}")
            if idx.get("duplicates") is not None:
                parts.append(f"duplicates={idx.get('duplicates')}")
            detail = "; recording " + ", ".join(parts)
        lines.append(f"- {session['id']}: {session['frames_present']}/{session['frames_listed']} frames present"
                     + detail)
        if session["frames_missing"]:
            lines.append("    Missing: " + ", ".join(str(x) for x in session["frames_missing"]))
    lines.append("")
    lines.append("RECOGNITION VALIDATION STATUS")
    for item in report["systems"]:
        lines.append(f"[{item['status']}] {item.get('label')}: {item.get('measured', '')}")
        lines.append(f"    Evidence files: {item.get('evidence_files_found', 0)}/"
                     f"{item.get('evidence_files_expected', 0)}; script: {item.get('eval_script', '')}")
        if item.get("limits"):
            lines.append(f"    Limit: {item['limits']}")
    if report["unclassified_real_images"]:
        lines.append("")
        lines.append("UNCLASSIFIED REAL IMAGES (need manual classification)")
        for rel in report["unclassified_real_images"]:
            lines.append(f"- {rel}")
    lines.append("")
    lines.append(f"Individual Army Information panels: {report['real_army_detail']['found']} real screenshot(s). "
                 + report["real_army_detail"]["note"])
    lines.append(report["interface_screenshots"]["note"])
    lines.append(report["synthetic_checks_note"])
    lines.append(report["note"])
    return "\n".join(lines)
