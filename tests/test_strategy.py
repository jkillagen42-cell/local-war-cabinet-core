"""Checks for strategic integration, integrity audit, real gameplay evidence,
the unified Strategic Briefing UI and reliability helpers."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import (advisor, command, db, economy, gameplay_evidence, integrity, intel,  # noqa: E402
                 knowledge, reliability, strategy)

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def _fresh(prefix: str = "lwc_strategy_") -> int:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix=prefix)
    db.init_db()
    return db.create_campaign("Strategic test", "call_of_war", nation="Rust Belt",
                              doctrine="Allies")


def _pump(app, seconds: float = 0.25):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


def _seed_campaign(prefix: str = "lwc_strategy_seed_") -> int:
    cid = _fresh(prefix)
    command.save_profile(cid, {
        "desired_finish": "2nd place",
        "short_term_objectives": "Secure Topeka and West Texas",
        "economic_priorities": "Build a food stockpile and money",
    })
    command.add_agreement(cid, "non_aggression", "West Texas",
                          terms="No attacks on either side",
                          agreed_position="They finish first, we finish second",
                          conditions_invalidate="Any attack on our border")
    command.save_instructions(cid, "Avoid attacking West Texas unless the agreement is violated.")
    intel.add(cid, [
        {"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
         "value": "peace", "confidence": 0.9},
        {"kind": "province", "subject": "Topeka", "attribute": "morale",
         "value": "80%", "numeric": 80, "confidence": 0.9},
        {"kind": "army", "subject": "West Texas", "attribute": "position",
         "value": "Topeka", "confidence": 0.9},
        {"kind": "army", "subject": "Our 1st Army", "attribute": "position",
         "value": "Holton", "confidence": 0.9},
    ])
    economy.observe(cid, [
        {"kind": "resource_stockpile", "subject": "food", "attribute": "stockpile",
         "value": "1000", "numeric": 1000, "confidence": 0.9},
        {"kind": "resource_stockpile", "subject": "money", "attribute": "stockpile",
         "value": "500", "numeric": 500, "confidence": 0.9},
        {"kind": "resource_production", "subject": "food", "attribute": "per_hour",
         "value": "+50", "numeric": 50, "confidence": 0.9},
        {"kind": "resource_consumption", "subject": "food", "attribute": "per_hour",
         "value": "-120", "numeric": 120, "confidence": 0.9},
    ])
    return cid


# --------------------------------------------------------------- knowledge base

def test_offline_knowledge_base():
    cov = knowledge.coverage()
    check("ruleset loads offline from bundled JSON",
          cov.get("offline_available") is True and Path(cov.get("offline_path", "")).exists(),
          str(cov.get("offline_path")))
    check("ruleset has version and verification date",
          cov.get("ruleset", {}).get("id") == "cow-2.0-2026.12"
          and cov.get("verified_on") == "2026-12-17", str(cov.get("ruleset")))
    sources = cov.get("sources") or []
    check("sources list records URLs and verification dates",
          len(sources) >= 8 and all(item.get("url") and item.get("verified_on")
                                    and "edited" in item for item in sources)
          and sum(1 for item in sources if item.get("edited")) >= 8,
          str(sources[:2]))
    check("official Call of War wiki sources are included",
          sum(1 for item in sources if "wiki.callofwar.com" in str(item.get("url"))) >= 8
          and any("FAQ" in str(item.get("title")) for item in sources),
          str([item.get("title") for item in sources]))
    topics = {item["topic"]: item for item in cov.get("topics") or []}
    required = ("unit_statistics", "doctrine_modifiers", "building_costs", "research_costs",
                "production_prerequisites", "building_effects", "terrain_modifiers",
                "combat_mechanics", "fortifications", "resource_production", "morale",
                "victory_conditions")
    check("every required knowledge topic is covered",
          all(topic in topics for topic in required), str(sorted(topics)))
    check("unit statistics are verified from source rows",
          topics["unit_statistics"]["status"] == "verified" and cov.get("units") == 173
          and cov.get("unique_unit_keys") == 169, str(cov.get("units")))
    check("duplicate Paratroopers source rows are recorded as uncertainty",
          len(cov.get("duplicate_unit_keys") or []) == 4
          and all(item["generic_name"] == "Paratroopers"
                  and set(item["armor_classes"]) == {"Airplane", "Unarmored"}
                  for item in cov["duplicate_unit_keys"]),
          str(cov.get("duplicate_unit_keys")))
    doctrine_detail = " ".join(str(topics["doctrine_modifiers"].get(key, ""))
                               for key in ("basis", "uncertainty", "source")).lower()
    check("doctrine modifiers are marked estimated, not verified",
          topics["doctrine_modifiers"]["status"] == "estimated"
          and "cow-calc" in doctrine_detail
          and topics["doctrine_modifiers"]["uncertainty"],
          str(topics["doctrine_modifiers"]))
    gaps = {gap["topic"]: gap for gap in cov.get("gaps") or []}
    check("missing numeric building and research values stay unknown",
          topics["building_costs"]["status"] == "unknown"
          and topics["research_costs"]["status"] == "unknown"
          and "in-game" in gaps["building_costs"]["gap"]
          and "not publish" in gaps["research_costs"]["gap"],
          str((topics["building_costs"], topics["research_costs"])))
    check("verified mechanics cover research, prerequisites, buildings, combat, morale, victory",
          all(topics[key]["status"] == "verified" for key in (
              "research_mechanics", "production_prerequisites", "building_effects",
              "combat_mechanics", "morale", "victory_conditions")),
          str({key: topics[key]["status"] for key in required}))
    check("qualitative terrain, fortification and production topics carry uncertainty",
          all(topics[key]["status"] == "qualitative" and topics[key]["uncertainty"]
              for key in ("terrain_modifiers", "fortifications", "resource_production")),
          str(topics["fortifications"]))
    check("coverage reports unresolved gaps instead of inventing values",
          bool(gaps.get("building_costs")) and bool(gaps.get("research_costs")),
          str(sorted(gaps)))
    text = knowledge.text()
    check("knowledge base text is offline, labelled and lists statuses",
          "KNOWLEDGE BASE (offline)" in text and "COVERAGE BY TOPIC" in text
          and "UNRESOLVED GAPS" in text and "[UNKNOWN]" in text, text[:300])


# ------------------------------------------------------------- unified strategy

def test_unified_situation_and_briefings():
    cid = _seed_campaign()
    sit = strategy.build_situation(cid)
    check("situation integrates every intelligence system",
          {"objectives", "agreements", "military", "economy", "geography", "intel",
           "alerts", "historical_changes", "command_history", "army_progress"} <= set(sit),
          str(sorted(sit)))
    check("active agreement and objectives are present in the situation",
          len(sit["agreements"]) == 1 and sit["agreements"][0]["counterparty"] == "West Texas"
          and sit["objectives"]["desired_finish"] == "2nd place",
          str((sit["agreements"], sit["objectives"])))

    advice = strategy.unified_recommendations(cid, situation=sit)
    recs = advice["recommendations"]
    check("unified advice is advisory and merges several source systems",
          advice.get("advisory_only") is True and advice.get("action_taken") == "none"
          and len(recs) >= 8
          and len({rec["category"] for rec in recs}) >= 3
          and any("Economic" in rec["origin"] for rec in recs)
          and any("Geographic" in rec["origin"] for rec in recs),
          str((len(recs), sorted({rec["category"] for rec in recs}))))
    required_parts = ("objectives", "resources", "military_capabilities",
                      "diplomatic_restrictions", "intelligence_uncertainty")
    check("every recommendation considers objectives, resources, capabilities, diplomacy and uncertainty",
          all(all(rec["considerations"].get(key) for key in required_parts) for rec in recs)
          and all(all(label in rec["collective_check"] for label in (
              "Objectives:", "Resources:", "Capabilities:", "Diplomacy:",
              "Uncertainty:")) for rec in recs),
          str(recs[0].get("collective_check") if recs else "no recs"))
    check("recommendations are linked to objectives or labelled as generic",
          all(("Linked to your recorded objectives" in rec["considerations"]["objectives"]
               or "Not directly linked" in rec["considerations"]["objectives"])
              for rec in recs)
          and any("2nd place" in rec["considerations"]["objectives"] for rec in recs),
          str(recs[0]["considerations"]["objectives"]))
    check("recommendations state observed resource situation",
          all("observed" in rec["considerations"]["resources"].lower() for rec in recs),
          str(recs[0]["considerations"]["resources"]))
    check("recommendations state diplomatic restrictions from the agreement",
          all("West Texas" in rec["considerations"]["diplomatic_restrictions"]
              for rec in recs),
          str(recs[0]["considerations"]["diplomatic_restrictions"]))
    check("recommendations state intelligence uncertainty from stale/conflict/missing counts",
          all("stale record" in rec["considerations"]["intelligence_uncertainty"]
              and "open conflict" in rec["considerations"]["intelligence_uncertainty"]
              and "missing/outdated" in rec["considerations"]["intelligence_uncertainty"]
              for rec in recs),
          str(recs[0]["considerations"]["intelligence_uncertainty"]))
    check("priorities are ordered by priority then category and counts add up",
          sum(advice["counts"].values()) == len(recs)
          and [strategy._priority_rank(rec["priority"]) for rec in recs]
          == sorted(strategy._priority_rank(rec["priority"]) for rec in recs),
          str(advice["counts"]))

    # Guard test: inject a hostile recommendation from one module; the unified list
    # must respect the active agreement/instructions.
    original = advisor.advise
    try:
        advisor.advise = lambda *args, **kwargs: [{
            "priority": "High", "category": "Military", "title": "Strike West Texas",
            "evidence": "West Texas stack looks weak.", "action": "Attack West Texas now.",
            "benefit": "Quick gain", "risk": "Breaks agreement", "confidence": "Moderate",
            "stats": {}}]
        guarded = strategy.unified_recommendations(cid)
    finally:
        advisor.advise = original
    titles = [rec["title"] for rec in guarded["recommendations"]]
    check("unified advice guards hostile drafts against an active agreement",
          not any("Strike West Texas" in title for title in titles)
          and any("West Texas" in title for title in titles)
          and bool(guarded.get("guarded_conflicts")),
          str((titles[:5], guarded.get("guarded_conflicts"))))
    check("guarded recommendation explains the diplomatic restriction",
          any("agreement" in rec["considerations"]["diplomatic_restrictions"].lower()
              for rec in guarded["recommendations"]),
          str(guarded["recommendations"][0].get("considerations")))

    # Duplicate advice collapses into one entry.
    try:
        advisor.advise = lambda *args, **kwargs: [
            {"priority": "Medium", "category": "Economy", "title": "Same advice",
             "evidence": "Same evidence " * 10, "action": "Do it", "benefit": "", "risk": "",
             "confidence": "Moderate", "stats": {}},
            {"priority": "High", "category": "Economy", "title": "Same advice",
             "evidence": "Same evidence " * 10, "action": "Do it", "benefit": "", "risk": "",
             "confidence": "Moderate", "stats": {}},
        ]
        deduped = strategy.unified_recommendations(cid)
    finally:
        advisor.advise = original
    same = [rec for rec in deduped["recommendations"] if rec["title"] == "Same advice"]
    check("duplicate recommendations are merged and keep the higher priority",
          len(same) == 1 and same[0]["priority"] == "High", str(same))

    # Briefing modes.
    briefings = {level: strategy.briefing(cid, level=level, situation=sit)
                 for level in ("short", "medium", "detailed")}
    check("briefing supports short, medium and detailed modes",
          all(briefings[level]["level"] == level for level in briefings)
          and len(briefings["short"]["text"]) < len(briefings["medium"]["text"])
          < len(briefings["detailed"]["text"]),
          str({level: len(item["text"]) for level, item in briefings.items()}))
    check("briefing returns every required strategic section",
          {"objectives", "progress", "agreements", "military_readiness",
           "economic_sustainability", "territorial_vulnerabilities", "observed_threats",
           "upcoming_risks", "priorities", "missing_information"} <= set(briefings["medium"]),
          str(sorted(briefings["medium"])))
    check("briefing data reflects player objectives and active agreements",
          briefings["medium"]["objectives"]["desired_finish"] == "2nd place"
          and len(briefings["medium"]["agreements"]) == 1
          and briefings["medium"]["progress"]["desired_finish"] == "2nd place",
          str(briefings["medium"]["progress"]))
    medium = briefings["medium"]["text"]
    detailed = briefings["detailed"]["text"]
    check("medium briefing shows the required headings and objective content",
          all(heading in medium for heading in (
              "CURRENT OBJECTIVES", "PROGRESS TOWARD DESIRED FINISH", "ACTIVE AGREEMENTS",
              "MILITARY READINESS", "ECONOMIC SUSTAINABILITY",
              "TERRITORIAL VULNERABILITIES", "OBSERVED THREATS", "UPCOMING RISKS",
              "RECOMMENDED PRIORITIES", "MISSING INFORMATION", "2nd place", "West Texas")),
          medium[:400])
    check("detailed briefing adds supporting evidence and uncertainty notes",
          len(detailed) > len(medium) * 2
          and "Collective check:" in detailed
          and "SUPPORTING DETAIL" in detailed
          and "advisory" in detailed.lower()
          and "West Texas" in detailed,
          str(len(detailed)))
    check("briefing states that victory progress is measured only from observed records",
          "progress cannot be measured" in briefings["medium"]["progress"]["headline"].lower()
          or "observed" in briefings["medium"]["progress"]["headline"].lower(),
          briefings["medium"]["progress"]["headline"])

    # Consolidated intelligence requests.
    requests = strategy.recon_requests(cid, situation=sit)
    rows = requests["requests"]
    check("reconnaissance requests are capped to avoid overwhelming the player",
          len(rows) <= strategy.MAX_REQUESTS and requests["max_requests"] == strategy.MAX_REQUESTS,
          str(len(rows)))
    counts = {}
    for item in rows:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    check("at most two requests are kept per category",
          all(count <= strategy.MAX_PER_REQUEST_CATEGORY for count in counts.values()),
          str(counts))
    check("requests are consolidated with deferred low-value items counted",
          requests["total_considered"] >= len(rows)
          and requests["collapsed_or_deferred"]
          == requests["total_considered"] - len(rows),
          str((requests["total_considered"], len(rows), requests["collapsed_or_deferred"])))
    check("every request names a manual panel, area, action, reason and priority",
          all(item.get("panel") and item.get("area") and item.get("action")
              and item.get("why") and item.get("priority")
              and "manual" in str(item.get("automation", "")).lower()
              and item.get("advisory_only") is True for item in rows),
          str(rows[0] if rows else "none"))
    check("request usefulness scores are ordered high to low",
          [item["strategic_score"] for item in rows]
          == sorted((item["strategic_score"] for item in rows), reverse=True),
          str([item.get("strategic_score") for item in rows]))
    req_text = strategy.requests_text(requests)
    check("requests text explains consolidated limits and manual work",
          "CONSOLIDATED INTELLIGENCE REQUESTS" in req_text
          and "manual" in req_text.lower() and "Why it matters" in req_text,
          req_text[:260])

    ctx = strategy.advisor_context(cid, "What should I do about West Texas?")
    check("advisor context combines existing context with unified strategic assessment",
          "CAMPAIGN COMMAND CENTER" in ctx and "UNIFIED STRATEGIC ASSESSMENT" in ctx
          and "West Texas" in ctx and "advisory" in ctx.lower(),
          ctx[:300])
    summary = strategy.summary(cid)
    check("summary provides counts without side effects",
          summary.get("agreements") == 1 and "Priorities:" in summary.get("text", "")
          and "Requests:" in summary.get("text", "") and summary.get("priorities", 0) >= 5,
          str(summary))


# ---------------------------------------------------------- integrity audit

def test_integrity_audit_is_read_only_and_detects_problems():
    cid = _fresh("lwc_integrity_blank_")
    clean = integrity.audit(cid)
    check("clean campaign passes the read-only integrity audit",
          clean["read_only"] is True and clean["preserved_evidence"] is True
          and clean["deleted"] == 0 and clean["modified"] == 0
          and clean["database_ok"] is True and clean["status"] == "clean"
          and len(clean["categories"]) == 10,
          str((clean["status"], clean["total_issues"])))
    check("clean audit has all required categories",
          {cat["key"] for cat in clean["categories"]} == set(integrity.CATEGORY_LABELS),
          str([cat["key"] for cat in clean["categories"]]))

    cid = _fresh("lwc_integrity_injected_")
    now = "2026-12-17T00:00:00+00:00"
    insert_intel = ("INSERT INTO intel_record (campaign_id, category, kind, subject, attribute, "
                    "value, confidence, evidence_class, confirmed, stale, observed_at, source, screen) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)")
    with db.connect() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        for _ in range(2):
            conn.execute(
                "INSERT INTO command_agreement (campaign_id, kind, counterparty, terms, "
                "agreed_position, conditions_invalidate, official_status, confirmation, status, "
                "created_at, updated_at, revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,1)",
                (cid, "non_aggression", "Dup Partner", "", "Duplicate position", "",
                 "unknown", "player_confirmed", "active", now, now))
        conn.execute(insert_intel, (cid, "province", "province", "Old Town", "morale",
                                    "70", 0.9, "ocr", 0, 1, "2020-01-01T00:00:00+00:00",
                                    "test", "province_admin"))
        conn.execute(insert_intel, (cid, "province", "province", "Fuzzy Town", "morale",
                                    "45", 0.3, "ocr", 0, 0, now, "test", "province_admin"))
        conn.execute(insert_intel, (999999, "province", "province", "Orphan", "morale",
                                    "50", 0.9, "ocr", 0, 0, now, "test", "province_admin"))
        conn.execute(insert_intel, (cid, "diplomacy", "diplomacy", "Homepage", "text",
                                    "Sign in - Call of War homepage", 0.9, "ocr", 0, 0, now,
                                    "browser", "homepage"))
        conn.execute(
            "INSERT INTO intel_conflict (campaign_id, kind, subject, attribute, confirmed_value, "
            "new_value, confidence, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (cid, "province", "Topeka", "morale", "80", "40", 0.7, "open", now))
        conn.execute(
            "INSERT INTO geo_relation (campaign_id, from_key, to_key, dx, dy, first_seen_at, "
            "last_observed_at) VALUES (?,?,?,?,?,?,?)",
            (cid, "topeka", "topeka", 1.0, 1.0, now, now))
        conn.execute(
            "INSERT INTO econ_metric (campaign_id, kind, subject, attribute, value, confidence, "
            "confirmed, first_seen_at, last_observed_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (cid, "resource_stockpile", "unobtainium", "stockpile", "999", 0.9, 0, now, now,
             now, now))
        conn.execute(
            "INSERT INTO military_army (campaign_id, track_key, source_kind, army_id, name, side, "
            "side_basis, confirmed, last_seen_at, first_seen_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, "counter:1", "map_counter", "1", "Suspicious counter", "hostile", "", 0,
             now, now, now, now))

    def row_counts():
        tables = ("intel_record", "intel_conflict", "geo_relation", "econ_metric",
                  "military_army", "command_agreement")
        with db.connect() as conn:
            return {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in tables}

    before = row_counts()
    report = integrity.audit(cid)
    after = row_counts()
    by_key = {cat["key"]: cat for cat in report["categories"]}
    check("audit stays read-only and preserves every injected row",
          report["read_only"] is True and report["preserved_evidence"] is True
          and report["deleted"] == 0 and report["modified"] == 0 and before == after,
          str((before, after, report["deleted"], report["modified"])))
    check("duplicates are reported with row evidence",
          by_key["duplicates"]["count"] >= 1
          and any("Duplicate" in item["detail"] for item in by_key["duplicates"]["items"]),
          str(by_key["duplicates"]["items"][:1]))
    check("wrong campaign associations are reported",
          by_key["campaign_associations"]["count"] >= 1
          and any(item["table"] == "intel_record" for item in
                  by_key["campaign_associations"]["items"]),
          str(by_key["campaign_associations"]["items"][:2]))
    check("open conflicts are reported",
          by_key["conflicts"]["count"] >= 1
          and any("80" in item["evidence"] for item in by_key["conflicts"]["items"]),
          str(by_key["conflicts"]["items"]))
    check("stale information is reported",
          by_key["stale"]["count"] >= 1
          and any("Old Town" in item["detail"] for item in by_key["stale"]["items"]),
          str(by_key["stale"]["items"][:2]))
    check("low-confidence OCR reads are reported",
          by_key["ocr_quality"]["count"] >= 1
          and any("Fuzzy Town" in item["detail"] for item in by_key["ocr_quality"]["items"]),
          str(by_key["ocr_quality"]["items"][:2]))
    check("invalid geographic assumptions are reported",
          by_key["geographic_assumptions"]["count"] >= 1
          and any("itself" in item["detail"] for item in
                  by_key["geographic_assumptions"]["items"]),
          str(by_key["geographic_assumptions"]["items"][:2]))
    check("incorrect resource identities are reported",
          by_key["resource_identities"]["count"] >= 1
          and any("unobtainium" in item["detail"] for item in
                  by_key["resource_identities"]["items"]),
          str(by_key["resource_identities"]["items"][:2]))
    check("unsupported military assumptions are reported",
          by_key["military_assumptions"]["count"] >= 1
          and any("Suspicious counter" in item["detail"] for item in
                  by_key["military_assumptions"]["items"]),
          str(by_key["military_assumptions"]["items"][:2]))
    check("homepage/browser contamination is reported",
          by_key["browser_contamination"]["count"] >= 1
          and any("Homepage" in item["detail"] for item in
                  by_key["browser_contamination"]["items"]),
          str(by_key["browser_contamination"]["items"][:2]))
    check("audit marks review needed and keeps database integrity ok",
          report["status"] == "review needed" and report["total_issues"] >= 9
          and report["database_ok"] is True,
          str((report["status"], report["total_issues"])))
    check("all finding evidence stays readable and nothing is silently deleted",
          all(cat["read_only"] is True and cat["action"] for cat in report["categories"])
          and all(item.get("evidence") for cat in report["categories"]
                  for item in cat["items"]),
          "missing evidence or action")
    text = integrity.audit_text(cid, data=report)
    check("integrity report states read-only status and manual actions",
          "READ-ONLY" in text.upper() and "Nothing is deleted" in text
          and "review needed" in text.lower(),
          text[:260])


# ------------------------------------------------------- real gameplay evidence

def test_real_gameplay_evidence_is_not_overclaimed():
    cid = _fresh("lwc_evidence_")
    ev = gameplay_evidence.audit()
    check("real evidence audit finds the recorded real game images",
          ev["real_images_found"] >= 13
          and "not evidence of real gameplay accuracy" in ev["synthetic_checks_note"].lower(),
          str(ev["real_images_found"]))
    check("validated, partial and unvalidated systems are separated",
          len(ev["validated_real"]) >= 1 and len(ev["partially_validated_real"]) >= 1
          and len(ev["not_validated_real"]) >= 1
          and "strategic_map_top_bar" in ev["validated_real"]
          and "individual_army_information_panel" in ev["not_validated_real"]
          and "strategic_map_geometry" in ev["partially_validated_real"],
          str((len(ev["validated_real"]), len(ev["not_validated_real"]))))
    check("interface screenshots are counted separately from gameplay proof",
          ev["interface_screenshots"]["count"] > 0
          and "not real gameplay" in str(ev["interface_screenshots"].get("note", "")).lower(),
          str(ev.get("interface_screenshots")))
    check("unclassified and missing evidence counts are reported honestly",
          isinstance(ev.get("unclassified_real_images"), list)
          and isinstance(ev.get("missing_evidence"), list),
          str((ev.get("unclassified_real_images"), ev.get("missing_evidence"))))
    plan = gameplay_evidence.validation_plan(cid)
    check("guided validation session is manual only",
          plan["advisory_only"] is True and plan.get("automation") == "none"
          and "manual navigation only" in plan["text"].lower()
          and all("manual" in str(step.get("automation", "")).lower()
                  for step in plan["steps"]),
          str(plan.get("automation")))
    steps = plan["steps"]
    ids = {step["id"] for step in steps}
    check("validation covers army panels, economic queues, diplomacy, province admin, stock market and map zooms",
          {"army_information_panels", "economic_queues", "diplomacy_panel",
           "province_administration", "stock_market", "map_zoom_levels"}.issubset(ids),
          str(sorted(ids)))
    check("outstanding required steps are counted and prioritised",
          plan["outstanding"] >= 1 and plan["required_total"] >= plan["outstanding"]
          and all(step.get("priority") for step in steps)
          and all(step.get("panels") for step in steps),
          str((plan["outstanding"], plan["required_total"])))
    for step in steps:
        if step["id"] == "army_information_panels":
            check("individual Army Information panel is marked missing on real gameplay",
                  step["status"] == "missing" and step["required"] is True,
                  str(step))
        if step["id"] == "map_zoom_levels":
            check("map zoom coverage is marked partial because only two zoom views exist",
                  step["status"] == "partial",
                  str((step["status"], step.get("evidence_available"))))
    check("validation text never claims synthetic tests prove real accuracy",
          "GUIDED REAL-GAMEPLAY VALIDATION SESSION" in plan["text"]
          and "Synthetic" in plan["text"]
          and "not evidence of real gameplay accuracy" in plan["text"].lower(),
          plan["text"][:260])
    audit_text = gameplay_evidence.audit_text(ev)
    check("evidence audit text reports real and interface screenshots separately",
          "REAL GAMEPLAY EVIDENCE AUDIT" in audit_text
          and "NOT VALIDATED" in audit_text.upper(),
          audit_text[:260])
    army = gameplay_evidence.evaluate_real_army_panels()
    check("real Army panel evaluation can report zero real samples without pretending",
          "found" in army and army["found"] == 0,
          str(army))


# ----------------------------------------------------------------- reliability

def test_reliability_helpers_and_recovery():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_reliability_")
    db.init_db()
    cid = db.create_campaign("Reliability test", "call_of_war")
    proc = reliability.process_stats()
    check("process stats read CPU, working set and thread counts",
          proc.get("working_set_mb") is not None and proc["working_set_mb"] > 0
          and proc.get("cpu_seconds") is not None and proc.get("threads", 0) >= 1,
          str(proc))
    gpu = reliability.gpu_usage()
    check("GPU audit returns a structured optional reading",
          "available" in gpu and "source" in gpu and "note" in gpu, str(gpu))

    db.backup_database(keep=5)
    recovery = reliability.verify_backup_recovery()
    check("backup recovery restores a copy and checks integrity and row counts",
          recovery["ok"] is True and recovery["restored_copy_integrity_ok"] is True
          and recovery["source_integrity_ok"] is True and recovery["counts_match"] is True
          and recovery["seconds"] >= 0,
          str(recovery))
    db_info = reliability.database_audit()
    check("database audit reports schema, integrity, size and row counts",
          db_info["integrity_ok"] is True and db_info["schema_version"] == "9"
          and db_info["size_mb"] > 0 and db_info["tables"].get("campaign") >= 1
          and db_info["tables"].get("unit") == 169 and db_info.get("backups", {}).get("count", 0) >= 1,
          str((db_info.get("size_mb"), db_info.get("tables", {}).get("unit"))))

    captures = Path(tempfile.mkdtemp(prefix="lwc_ret_caps_"))
    recordings = Path(tempfile.mkdtemp(prefix="lwc_ret_rec_"))
    for index in range(3):
        (captures / f"cap-{index}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    before = sorted(path.name for path in captures.iterdir())
    retention = reliability.retention_audit(captures_dir=captures, recordings_dir=recordings)
    check("retention audit reports bounded captures without deleting anything",
          retention["captures"]["files"] == 3 and retention["captures"]["limit"] == 120
          and retention["captures"]["above_limit_count"] == 0
          and sorted(path.name for path in captures.iterdir()) == before
          and retention["captures"]["policy"],
          str(retention["captures"]))
    check("recording retention is a preview with manual cleanup",
          "preview" in str(retention["recordings"].get("policy", "")).lower()
          and "candidates" in retention["recordings"],
          str(retention["recordings"]))

    log_path = Path(reliability.errors_audit()["log_path"])
    log_path.write_text("2026-12-17 10:00:00 ERROR sample failure\n"
                        "Traceback (most recent call last):\n  boom\n",
                        encoding="utf-8")
    errors = reliability.errors_audit()
    check("error audit counts error and traceback lines locally",
          errors["exists"] is True and errors["error_lines"] >= 1
          and errors["traceback_lines"] >= 1 and errors["samples"],
          str(errors))

    retry = reliability.services_audit()
    check("services audit sees the current thread and no duplicate lwc services",
          retry["thread_count"] >= 1 and isinstance(retry["duplicate_named_services"], dict)
          and "monitor_note" in retry, str(retry["thread_count"]))
    report = reliability.audit(include_gpu=True)
    text = reliability.audit_text(report)
    check("combined audit text covers performance, database, retention, services and errors",
          all(heading in text for heading in (
              "PERFORMANCE AND STABILITY AUDIT", "DATABASE",
              "SCREENSHOT AND RECORDING RETENTION",
              "BACKGROUND SERVICES AND THREADS", "ERROR HANDLING LOG")),
          text[:260])
    check("lightweight monitoring note is preserved",
          "lightweight" in str(report.get("lightweight_monitoring", {}).get("note", "")).lower()
          or "monitoring" in str(report.get("note", "")).lower(),
          str(report.get("lightweight_monitoring")))


# ------------------------------------------------------------------------- UI

def test_unified_briefing_ui_and_sidebar():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_brief_ui_")
    db.init_db()
    from lwc.ui.app import CabinetApp
    app = CabinetApp()
    app.withdraw()
    _pump(app, 0.4)
    bc = app.briefing_center
    sidebar = app.workspace_sidebar
    try:
        cid = app.campaign_id
        command.save_profile(cid, {
            "desired_finish": "2nd place",
            "short_term_objectives": "Secure Topeka",
        })
        command.add_agreement(cid, "non_aggression", "West Texas", terms="No attacks.")
        app.open_briefing(0)
        _pump(app, 0.2)

        tabs = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        check("Strategic Briefing is appended as tab 14 and existing tabs stay in place",
              len(tabs) >= 15 and "Strategic Briefing" in tabs[14]
              and "Economic Intelligence" in tabs[13]
              and "Campaign Command Center" in tabs[10],
              str(tabs))
        subtabs = [bc.tabs.tab(i, "text") for i in range(bc.tabs.index("end"))]
        check("Briefing center exposes all unified sections",
              len(subtabs) == 8
              and all(label in " ".join(subtabs) for label in (
                  "Campaign Briefing", "Strategic Priorities", "Important Alerts",
                  "Intelligence Requests", "Detailed Info", "Data Integrity",
                  "Guided Validation", "Knowledge Base")),
              str(subtabs))

        def buttons(widget):
            found = {}

            def walk(node):
                for child in node.winfo_children():
                    try:
                        if child.winfo_class() == "TButton":
                            found[child.cget("text")] = child
                    except Exception:          # noqa: BLE001
                        pass
                    walk(child)
            walk(widget)
            return found

        sidebar_buttons = buttons(sidebar)
        wanted_sidebar = ("Ask advisor", "Campaign briefing", "Strategic priorities",
                          "Important alerts", "Intelligence requests", "Detailed info")
        check("sidebar gives direct access to advisor, briefing, priorities, alerts, requests and details",
              all(label in sidebar_buttons for label in wanted_sidebar),
              str(sorted(sidebar_buttons)))
        check("sidebar keeps the existing tool shortcuts",
              all(label in sidebar_buttons for label in (
                  "Open Command Center", "Briefing", "Military", "Guided panels",
                  "Army assessment", "Economic intel")),
              str(sorted(sidebar_buttons)))
        bc_buttons = buttons(bc)
        check("briefing center has level buttons and an Ask advisor shortcut",
              all(label in bc_buttons for label in (
                  "Short", "Medium", "Detailed", "Ask advisor", "Refresh",
                  "Run integrity audit (read-only)", "Guided session")),
              str(sorted(bc_buttons)))

        check("briefing UI starts from the app tab when opened",
              app.notebook.index("current") == 14 and bc.tabs.index("current") == 0,
              str((app.notebook.index("current"), bc.tabs.index("current"))))
        lengths = {}
        for level in ("short", "medium", "detailed"):
            bc.set_level(level)
            _pump(app, 0.03)
            lengths[level] = len(bc.briefing_text.get("1.0", "end").strip())
        check("short, medium and detailed buttons change the briefing text",
              lengths["short"] < lengths["medium"] < lengths["detailed"],
              str(lengths))
        medium_text = bc.briefing_text.get("1.0", "end")
        bc.set_level("medium")
        medium_text = bc.briefing_text.get("1.0", "end")
        check("briefing UI shows required section headings",
              all(heading in medium_text for heading in (
                  "CURRENT OBJECTIVES", "PROGRESS TOWARD DESIRED FINISH", "ACTIVE AGREEMENTS",
                  "MILITARY READINESS", "ECONOMIC SUSTAINABILITY",
                  "TERRITORIAL VULNERABILITIES", "OBSERVED THREATS",
                  "UPCOMING RISKS", "RECOMMENDED PRIORITIES", "MISSING INFORMATION")),
              medium_text[:300])
        check("detailed info tab shows the full detailed briefing",
              "DETAILED BRIEFING" in bc.details_text.get("1.0", "end")
              and "Collective check:" in bc.details_text.get("1.0", "end")
              and "SUPPORTING DETAIL" in bc.details_text.get("1.0", "end"),
              bc.details_text.get("1.0", "end")[:160])

        priority_rows = bc.priorities_tree.get_children()
        check("priorities tree lists unified recommendations",
              len(priority_rows) >= 5 and bc.summary_label.cget("text").startswith("Priorities:"),
              str(len(priority_rows)))
        bc.priorities_tree.selection_set(priority_rows[0])
        _pump(app, 0.05)
        priority_text = bc.priorities_text.get("1.0", "end")
        check("priority detail shows integrated origin and the five strategic checks",
              "COLLECTIVE STRATEGIC CHECK" in priority_text
              and all(label in priority_text for label in (
                  "Objectives:", "Available resources:", "Military capabilities:",
                  "Diplomatic restrictions:", "Intelligence uncertainty:")),
              priority_text[:260])

        request_rows = bc.requests_tree.get_children()
        check("requests tree is short and tells where to look manually",
              len(request_rows) <= strategy.MAX_REQUESTS
              and "consolidated" in bc.requests_status.cget("text").lower()
              and all(bc.requests_tree.item(row, "values")[2]
                      and bc.requests_tree.item(row, "values")[3]
                      and bc.requests_tree.item(row, "values")[5]
                      for row in request_rows),
              bc.requests_status.cget("text"))
        if request_rows:
            bc.requests_tree.selection_set(request_rows[0])
            _pump(app, 0.05)
            detail = bc.requests_text.get("1.0", "end")
            check("request detail gives panel, area, reason and usefulness",
                  "Open:" in detail and "Area / target:" in detail
                  and "Why it matters:" in detail and "Usefulness score:" in detail,
                  detail[:220])

        check("integrity tab shows read-only clean status on the fresh campaign",
              "CLEAN" in bc.integrity_status.cget("text")
              and "Deleted: 0" in bc.integrity_status.cget("text")
              and len(bc.integrity_tree.get_children()) == 10,
              bc.integrity_status.cget("text"))
        bc.run_integrity_audit()
        _pump(app, 0.05)
        check("integrity audit button keeps read-only guarantees visible",
              bc._integrity.get("read_only") is True
              and "Deleted: 0" in bc.integrity_status.cget("text")
              and "Read-only" in bc.integrity_text.get("1.0", "end")
              or "READ-ONLY" in bc.integrity_text.get("1.0", "end").upper(),
              bc.integrity_status.cget("text"))

        validation = bc.validation_text.get("1.0", "end")
        check("guided validation tab explains manual steps and real evidence limits",
              "GUIDED REAL-GAMEPLAY VALIDATION SESSION" in validation
              and "Army Information" in validation
              and "manual" in validation.lower(),
              validation[:220])
        bc.show_validation(show_audit=True)
        _pump(app, 0.05)
        check("real evidence audit view separates real images from interface screenshots",
              "REAL GAMEPLAY EVIDENCE AUDIT" in bc.validation_text.get("1.0", "end")
              and "Interface screenshots" in bc.validation_text.get("1.0", "end"),
              bc.validation_text.get("1.0", "end")[:180])
        bc.show_validation(show_audit=False)
        knowledge_text = bc.knowledge_text.get("1.0", "end")
        check("knowledge base tab shows offline coverage, sources and gaps",
              "KNOWLEDGE BASE (offline)" in knowledge_text
              and "COVERAGE BY TOPIC" in knowledge_text
              and "UNRESOLVED GAPS" in knowledge_text
              and "verified" in bc.knowledge_status.cget("text"),
              bc.knowledge_status.cget("text"))

        # Sidebar shortcuts navigate to the right unified tabs.
        for label, expected in (("Campaign briefing", 0), ("Strategic priorities", 1),
                                ("Important alerts", 2), ("Intelligence requests", 3),
                                ("Detailed info", 4)):
            sidebar_buttons[label].invoke()
            _pump(app, 0.08)
            check(f"sidebar '{label}' opens the unified briefing section {expected}",
                  app.notebook.index("current") == 14
                  and bc.tabs.index("current") == expected,
                  str((app.notebook.index("current"), bc.tabs.index("current"))))
        sidebar_buttons["Ask advisor"].invoke()
        _pump(app, 0.05)
        check("sidebar Ask advisor opens the advisor tab",
              app.notebook.index("current") == 3,
              str(app.notebook.index("current")))

        app._set_workspace_mode(True)
        _pump(app, 0.1)
        check("workspace mode keeps the briefing tab visible with a short label",
              str(app.notebook.tab(14, "state")) == "normal"
              and "Brief" in app.notebook.tab(14, "text"),
              str((app.notebook.tab(14, "state"), app.notebook.tab(14, "text"))))
        app._set_workspace_mode(False)
        _pump(app, 0.05)

        services = reliability.services_audit(app=app)
        app_services = services.get("app_services") or {}
        check("no duplicate live worker or hotkey service runs while live mode is off",
              not app_services.get("duplicate_services")
              and app_services.get("live_workers", 0) == 0
              and app_services.get("hotkey_threads", 0) <= 1,
              str(app_services))
        check("briefing UI stays responsive after opening every section",
              len(bc.briefing_text.get("1.0", "end")) > 100
              and bc._situation is not None,
              "briefing empty")
    finally:
        app._on_close()


def main() -> int:
    for test in (test_offline_knowledge_base, test_unified_situation_and_briefings,
                 test_integrity_audit_is_read_only_and_detects_problems,
                 test_real_gameplay_evidence_is_not_overclaimed,
                 test_reliability_helpers_and_recovery, test_unified_briefing_ui_and_sidebar):
        try:
            test()
        except Exception as exc:           # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:15]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
