"""Checks for the Campaign Command Center, advisor intent and OCR protection."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc import advisor, analysis, command, db, intel  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def _fresh(prefix: str) -> int:
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix=prefix)
    db.init_db()
    return db.create_campaign("Test campaign", "call_of_war", nation="Test nation")


def _pump(app, seconds: float = 0.3):
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:                  # noqa: BLE001
            break
        time.sleep(0.02)


def test_profile_persistence_history_and_campaign_isolation():
    c1 = _fresh("lwc_cmd_profile_")
    c2 = db.create_campaign("Other campaign", "call_of_war", nation="Other")
    fields = {
        "desired_finish": "Second place",
        "victory_conditions": "Stay in the top two until the victory day",
        "short_term_objectives": "Capture Topeka and hold the river line",
        "long_term_objectives": "Secure a permanent seat in the winning coalition",
        "territorial_ambitions": "Take the western border provinces",
        "defensive_priorities": "Defend the capital and the oil hub",
        "economic_priorities": "Keep food and metal above zero",
        "military_priorities": "Build anti-tank cover before any offensive",
    }
    profile = command.save_profile(c1, fields)
    check("profile saves every objective field",
          all(profile[key] == value for key, value in fields.items()), str(profile))
    check("profile records timestamps and a revision",
          bool(profile.get("created_at")) and bool(profile.get("updated_at"))
          and profile.get("revision") == 1, str(profile))
    check("profile_has_content detects saved objectives", command.profile_has_content(profile))

    profile = command.save_instructions(c1, "Hold the western border and finish second.")
    check("instructions save as revision 1",
          profile["instructions_revision"] == 1
          and profile["instructions"] == "Hold the western border and finish second.",
          str(profile))
    profile = command.save_instructions(c1, "Hold the western border and finish second. "
                                           "Avoid attacking the western coalition.")
    check("instructions revision increments on change",
          profile["instructions_revision"] == 2, str(profile))
    profile = command.revoke_instructions(c1, "Talks ended")
    check("instructions can be revoked without deleting history",
          profile["instructions"] == "" and profile["instructions_revoked"] == 1,
          str(profile))
    revisions = command.instruction_revisions(c1)
    check("instruction revision history keeps old text",
          len(revisions) >= 3
          and any("western coalition" in (item["snapshot"].get("instructions") or "")
                  for item in revisions), str([r["action"] for r in revisions]))
    actions = [item["action"] for item in command.history(c1, limit=30)]
    check("history records profile and instruction changes",
          {"profile_updated", "instructions_revised", "instructions_revoked"} <= set(actions),
          str(actions))
    profile = command.save_instructions(c1, "Restored instruction")
    check("instructions can be restored after revoke",
          profile["instructions"] == "Restored instruction"
          and profile["instructions_revoked"] == 0, str(profile))

    other = command.get_profile(c2)
    check("campaigns keep separate objectives and instructions",
          not command.profile_has_content(other)
          and not other.get("instructions")
          and not command.agreements(c2)
          and not command.history(c2), str(other))
    command.save_profile(c2, {"desired_finish": "First place"})
    check("second campaign saves its own finish",
          command.get_profile(c1)["desired_finish"] == "Second place"
          and command.get_profile(c2)["desired_finish"] == "First place")
    try:
        command.save_profile(c1, {"not_a_field": "x"})
        rejected = False
    except ValueError:
        rejected = True
    check("unknown objective fields are rejected", rejected)


def test_agreements_official_status_expiry_and_history():
    c = _fresh("lwc_cmd_agreements_")
    intel.add(c, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                   "value": "peace", "confidence": 0.9}])
    for kind in command.AGREEMENT_KINDS:
        aid = command.add_agreement(c, kind, f"Country {kind}", terms="Test terms")
        row = next((item for item in command.agreements(c) if item["id"] == aid), None)
        check(f"agreement kind {kind} is stored",
              row is not None and row["kind"] == kind and row["player_confirmed"] is True,
              str(row))
    main_id = command.add_agreement(
        c, "Non-aggression agreement", "West Texas", terms="No attacks on either side.",
        agreed_position="They finish first, we finish second.",
        conditions_invalidate="Any attack on our border or a formal war declaration.",
        expires_at="2099-01-01")
    main = next(item for item in command.agreements(c) if item["id"] == main_id)
    check("player-confirmed agreement is separate from official in-game status",
          main["player_confirmed"] is True and main["official_status"] == "peace"
          and main["current_official_status"] == "peace"
          and main["status"] == "active", str(main))
    check("agreement keeps terms, finishing position and invalidation condition",
          main["terms"] == "No attacks on either side."
          and main["agreed_position"] == "They finish first, we finish second."
          and "attack" in main["conditions_invalidate"].lower(), str(main))

    updated = command.update_agreement(main_id, terms="Revised terms",
                                       agreed_position="Second place")
    check("agreement update keeps a revision and history",
          updated["terms"] == "Revised terms" and updated["revision"] >= 2
          and any(item["action"] == "updated" and item["entity_id"] == main_id
                  for item in command.history(c)), str(updated))

    expired_id = command.add_agreement(c, "ceasefire", "Oldland",
                                       expires_at="2020-01-01",
                                       conditions_invalidate="Any new attack.")
    expired = command.expire_due_agreements(c)
    old = next(item for item in command.agreements(c, include_inactive=True)
               if item["id"] == expired_id)
    check("agreements past their date become expired automatically",
          expired_id in expired and old["status"] == "expired"
          and old["id"] not in [item["id"] for item in command.agreements(c, status="active")],
          str(old))
    check("expiry is recorded in history",
          any(item["action"] == "expired" and item["entity_id"] == expired_id
              for item in command.history(c)))
    revoked_id = command.add_agreement(c, "alliance", "Oldland")
    revoked = command.revoke_agreement(revoked_id, "Alliance ended")
    check("revoking an agreement keeps it in history",
          revoked["status"] == "revoked"
          and any(item["action"] == "revoked" and item["entity_id"] == revoked_id
                  for item in command.history(c)), str(revoked))
    try:
        command.update_agreement(main_id, status="invalid")
        rejected = False
    except ValueError:
        rejected = True
    check("unknown agreement status is rejected", rejected)

    intel.add(c, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                   "value": "alliance", "confidence": 0.9}])
    result = command.evaluate_alerts(c)
    change = [item for item in result["alerts"] if item["kind"] == "diplomacy_change"
              and "West Texas" in item["title"]]
    check("official diplomacy change raises a diplomatic change alert",
          bool(change) and change[0]["verification"] == command.VERIFIED, str(result["alerts"]))
    main = next(item for item in command.agreements(c) if item["id"] == main_id)
    check("official status updates without changing player agreement status",
          main["current_official_status"] == "alliance" and main["status"] == "active"
          and main["player_confirmed"] is True, str(main))


def test_violations_verified_suspected_and_guard():
    c = _fresh("lwc_cmd_violation_")
    intel.add(c, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                   "value": "peace", "confidence": 0.9}])
    aid = command.add_agreement(
        c, "non_aggression", "West Texas", terms="No attacks.",
        conditions_invalidate="An attack on our border or a war declaration.")
    base_rec = {
        "priority": "High", "category": "Military",
        "title": "Favourable attack opportunity against West Texas",
        "evidence": "West Texas army is weak at Topeka.",
        "action": "Attack West Texas now and take Topeka.",
        "benefit": "Removes a threat.", "risk": "Costs units.", "confidence": "Moderate",
        "stats": {}, "sources": [],
    }
    result = command.evaluate_alerts(c)
    check("peaceful official status raises no violation",
          not result["verified_violations"] and not result["suspected_violations"],
          str(result["alerts"]))
    guarded, conflicts = command.guard_recommendations(c, [base_rec], return_conflicts=True)
    check("active agreement sets aside hostile draft advice",
          guarded[0]["title"] == "Keep your agreement with West Texas"
          and guarded[0]["priority"] == "Low"
          and guarded[0]["stats"].get("command_guarded") is True
          and "original_title" in guarded[0]["stats"], str(guarded[0]))
    check("guard keeps the original draft for audit",
          guarded[0]["stats"].get("original_title")
          == "Favourable attack opportunity against West Texas", str(guarded[0]["stats"]))
    check("guard reports a strategy conflict",
          bool(conflicts) and conflicts[0]["kind"] == "strategy_conflict", str(conflicts))
    command.apply_command_context(c, [base_rec])
    check("strategy conflict alert is stored",
          any(item["kind"] == "strategy_conflict"
              for item in command.alerts(c)), str(command.alerts(c)))

    # Hostile non-official report -> suspected violation, but the guard stays in force.
    intel.add(c, [{"kind": "espionage", "subject": "West Texas", "attribute": "report",
                   "value": "An attack on our border is planned.", "confidence": 0.5}])
    result = command.evaluate_alerts(c, recommendations=guarded)
    check("hostile report without official war is a suspected violation",
          len(result["suspected_violations"]) >= 1
          and not result["verified_violations"]
          and "SUSPECTED VIOLATION" == command.alert_label(result["suspected_violations"][0]),
          str(result["suspected_violations"]))
    check("suspected violation does not remove agreement protection",
          command.guard_recommendations(c, [base_rec])[0].get("command_note") is not None)

    # Low-confidence official war -> suspected, not verified.
    intel.add(c, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                   "value": "war", "confidence": 0.3}])
    result = command.evaluate_alerts(c, recommendations=guarded)
    war = [item for item in result["suspected_violations"] if "war" in item["detail"]]
    check("low-confidence official war is only a suspected violation",
          bool(war) and not result["verified_violations"], str(result["alerts"]))
    check("suspected war still protects the counterparty",
          command.guard_recommendations(c, [base_rec])[0].get("command_note") is not None)

    # High-confidence / confirmed official war -> verified violation; guard releases the target.
    intel.add(c, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                   "value": "war", "confidence": 0.95, "confirmed": True}])
    result = command.evaluate_alerts(c, recommendations=guarded)
    verified = [item for item in result["verified_violations"] if "West Texas" in item["title"]]
    check("confirmed official war is a verified violation",
          bool(verified) and "VERIFIED VIOLATION" == command.alert_label(verified[0])
          and "conditions" not in verified[0]["detail"].lower() or "attack" in verified[0]["detail"].lower(),
          str(result["verified_violations"]))
    check("violation detail states the invalidation condition",
          bool(verified) and "An attack on our border" in verified[0]["detail"],
          str(verified[:1]))
    after = command.guard_recommendations(c, [base_rec])
    check("verified violation allows hostile advice against that side",
          after[0]["title"] == base_rec["title"] and after[0]["priority"] == "High"
          and not after[0].get("command_note"), str(after[0]))
    other_rec = dict(base_rec, title="Attack Oldland", action="Attack Oldland now",
                     evidence="Oldland is weak.")
    check("a different nation is unaffected by the West Texas agreement",
          command.guard_recommendations(c, [other_rec])[0].get("command_note") is None)


def test_intel_corrections_and_ocr_protection():
    c = _fresh("lwc_cmd_intel_")
    rid = intel.manual_add(c, "province", "Topeka", "morale", "80%", numeric=80,
                           notes="Seen in province panel")
    row = next(item for item in intel.records(c, include_stale=True) if item["id"] == rid)
    check("manual intelligence is added as player-confirmed",
          row["status"] == "confirmed" and row["confirmed"] == 1
          and row["evidence_class"] == "manual", str(row))
    live = intel.add_live(c, [{"kind": "province", "subject": "Topeka",
                               "attribute": "morale", "value": "35%", "confidence": 0.7}])
    row = next(item for item in intel.records(c, include_stale=True) if item["id"] == rid)
    check("OCR does not overwrite player-confirmed intelligence",
          live["conflicts"] == 1 and row["value"] == "80%" and row["status"] == "confirmed",
          str((live, row)))
    check("OCR conflict is kept for the player to resolve",
          any(item["confirmed_record_id"] == rid
              for item in intel.conflicts(c)), str(intel.conflicts(c)))
    edited = intel.manual_edit(rid, value="75%", numeric=75, notes="Player correction")
    check("manual edit updates the record and keeps it confirmed",
          edited["value"] == "75%" and edited["numeric"] == 75
          and edited["status"] == "confirmed" and edited["confirmed"] == 1, str(edited))

    dispute_id = intel.manual_add(c, "diplomacy", "West Texas", "relation", "peace")
    disputed = intel.dispute(dispute_id, "Saw a war declaration")
    check("player can dispute intelligence",
          disputed["status"] == "disputed" and intel.display_status(disputed) == "disputed",
          str(disputed))
    live = intel.add_live(c, [{"kind": "diplomacy", "subject": "West Texas",
                               "attribute": "relation", "value": "war", "confidence": 0.8}])
    disputed_now = next(item for item in intel.records(c, include_stale=True)
                        if item["id"] == dispute_id)
    check("OCR cannot overwrite disputed intelligence",
          live["conflicts"] == 1 and disputed_now["value"] == "peace"
          and disputed_now["status"] == "disputed", str(disputed_now))
    retired = intel.retire(dispute_id, "Old information")
    check("player can retire intelligence",
          retired["status"] == "retired" and retired["stale"] == 1
          and intel.display_status(retired) == "retired", str(retired))
    before = [(item["id"], item["stale"], item["status"])
              for item in intel.records(c, include_stale=True)]
    intel.add_live(c, [{"kind": "diplomacy", "subject": "West Texas",
                        "attribute": "relation", "value": "peace", "confidence": 0.8}])
    after = [(item["id"], item["stale"], item["status"])
             for item in intel.records(c, include_stale=True)]
    retired_now = next(item for item in intel.records(c, include_stale=True)
                       if item["id"] == dispute_id)
    check("retired intelligence is never revived or overwritten by OCR",
          retired_now["stale"] == 1 and retired_now["status"] == "retired"
          and all(entry in after for entry in before), str((before, after)))

    # OCR observations also leave Command Center objectives and agreements untouched.
    command.save_profile(c, {"short_term_objectives": "Capture Topeka",
                             "desired_finish": "Second place"})
    command.add_agreement(c, "non_aggression", "West Texas", terms="No attacks.")
    history_before = len(command.history(c))
    intel.add_live(c, [{"kind": "diplomacy", "subject": "West Texas",
                        "attribute": "relation", "value": "war", "confidence": 0.9},
                       {"kind": "province", "subject": "Topeka",
                        "attribute": "morale", "value": "10%", "confidence": 0.8}])
    profile = command.get_profile(c)
    agreement = command.agreements(c)[0]
    check("OCR never overwrites objectives or player agreements",
          profile["short_term_objectives"] == "Capture Topeka"
          and agreement["status"] == "active" and agreement["player_confirmed"] is True
          and len(command.history(c)) == history_before, str(profile))


def test_objective_alerts_profile_conflict_and_instructions():
    c = _fresh("lwc_cmd_objectives_")
    command.save_profile(c, {
        "short_term_objectives": "Capture Topeka and hold the river line",
        "economic_priorities": "Build a food stockpile for the next offensive",
        "military_priorities": "Attack West Texas before they recover",
        "desired_finish": "Second place",
    })
    command.add_agreement(c, "non_aggression", "West Texas", terms="No attacks.")
    state = {
        "provinces": [{"name": "Topeka", "relation": "enemy", "owner": "West Texas"}],
        "resources": {"food": 0, "metal": 100},
    }
    result = command.evaluate_alerts(c, state=state)
    kinds = [(item["kind"], item["title"]) for item in result["alerts"]]
    check("objective against enemy-held province is flagged as difficult",
          any(kind == "objective" and "Topeka" in title and "difficult" in title
              for kind, title in kinds), str(kinds))
    check("economic objective with zero stock is flagged",
          any(kind == "objective" and "Food" in title and "zero" in title
              for kind, title in kinds), str(kinds))
    check("priority hostile to an agreement raises a strategy conflict",
          any(kind == "strategy_conflict" and "West Texas" in title
              for kind, title in kinds), str(kinds))
    check("missing intelligence raises an information request",
          any(kind == "information" for kind, title in kinds), str(kinds))

    intel.add(c, [{"kind": "province", "subject": "Topeka", "attribute": "morale",
                   "value": "80%", "numeric": 80}])
    result = command.evaluate_alerts(c, state=state, recommendations=[
        {"priority": "Low", "category": "Economy", "title": "Food is at zero",
         "evidence": "Food = 0", "action": "Pause construction", "benefit": "",
         "risk": "", "confidence": "High", "stats": {}}])
    check("economic objective alert persists after intelligence exists",
          any(item["kind"] == "objective" and "Food" in item["title"]
              for item in result["alerts"]), str(result["alerts"]))
    econ = "\n".join(command.economy_lines(c))
    check("economic advisor context includes campaign priorities and objective alerts",
          "CAMPAIGN ECONOMIC CONTEXT" in econ
          and "Build a food stockpile" in econ and "Food" in econ, econ[:300])

    other = _fresh("lwc_cmd_instruction_guard_")
    intel.add(other, [{"kind": "army", "subject": "West Texas", "attribute": "position",
                       "value": "Topeka", "confidence": 0.8}])
    command.save_instructions(
        other, "Avoid attacking West Texas while the diplomatic talks continue. "
               "Never recommend an offensive against them unless the agreement is violated.")
    rec = {"priority": "High", "category": "Military", "title": "Strike West Texas",
           "evidence": "West Texas stack is weak.", "action": "Attack West Texas now.",
           "benefit": "", "risk": "", "confidence": "Moderate", "stats": {}}
    guarded, conflicts = command.guard_recommendations(other, [rec], return_conflicts=True)
    check("campaign instructions alone protect a named side from hostile advice",
          guarded[0]["title"] == "Keep your agreement with West Texas"
          and guarded[0]["stats"].get("guarded_reason") == "instruction"
          and bool(conflicts), str(guarded[0]))
    command.apply_command_context(other, [rec])
    check("instruction conflict is stored as an alert",
          any(item["kind"] == "strategy_conflict" for item in command.alerts(other)),
          str(command.alerts(other)))

    # The example from the request: an agreement with a named coalition protects broadly
    # until the player lists its members.
    example = _fresh("lwc_cmd_example_")
    command.add_agreement(example, "finishing_position", "Western coalition",
                          terms="They finish first, we secure second place.",
                          conditions_invalidate="Aggression against either coalition.")
    command.save_instructions(
        example, "Our coalition has reached an agreement with the western coalition. "
                 "They intend to finish first, and we intend to secure second place. "
                 "Avoid recommending unnecessary aggression against them unless the "
                 "agreement is violated.")
    hostile = {"priority": "High", "category": "Military", "title": "Strike West Texas",
               "evidence": "Weak border stack.", "action": "Attack West Texas now.",
               "benefit": "", "risk": "", "confidence": "Moderate", "stats": {}}
    guarded = command.guard_recommendations(example, [hostile])
    check("coalition agreement sets aside hostile advice until members are known",
          guarded[0].get("command_note") is not None
          and "Western coalition" in guarded[0]["title"], str(guarded[0]))
    ctx = command.context_text(example)
    check("advisor context includes the player's own instructions",
          "CAMPAIGN COMMAND CENTER" in ctx and "western coalition" in ctx
          and "Advisory rules" in ctx, ctx[:300])


def _duel_units():
    infantry = {
        "generic_name": "Infantry", "unit_name": "Infantry Type 1932", "level": 1,
        "armor_class": "Unarmored", "hitpoints": 15.0,
        "combat": {"unarmored": {"attack": 3, "defense": 4.5},
                   "light_armor": {"attack": 1.5, "defense": 2.3},
                   "heavy_armor": {"attack": 1, "defense": 1.5}},
        "terrain": {"plains": {"strength_modifier": None}},
        "costs": {"food": 1100, "manpower": 950, "metal": 250, "cash": 800, "oil": 0},
    }
    tank = dict(infantry, generic_name="Heavy Tank", unit_name="Heavy Tank Type 1939",
                armor_class="HeavyArmor", hitpoints=30.0,
                combat={"unarmored": {"attack": 12, "defense": 9},
                        "light_armor": {"attack": 9, "defense": 8},
                        "heavy_armor": {"attack": 6, "defense": 7}})
    return [infantry, tank]


def test_advisor_and_analysis_respect_agreements_and_objectives():
    c = _fresh("lwc_cmd_advisor_")
    intel.add(c, [
        {"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
         "value": "peace", "confidence": 0.9},
        {"kind": "province", "subject": "Topeka", "attribute": "morale",
         "value": "80%", "numeric": 80},
    ])
    command.add_agreement(c, "non_aggression", "West Texas", terms="No attacks.",
                          agreed_position="They finish first, we finish second.")
    command.save_profile(c, {"desired_finish": "Second place",
                             "military_priorities": "Keep the peace on the western border"})
    command.save_instructions(
        c, "Our coalition has reached an agreement with the western coalition. "
           "They intend to finish first, and we intend to secure second place. "
           "Avoid recommending unnecessary aggression against them unless the agreement is violated.")
    recs = advisor.advise(c)
    titles = [item["title"] for item in recs]
    check("advisor rewrites border/pact advice that conflicts with an agreement",
          any("Keep your agreement with West Texas" in title for title in titles)
          and not any("Offer a right of way" in item["action"] for item in recs),
          str([(item["title"], item["action"][:50]) for item in recs]))
    check("advisor marks the rewritten recommendation as Command Center adjusted",
          any(item.get("command_note") == "Adjusted by the Campaign Command Center."
              for item in recs))
    context = advisor.context_for(c, "What should I do about West Texas?")
    check("advisor chat context includes objectives, instructions and agreement",
          "CAMPAIGN COMMAND CENTER" in context
          and "Second place" in context
          and "player-confirmed" in context
          and "official in-game status: peace" in context
          and "Advisory rules" in context, context[:500])
    check("advisor chat system prompt requires respect for player agreements",
          "agreement" in advisor.CHAT_SYSTEM.lower()
          and "verified violation" in advisor.CHAT_SYSTEM.lower())
    diplo = "\n".join(command.diplomacy_lines(c))
    check("diplomatic advisor context shows player agreement and official status",
          "YOUR AGREEMENTS" in diplo and "player-confirmed" in diplo
          and "official in-game status: peace" in diplo and "West Texas" in diplo,
          diplo[:300])

    units = _duel_units()
    state = {
        "armies": [
            {"owner": "Me", "relation": "self", "province": "Topeka", "confidence": 0.9,
             "observed_at": "2026-12-17T00:00:00+00:00",
             "units": [{"type": "Heavy Tank", "count": 9, "level": 1, "hp_percent": 100}]},
            {"owner": "West Texas", "relation": "enemy", "province": "Amarillo",
             "confidence": 0.9, "observed_at": "2026-12-17T00:00:00+00:00",
             "units": [{"type": "Infantry", "count": 1, "level": 1, "hp_percent": 100}]},
        ],
        "provinces": [{"name": "Topeka", "relation": "self", "morale": 80}],
        "resources": {"food": 1000, "metal": 1000},
        "diplomacy": [{"nation": "West Texas", "relation": "peace", "confidence": 0.9}],
    }
    raw = analysis.analyser(state, units, "Allies", {})
    raw_titles = [item["title"] for item in raw]
    check("analysis normally proposes an attack on the weak West Texas stack",
          any("Favourable attack opportunity against West Texas" in title
              for title in raw_titles), str(raw_titles))
    guarded = analysis.analyser(state, units, "Allies", {}, campaign_id=c)
    check("analysis with a campaign guards hostile advice against agreed nation",
          any(item["title"] == "Keep your agreement with West Texas"
              for item in guarded)
          and not any(item["title"] == "Favourable attack opportunity against West Texas"
                      and not item.get("command_note") for item in guarded),
          str([(item["title"], item["priority"]) for item in guarded]))

    intel.add(c, [{"kind": "diplomacy", "subject": "West Texas", "attribute": "relation",
                   "value": "war", "confidence": 0.95, "confirmed": True}])
    released = analysis.analyser(state, units, "Allies", {}, campaign_id=c)
    check("analysis releases the target after a verified agreement violation",
          any(item["title"] == "Favourable attack opportunity against West Texas"
              and not item.get("command_note") for item in released),
          str([(item["title"], item["priority"]) for item in released]))

    # A different campaign does not inherit the agreement or objectives.
    other = db.create_campaign("Fresh", "call_of_war")
    other_recs = advisor.advise(other)
    check("new campaign has no inherited agreement guard",
          not any(item.get("command_note") for item in other_recs)
          and not command.context_text(other), str(other_recs))


def test_command_center_ui_and_sidebar_access():
    os.environ["LWC_DATA_DIR"] = tempfile.mkdtemp(prefix="lwc_cmd_ui_")
    db.init_db()
    from lwc.ui.app import CabinetApp

    app = CabinetApp()
    app.withdraw()
    _pump(app, 0.4)
    cc = app.command_center
    sidebar = app.workspace_sidebar
    try:
        tabs = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        check("Campaign Command Center has its own notebook tab",
              len(tabs) >= 11 and "Campaign Command Center" in tabs[10], str(tabs))
        subtabs = [cc.tabs.tab(i, "text") for i in range(cc.tabs.index("end"))]
        check("Command Center has objectives, agreements, corrections and alerts sections",
              any("Objectives" in text for text in subtabs)
              and any("Agreements" in text for text in subtabs)
              and any("Intelligence" in text for text in subtabs)
              and any("Alerts" in text for text in subtabs), str(subtabs))
        check("compact sidebar has Command Center summary and buttons",
              hasattr(sidebar, "command_summary_label")
              and hasattr(sidebar, "command_alerts_label")
              and hasattr(sidebar, "refresh_command"))

        app._set_workspace_mode(True)
        _pump(app, 0.1)
        check("workspace mode keeps Command Center and sidebar accessible",
              str(app.notebook.tab(9, "state")) == "normal"
              and str(app.notebook.tab(10, "state")) == "normal")
        app.open_command_center(2)
        check("sidebar/navigation can open a Command Center section",
              app.notebook.index("current") == 10 and cc.tabs.index("current") == 2)

        cc._profile_vars["desired_finish"].set("2nd place")
        cc.instructions_text.insert(
            "1.0", "Our coalition has reached an agreement with the western coalition. "
                   "They intend to finish first, and we intend to secure second place. "
                   "Avoid recommending unnecessary aggression against them unless the "
                   "agreement is violated.")
        cc.save_profile()
        cc.save_instructions()
        _pump(app, 0.15)
        profile = command.get_profile(app.campaign_id)
        check("UI saves objectives and instructions to the active campaign",
              profile["desired_finish"] == "2nd place"
              and "western coalition" in profile["instructions"]
              and profile["instructions_revision"] == 1, str(profile))
        summary = sidebar.command_summary_label.cget("text")
        check("sidebar shows finish, instructions and active agreement count",
              "2nd place" in summary and "western coalition" in summary
              and "Active agreements: 0" in summary, summary)

        cc.agreement_kind_var.set(command.AGREEMENT_KINDS["non_aggression"])
        cc.agreement_cp_var.set("West Texas")
        cc.agreement_pos_var.set("They finish first, we finish second")
        cc.agreement_terms_var.set("No attacks on either side")
        cc.agreement_invalidate_var.set("Any attack on our border")
        cc.add_agreement()
        _pump(app, 0.15)
        agreements = command.agreements(app.campaign_id)
        check("UI records a player-confirmed agreement",
              len(agreements) == 1 and agreements[0]["counterparty"] == "West Texas"
              and agreements[0]["player_confirmed"] is True, str(agreements))
        check("agreement tree shows player agreement and official status separately",
              len(cc.agreement_tree.get_children()) == 1
              and "official" in " ".join(cc.agreement_tree["columns"]).lower())

        cc.intel_kind_var.set("diplomacy")
        cc.intel_subject_var.set("West Texas")
        cc.intel_attr_var.set("relation")
        cc.intel_value_var.set("peace")
        cc.intel_notes_var.set("Seen on diplomacy screen")
        cc.add_intel()
        _pump(app, 0.15)
        row = next(item for item in intel.records(app.campaign_id, include_stale=True)
                   if item["subject"] == "West Texas")
        check("UI adds manual intelligence as confirmed",
              row["status"] == "confirmed" and row["evidence_class"] == "manual", str(row))
        cc.intel_kind_var.set("diplomacy")
        cc.intel_subject_var.set("West Texas")
        cc.intel_attr_var.set("relation")
        cc.intel_value_var.set("war")
        cc.intel_notes_var.set("War declared")
        cc.add_intel()
        _pump(app, 0.2)
        check("UI war observation raises a verified violation in the sidebar",
              "VERIFIED VIOLATION" in sidebar.command_alerts_label.cget("text"),
              sidebar.command_alerts_label.cget("text"))
        check("alerts tree shows the violation and history tree shows revisions",
              len(cc.alerts_tree.get_children()) >= 1
              and len(cc.history_tree.get_children()) >= 1,
              str((len(cc.alerts_tree.get_children()), len(cc.history_tree.get_children()))))
        check("verified violation frees advice against that side",
              not any(item.get("command_note") for item in app.recommendations))

        # Saving objectives must not discard unsaved instruction text and vice versa.
        cc._profile_vars["desired_finish"].set("Second place updated")
        cc.save_profile()
        _pump(app, 0.1)
        check("saving objectives preserves the saved instructions",
              command.get_profile(app.campaign_id)["instructions"] == profile["instructions"])
        check("status line confirms advice was refreshed for the Command Center",
              "Command Center" in app.status_label.cget("text")
              or "Campaign objectives" in app.status_label.cget("text"),
              app.status_label.cget("text"))
        econ_text = app.economy_text.get("1.0", "end")
        diplo_text = app.diplo_text.get("1.0", "end")
        check("Economy and Diplomacy tabs show Command Center context",
              "CAMPAIGN ECONOMIC CONTEXT" in econ_text
              and "YOUR AGREEMENTS" in diplo_text
              and "West Texas" in diplo_text,
              str((econ_text[:80], diplo_text[:80])))
        context = advisor.context_for(app.campaign_id, "What is the plan?")
        check("chat question context includes Command Center intent",
              "CAMPAIGN COMMAND CENTER" in context
              and "western coalition" in context, context[:300])
    finally:
        try:
            app._on_close()
        except Exception:                  # noqa: BLE001
            pass


def main() -> int:
    for test in (test_profile_persistence_history_and_campaign_isolation,
                 test_agreements_official_status_expiry_and_history,
                 test_violations_verified_suspected_and_guard,
                 test_intel_corrections_and_ocr_protection,
                 test_objective_alerts_profile_conflict_and_instructions,
                 test_advisor_and_analysis_respect_agreements_and_objectives,
                 test_command_center_ui_and_sidebar_access):
        try:
            test()
        except Exception as exc:           # noqa: BLE001
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:20]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
