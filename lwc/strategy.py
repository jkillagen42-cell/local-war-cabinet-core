"""Unified strategic reasoning across all Local War Cabinet intelligence systems.

This module joins the Campaign Command Center, diplomacy, military, economy,
geography, combat assessments, production planning and historical observations
into one advisory picture. Every recommendation carries an explicit check of
objectives, resources, capabilities, diplomatic restrictions and uncertainty.
Nothing here sends input to the game.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import (advisor, army_detail, command, db, economy, geography, intel,
               military)

PRIORITY_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
PRIORITY_LABELS = ("Critical", "High", "Medium", "Low")
MAX_REQUESTS = 8
MAX_PER_REQUEST_CATEGORY = 2
BRIEFING_LEVELS = ("short", "medium", "detailed")


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _norm(value) -> str:
    return " ".join(str(value or "").split())


def _text(*parts) -> str:
    return " ".join(_norm(part) for part in parts if part).strip()


def _truncate(text: str, limit: int) -> str:
    text = _norm(text)
    return text if len(text) <= limit else text[:max(0, limit - 3)].rstrip() + "..."


def _safe(call, default):
    try:
        return call()
    except Exception:                         # noqa: BLE001 - one missing system must not break advice
        return default


def _priority_rank(value) -> int:
    return PRIORITY_ORDER.get(str(value or "Low"), 9)


def _priority_from_rank(rank: int) -> str:
    for label, order in PRIORITY_ORDER.items():
        if order == rank:
            return label
    return "Low"


# ---------------------------------------------------------------- situation

def build_situation(campaign_id: int, state: dict | None = None, path=None,
                    now: datetime | None = None) -> dict:
    """Collect the current picture from every intelligence system once."""
    moment = now or _now_dt()
    profile = _safe(lambda: command.get_profile(campaign_id, path=path), {}) or {}
    agreements_all = _safe(lambda: command.agreements(campaign_id, path=path), []) or []
    active_agreements = [item for item in agreements_all if item.get("status") == "active"]
    alerts = _safe(lambda: command.alerts(campaign_id, path=path), []) or []
    missing_intel = _safe(lambda: intel.missing(campaign_id, path=path), []) or []
    try:
        intel_rows = intel.records(campaign_id, include_stale=True, limit=4000, path=path)
    except Exception:                         # noqa: BLE001
        intel_rows = []
    intel_conflicts = _safe(lambda: intel.conflicts(campaign_id, path=path), []) or []
    intel_stats = {
        "records": len(intel_rows),
        "stale": sum(1 for row in intel_rows if row.get("stale")),
        "provisional": sum(1 for row in intel_rows if not row.get("confirmed")
                           and intel.display_status(row) == "provisional"),
        "confirmed": sum(1 for row in intel_rows if row.get("confirmed")),
        "open_conflicts": len(intel_conflicts),
        "missing_groups": [gap for gap in missing_intel if gap.get("state") != "fresh"],
        "completeness": _safe(lambda: intel.completeness(campaign_id, path=path), {}),
    }
    mil = _safe(lambda: military.briefing(campaign_id, state=state, path=path, now=moment), {}) or {}
    geo = _safe(lambda: geography.planning(campaign_id, state=state, path=path, now=moment), {}) or {}
    eco = _safe(lambda: economy.dashboard_state(campaign_id, state=state, path=path, now=moment),
                {}) or {}
    army_progress = _safe(lambda: army_detail.collection_progress(campaign_id, path=path), {}) or {}
    command_history = _safe(lambda: command.history(campaign_id, limit=10, path=path), []) or []
    return {
        "campaign_id": int(campaign_id),
        "generated_at": moment.replace(microsecond=0).isoformat(),
        "profile": profile,
        "objectives": mil.get("objectives") or {
            key: profile.get(key) or "" for key in command.PROFILE_FIELDS},
        "agreements": active_agreements,
        "all_agreements": agreements_all,
        "alerts": alerts,
        "intel": intel_stats,
        "military": mil,
        "geography": geo,
        "economy": eco,
        "army_progress": army_progress,
        "command_history": command_history,
        "historical_changes": mil.get("changes") or [],
    }


def _objective_text(situation: dict) -> str:
    objectives = situation.get("objectives") or {}
    return _text(*(objectives.get(key) for key in (
        "desired_finish", "victory_conditions", "short_term_objectives",
        "long_term_objectives", "territorial_ambitions", "defensive_priorities",
        "economic_priorities", "military_priorities")))


def _objective_words(situation: dict) -> set[str]:
    text = _objective_text(situation).casefold()
    words = {word.strip(".,;:!?()[]") for word in text.split()}
    return {word for word in words if len(word) >= 4 and word not in {
        "maintain", "protect", "secure", "keep", "with", "that", "this", "from",
        "have", "must", "avoid", "against", "while", "only", "into", "your"}}


def _considerations(situation: dict, rec: dict, origin: str) -> dict:
    """Explicit collective evaluation for one recommendation."""
    profile = situation.get("profile") or {}
    finish = _norm(profile.get("desired_finish"))
    objective_text = _objective_text(situation)
    rec_text = _text(rec.get("title"), rec.get("evidence"), rec.get("action")).casefold()
    words = _objective_words(situation)
    linked = bool(words) and any(word in rec_text for word in words)
    if finish and finish.casefold() in rec_text:
        linked = True
    if objective_text and not linked:
        # Category-level alignment with a recorded objective field.
        category = (rec.get("category") or "").casefold()
        field_map = {
            "defense": ("defensive_priorities", "territorial_ambitions"),
            "military": ("military_priorities",),
            "economy": ("economic_priorities",),
            "construction": ("economic_priorities", "defensive_priorities"),
            "infrastructure": ("economic_priorities",),
            "diplomacy": ("desired_finish", "victory_conditions"),
            "objectives": ("desired_finish", "victory_conditions"),
            "strategy": ("desired_finish", "victory_conditions"),
            "information": ("short_term_objectives", "long_term_objectives"),
        }
        linked = any(_norm(profile.get(key))
                     for key in field_map.get(category, ()))
    if not objective_text:
        objective_note = "No player objectives recorded; generic advice only. Set the Command Center."
    elif linked:
        objective_note = ("Linked to your recorded objectives"
                          + (f" (finish: {_truncate(finish, 100)})" if finish else "") + ".")
    else:
        objective_note = ("Not directly linked to a recorded objective; compare with your "
                          "Command Center before acting.")

    eco = situation.get("economy") or {}
    forecast = eco.get("forecast") or {}
    rstate = eco.get("resource_state") or {}
    observed_identities = [item for item in (rstate.get("identities") or {}).values()
                           if item.get("freshness") != "missing"]
    shortages = forecast.get("bottlenecks") or []
    if observed_identities:
        stocks = []
        for item in observed_identities[:6]:
            stock = item.get("stockpile")
            stocks.append(f"{item.get('label', item.get('identity'))}: "
                          f"{'observed' if stock is not None else 'not observed'}")
        resource_note = (f"Observed economic data for {len(observed_identities)}/"
                         f"{len(rstate.get('identities') or {})} identities; "
                         f"shortage warnings: {len(shortages)}. " + "; ".join(stocks) + ".")
        if shortages:
            resource_note += " Check affordability before spending."
    else:
        resource_note = ("No resource stockpiles observed yet; affordability is unknown. "
                         "Collect the resource overview before spending.")

    mil = situation.get("military") or {}
    friendly = mil.get("friendly_forces") or []
    hostile = mil.get("enemy_forces") or []
    other = mil.get("other_forces") or []
    threats = mil.get("threats") or []
    progress = situation.get("army_progress") or {}
    if friendly or hostile or other:
        capability_note = (f"Army memory: {len(friendly)} friendly, {len(hostile)} confirmed hostile, "
                           f"{len(other)} other/unconfirmed; {len(threats)} threat assessment(s); "
                           f"{progress.get('detailed_armies', 0)} detailed armies collected.")
        if progress.get("targets_collected", 0) < progress.get("targets_total", 4):
            capability_note += " Some compositions are missing; combat estimates stay uncertain."
    else:
        capability_note = ("No army observations yet; military capability is unknown. "
                           "Open Army Information panels for visible forces.")

    active = situation.get("agreements") or []
    guard_note = ""
    if (rec.get("stats") or {}).get("command_guarded"):
        guard_note = "; adjusted by the Command Center to respect an agreement"
    if active:
        partners = ", ".join(sorted({str(item.get("counterparty") or "partner")
                                     for item in active}))[:180]
        diplomacy_note = (f"{len(active)} active agreement(s): {partners}. "
                          "Protected sides are not valid hostile targets" + guard_note + ".")
    else:
        diplomacy_note = "No active agreements recorded" + guard_note + "."

    intel_stats = situation.get("intel") or {}
    confidence = rec.get("confidence") or "Unknown"
    uncertainty_bits = [f"confidence {confidence}"]
    if rec.get("missing"):
        uncertainty_bits.append("missing: " + _truncate(rec.get("missing"), 160))
    uncertainty_bits.append(f"{intel_stats.get('stale', 0)} stale record(s)")
    uncertainty_bits.append(f"{intel_stats.get('open_conflicts', 0)} open conflict(s)")
    uncertainty_bits.append(
        f"{len(intel_stats.get('missing_groups') or [])} intel group(s) missing/outdated")
    if intel_stats.get("provisional"):
        uncertainty_bits.append(f"{intel_stats.get('provisional')} provisional record(s)")
    uncertainty_note = "; ".join(uncertainty_bits) + "."
    return {
        "objectives": objective_note,
        "resources": resource_note,
        "military_capabilities": capability_note,
        "diplomatic_restrictions": diplomacy_note,
        "intelligence_uncertainty": uncertainty_note,
        "origin": origin,
    }


def _normalise_rec(raw: dict, origin: str) -> dict:
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    sources = raw.get("sources") if isinstance(raw.get("sources"), list) else []
    category = _norm(raw.get("category")) or origin
    return {
        "priority": raw.get("priority") if raw.get("priority") in PRIORITY_ORDER else "Low",
        "category": category,
        "title": _norm(raw.get("title")) or "Advisory item",
        "evidence": _norm(raw.get("evidence")),
        "action": _norm(raw.get("action")),
        "benefit": _norm(raw.get("benefit")),
        "risk": _norm(raw.get("risk")),
        "confidence": raw.get("confidence") or "Unknown",
        "stats": dict(stats),
        "sources": [str(item) for item in sources][:8],
        "missing": _norm(raw.get("missing")),
        "origin": origin,
        "basis": stats.get("basis") or "observed",
    }


def unified_recommendations(campaign_id: int, state: dict | None = None, path=None,
                            now: datetime | None = None,
                            situation: dict | None = None,
                            limit: int | None = None) -> dict:
    """One prioritised advice list with objective/resource/diplomacy checks."""
    sit = situation or build_situation(campaign_id, state=state, path=path, now=now)
    moment = now or _now_dt()
    raw: list[dict] = []
    for rec in _safe(lambda: advisor.advise(campaign_id, state=state, path=path), []) or []:
        raw.append(_normalise_rec(rec, "Historical observations & intelligence"))
    for rec in _safe(lambda: military.recommendations(campaign_id, state=state, path=path,
                                                      stale_after_hours=military.DEFAULT_STALE_HOURS),
                     []) or []:
        raw.append(_normalise_rec(rec, "Military & combat"))
    for rec in (sit.get("geography") or {}).get("recommendations") or []:
        raw.append(_normalise_rec(rec, "Geographic intelligence"))
    for rec in (sit.get("economy") or {}).get("recommendations") or []:
        raw.append(_normalise_rec(rec, "Economic intelligence"))

    # Adviser may already guard, but guard the unified list again so every
    # module's advice obeys the player's current agreements and instructions.
    guarded_conflicts: list[dict] = []
    if raw:
        guarded, conflicts = _safe(
            lambda: command.guard_recommendations(campaign_id, raw, state=state, path=path,
                                                  return_conflicts=True),
            (raw, []))
        raw = [dict(item) for item in guarded]
        guarded_conflicts = conflicts or []

    # Deduplicate by title and the first 120 characters of evidence, keeping the
    # highest priority and merging origins.
    merged: dict[str, dict] = {}
    for rec in raw:
        key = (_norm(rec["title"]).casefold() + "|" + _norm(rec["evidence"])[:120].casefold())
        if key in merged:
            existing = merged[key]
            if _priority_rank(rec["priority"]) < _priority_rank(existing["priority"]):
                existing["priority"] = rec["priority"]
            existing["origin"] = existing["origin"] + " + " + rec["origin"] \
                if rec["origin"] not in existing["origin"] else existing["origin"]
            continue
        merged[key] = rec
    items = list(merged.values())
    for rec in items:
        rec["considerations"] = _considerations(sit, rec, rec["origin"])
        rec["collective_check"] = "; ".join(
            f"{label}: {rec['considerations'][key]}" for label, key in (
                ("Objectives", "objectives"),
                ("Resources", "resources"),
                ("Capabilities", "military_capabilities"),
                ("Diplomacy", "diplomatic_restrictions"),
                ("Uncertainty", "intelligence_uncertainty")))
        # Surface the important warning when objectives or resources are unknown.
        if "No player objectives recorded" in rec["considerations"]["objectives"]:
            rec["missing"] = _text(rec.get("missing"),
                                   "player objectives not recorded in Command Center")
        if "No resource stockpiles observed" in rec["considerations"]["resources"]:
            rec["missing"] = _text(rec.get("missing"),
                                   "resource stockpile and production not observed")
    items.sort(key=lambda rec: (_priority_rank(rec["priority"]), rec["category"], rec["title"]))
    if limit is not None:
        items = items[:max(0, int(limit))]
    basis_counts: dict[str, int] = {}
    for rec in items:
        basis_counts[rec["basis"]] = basis_counts.get(rec["basis"], 0) + 1
    return {
        "campaign_id": int(campaign_id),
        "generated_at": moment.replace(microsecond=0).isoformat(),
        "recommendations": items,
        "guarded_conflicts": guarded_conflicts,
        "counts": {label: sum(1 for rec in items if rec["priority"] == label)
                   for label in PRIORITY_LABELS},
        "basis_counts": basis_counts,
        "advisory_only": True,
        "action_taken": "none",
        "note": ("Collective advisory assessment. Each item states how it relates to "
                 "objectives, resources, military capabilities, diplomatic restrictions "
                 "and intelligence uncertainty. Nothing is sent to the game."),
    }


# ----------------------------------------------------------- briefing sections

def _progress(situation: dict) -> dict:
    profile = situation.get("profile") or {}
    profile_data = situation.get("profile") or {}
    finish = _norm(profile.get("desired_finish"))
    geo = situation.get("geography") or {}
    vp_rows = geo.get("victory_point_locations") or []
    provinces = geo.get("provinces") or []
    risks = geo.get("risks_to_finish") or []
    objective_text = _objective_text(situation).casefold()
    mentioned = [item.get("province") for item in vp_rows
                 if item.get("province") and str(item.get("province")).casefold() in objective_text]
    by_territory: dict[str, float] = {}
    for row in vp_rows:
        territory = row.get("territory") or "unknown"
        by_territory[territory] = by_territory.get(territory, 0.0) + float(
            row.get("victory_points") or 0.0)
    total_vp = sum(by_territory.values())
    observed_constraints = [risk.get("risk") for risk in risks
                            if risk.get("basis") == "observed"]
    gaps = [risk.get("risk") for risk in risks if risk.get("basis") == "information gap"]
    if not finish:
        status = "not recorded"
    elif not vp_rows:
        status = "cannot measure yet"
    elif observed_constraints:
        status = "constraints observed"
    else:
        status = "being measured from observed records"
    if not finish:
        headline = ("Desired finishing position is not set. Open the Campaign Command "
                    "Center and record it before judging progress.")
    elif not vp_rows:
        headline = (f"Desired finish: {_truncate(finish, 160)}. No victory-point locations "
                    "are recorded yet, so progress cannot be measured.")
    else:
        headline = (f"Desired finish: {_truncate(finish, 160)}. Recorded victory-point "
                    f"locations: {len(vp_rows)} (total {total_vp:g} VP). Progress is measured "
                    "only from observed records.")
    return {
        "desired_finish": finish,
        "status": status,
        "headline": headline,
        "recorded_victory_point_locations": len(vp_rows),
        "victory_points_recorded": total_vp,
        "victory_points_by_territory": by_territory,
        "objective_mentioned_provinces": [name for name in mentioned if name],
        "constraints": observed_constraints,
        "information_gaps": gaps,
        "provinces_observed": len(provinces),
        "basis": "player objectives plus observed geographic VP records",
        "note": ("A percentage toward victory is not calculated because the scenario "
                 "threshold, hidden points and unobserved provinces are not known. Check "
                 "the Newspaper victory threshold and ranking."),
        "victory_threshold_reminder": (
            "Victory threshold varies by scenario and is shown in the Newspaper / Game "
            "Info; typical values are about 45% solo or 65% coalition (FAQ, estimated)."),
    }


def _economic_sustainability(situation: dict) -> dict:
    eco = situation.get("economy") or {}
    rstate = eco.get("resource_state") or {}
    forecast = eco.get("forecast") or {}
    cov = eco.get("coverage") or {}
    identities = rstate.get("identities") or {}
    threshold = rstate.get("threshold")
    observed = [item for item in identities.values() if item.get("freshness") != "missing"]
    fresh = [item for item in identities.values() if item.get("freshness") == "current"]
    bottlenecks = forecast.get("bottlenecks") or []
    projections = forecast.get("projections") or {}
    high = [item for item in bottlenecks if item.get("severity") in ("High", "Critical")]
    negative = []
    for key, proj in projections.items():
        if proj.get("time_to_shortage_hours") is not None:
            negative.append({
                "identity": key, "label": proj.get("label") or key,
                "hours": proj.get("time_to_shortage_hours"),
                "shortage_at": proj.get("shortage_at"),
                "basis": "projection",
            })
    shortfalls = []
    for key, proj in projections.items():
        if proj.get("reserve_shortfall"):
            shortfalls.append({"identity": key, "label": proj.get("label") or key,
                               "shortfall": proj.get("reserve_shortfall"),
                               "reserve_needed_24h": proj.get("reserve_needed_24h"),
                               "basis": "projection"})
    missing = rstate.get("missing") or [key for key in identities
                                        if identities[key].get("freshness") == "missing"]
    if not observed:
        status = "unknown"
        summary = ("No economic records yet. Stockpiles, production and consumption are "
                   "unknown; open the resource overview and Province Administration.")
    elif high or negative:
        status = "at risk"
        summary = (f"{len(high)} critical/high shortage warning(s); "
                   f"{len(negative)} resource projection(s) reach zero. "
                   f"Coverage: {cov.get('percent', 0)}%.")
    elif bottlenecks or shortfalls or missing:
        status = "tight or incomplete"
        summary = (f"{len(observed)}/{len(identities)} identities observed; "
                   f"{len(bottlenecks)} shortage warning(s), {len(shortfalls)} reserve "
                   f"shortfall(s), {len(missing)} identity(ies) missing; coverage "
                   f"{cov.get('percent', 0)}%.")
    else:
        status = "sustainable on observed data"
        summary = (f"{len(fresh)}/{len(identities)} identities fresh; no projected shortage "
                   f"from observed data; coverage {cov.get('percent', 0)}%.")
    return {
        "status": status,
        "summary": summary,
        "observed_identities": len(observed),
        "fresh_identities": len(fresh),
        "total_identities": len(identities),
        "missing_identities": missing,
        "shortage_warnings": len(bottlenecks),
        "high_severity_warnings": len(high),
        "negative_projections": negative,
        "reserve_shortfalls": shortfalls,
        "coverage_percent": cov.get("percent", 0),
        "posture": (eco.get("strategic") or {}).get("posture", "balanced"),
        "forecast_summary": forecast.get("summary") or "",
        "threshold_status": threshold,
        "basis": "observed stockpiles, production and consumption; projections labelled",
        "note": "Projections use observed values only; missing inputs remain unknown.",
    }


def _military_readiness(situation: dict) -> dict:
    mil = situation.get("military") or {}
    friendly = mil.get("friendly_forces") or []
    hostile = mil.get("enemy_forces") or []
    other = mil.get("other_forces") or []
    threats = mil.get("threats") or []
    combat = mil.get("combat_assessments") or []
    progress = situation.get("army_progress") or {}
    detailed = progress.get("detailed_armies", 0)
    targets_collected = progress.get("targets_collected", 0)
    targets_total = progress.get("targets_total", 0)
    missing_composition = sum(1 for item in friendly if item.get("missing_composition"))
    high_threats = [item for item in threats if item.get("threat_level") in ("High", "Medium")]
    if not (friendly or hostile or other):
        status = "unknown"
        summary = ("No armies observed yet. Military readiness cannot be assessed; open "
                   "Army Information panels and the ARMIES list.")
    elif missing_composition or detailed == 0:
        status = "partially observed"
        summary = (f"{len(friendly)} friendly, {len(hostile)} hostile, {len(other)} "
                   f"other/unconfirmed armies; {detailed} detailed; "
                   f"{missing_composition} friendly army(ies) missing composition; "
                   f"{len(high_threats)} significant threat(s).")
    else:
        status = "observed"
        summary = (f"{len(friendly)} friendly, {len(hostile)} hostile, {len(other)} "
                   f"other/unconfirmed; {detailed} detailed armies; "
                   f"{len(high_threats)} significant threat(s); {len(combat)} combat estimate(s).")
    return {
        "status": status,
        "summary": summary,
        "friendly_armies": len(friendly),
        "hostile_armies": len(hostile),
        "other_armies": len(other),
        "threats": threats,
        "significant_threats": len(high_threats),
        "combat_assessments": combat[:4],
        "detailed_armies": detailed,
        "guided_targets_collected": targets_collected,
        "guided_targets_total": targets_total,
        "missing_friendly_composition": missing_composition,
        "basis": "observed army memory and combat simulations (dice rolls included)",
        "note": ("Capability is not hostile intent. Hidden units, forts, reinforcements "
                 "and random combat rolls remain uncertainty."),
    }


def _territorial_vulnerabilities(situation: dict) -> list[dict]:
    geo = situation.get("geography") or {}
    out = []
    for item in geo.get("vulnerable_borders") or []:
        out.append({
            "province": item.get("province"), "kind": "vulnerable border",
            "territory": item.get("territory"), "basis": "observed",
            "detail": "; ".join(item.get("reasons") or []),
            "hostile_neighbors": item.get("hostile_neighbors") or [],
            "hostile_sightings": item.get("hostile_sightings", 0),
        })
    seen = {item["province"] for item in out}
    for item in geo.get("defensive_gaps") or []:
        if item.get("province") in seen:
            continue
        out.append({
            "province": item.get("province"), "kind": "defensive gap",
            "territory": item.get("territory"), "basis": item.get("basis") or "observed",
            "detail": "; ".join(item.get("reasons") or []),
            "hostile_neighbors": [], "hostile_sightings": 0,
            "note": item.get("note") or "",
        })
    return out


def _observed_threats(situation: dict) -> list[dict]:
    geo = situation.get("geography") or {}
    mil = situation.get("military") or {}
    out = []
    seen = set()
    for item in mil.get("threats") or []:
        key = (item.get("display_name"), item.get("owner"), item.get("location"))
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "name": item.get("display_name") or "Unknown army",
            "owner": item.get("owner") or "",
            "location": item.get("location") or "",
            "threat_level": item.get("threat_level") or "Unknown",
            "capability": item.get("capability_label") or item.get("capability") or "",
            "intent": item.get("intent") or "",
            "basis": item.get("intent_basis") or "",
            "protected": bool(item.get("protected")),
            "source": "military",
        })
    for item in geo.get("observed_threats") or []:
        key = (item.get("name"), item.get("owner"), item.get("province"))
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "name": item.get("name") or "Unknown army",
            "owner": item.get("owner") or "",
            "location": item.get("province") or "",
            "threat_level": item.get("threat_level") or "Observed",
            "capability": item.get("capability") or "",
            "intent": item.get("intent") or "",
            "basis": "observed geographic sighting",
            "protected": bool(item.get("protected")),
            "source": "geography",
        })
    out.sort(key=lambda item: (0 if item.get("threat_level") in ("High", "Medium") else 1,
                               str(item.get("name") or "")))
    return out


def _upcoming_risks(situation: dict, sustainability: dict, readiness: dict) -> list[dict]:
    risks: list[dict] = []
    geo = situation.get("geography") or {}
    for item in geo.get("risks_to_finish") or []:
        risks.append({"risk": item.get("risk"), "basis": item.get("basis") or "observed",
                      "source": "geography"})
    for item in sustainability.get("negative_projections") or []:
        risks.append({
            "risk": (f"{item.get('label')} reaches zero in about {item.get('hours'):.1f} h "
                     f"if observed consumption continues (projection)."),
            "basis": "projection", "source": "economy",
        })
    for item in sustainability.get("shortfalls") or []:
        risks.append({
            "risk": (f"{item.get('label')} is below the 24 h emergency reserve by "
                     f"{item.get('shortfall'):g} (projection from observed consumption)."),
            "basis": "projection", "source": "economy",
        })
    for alert in situation.get("alerts") or []:
        risks.append({
            "risk": f"{alert.get('title')}: {alert.get('detail')}",
            "basis": alert.get("verification") or "alert",
            "source": "command_center",
        })
    intel_stats = situation.get("intel") or {}
    if intel_stats.get("open_conflicts"):
        risks.append({
            "risk": f"{intel_stats['open_conflicts']} open intelligence conflict(s) need review.",
            "basis": "observed", "source": "intelligence",
        })
    if intel_stats.get("stale"):
        risks.append({
            "risk": f"{intel_stats['stale']} stored intelligence record(s) are stale.",
            "basis": "observed", "source": "intelligence",
        })
    if readiness.get("status") in ("unknown", "partially observed"):
        risks.append({
            "risk": "Military readiness is " + readiness["status"] + "; composition gaps limit defence planning.",
            "basis": "information gap", "source": "military",
        })
    for agreement in situation.get("agreements") or []:
        expiry = agreement.get("expires_at") or agreement.get("end_date")
        if expiry:
            risks.append({
                "risk": (f"Active agreement #{agreement.get('id')} with "
                         f"{agreement.get('counterparty')} has an end date/time: {expiry}."),
                "basis": "observed", "source": "command_center",
            })
    deduped, seen = [], set()
    for item in risks:
        key = _norm(item["risk"]).casefold()
        if key and key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped[:14]


# -------------------------------------------------------- recon request system

REQUEST_CATEGORY_ORDER = (
    "Army Information panel", "Economic queues", "Diplomacy panel",
    "Province Administration", "Stock Market", "Strategic map", "Resource overview",
    "Other intelligence",
)


def _category_for(panel: str, area: str = "", kind: str = "", target: str = "") -> str:
    text = _text(panel, area, kind, target).casefold()
    if "army information" in text:
        return "Army Information panel"
    if "stock market" in text or kind in ("market", "market_price", "market_transaction"):
        return "Stock Market"
    if "diplomacy" in text or "coalition" in text:
        return "Diplomacy panel"
    if "province administration" in text or "province production" in text \
            or "province panel" in text:
        return "Province Administration"
    if any(word in text for word in ("construction", "research", "unit production",
                                     "production queue", "economic queue")):
        return "Economic queues"
    if "armies" in text:
        return "Army Information panel"
    if any(word in text for word in ("resource", "stockpile", "production per")):
        return "Resource overview"
    if any(word in text for word in ("map", "province", "border", "victory point",
                                     "fortification", "ownership", "relative position")):
        return "Strategic map"
    return "Other intelligence"


def _strategic_boost(situation: dict, category: str, text: str) -> tuple[int, list[str]]:
    boost = 0
    reasons: list[str] = []
    low = text.casefold()
    geo = situation.get("geography") or {}
    pain_points = []
    for item in (geo.get("vulnerable_borders") or []) + (geo.get("defensive_gaps") or []):
        name = _norm(item.get("province"))
        if name and name.casefold() in low:
            pain_points.append(name + " (vulnerable border)")
    for item in geo.get("observed_threats") or []:
        name = _norm(item.get("name"))
        if name and name.casefold() in low:
            pain_points.append(name + " (observed threat)")
    objective_text = _objective_text(situation).casefold()
    objective_hit = False
    for word in _objective_words(situation):
        if word in low:
            objective_hit = True
            break
    if pain_points:
        boost += 12
        reasons.append("relates to " + ", ".join(sorted(set(pain_points))[:3]))
    if objective_hit:
        boost += 8
        reasons.append("relates to a recorded objective")
    mil = situation.get("military") or {}
    threats = mil.get("threats") or []
    eco = situation.get("economy") or {}
    bottlenecks = (eco.get("forecast") or {}).get("bottlenecks") or []
    if category == "Army Information panel" and threats:
        boost += 8
        reasons.append("threat capability or missing composition affects defence")
    if category in ("Economic queues", "Resource overview", "Stock Market",
                    "Province Administration") and bottlenecks:
        boost += 8
        reasons.append("economic shortage warnings need current production and queue data")
    agreements = situation.get("agreements") or []
    if category == "Diplomacy panel" and agreements:
        boost += 8
        reasons.append("active agreements must be checked against official game relations")
    intel_stats = situation.get("intel") or {}
    if intel_stats.get("open_conflicts"):
        boost += 3
        reasons.append("open conflicts need a source panel to resolve")
    return boost, reasons


def recon_requests(campaign_id: int, state: dict | None = None, path=None,
                   now: datetime | None = None, situation: dict | None = None,
                   limit: int = MAX_REQUESTS) -> dict:
    """One consolidated, prioritised list of manual reconnaissance actions."""
    sit = situation or build_situation(campaign_id, state=state, path=path, now=now)
    candidates: list[dict] = []

    # Geography coverage requests (panel/area instructions).
    geo = sit.get("geography") or {}
    geo_cov = geo.get("coverage") or {}
    for rec in geo_cov.get("recommendations") or []:
        area_name = _norm(rec.get("area")) or "Strategic map"
        action = _norm(rec.get("action")) or f"Open {area_name} manually."
        reason = _norm(rec.get("reason"))
        panel = area_name
        category = _category_for(panel, area_name, "geography", reason)
        candidates.append({
            "category": category, "panel": panel, "target": area_name,
            "action": action, "reason": reason, "priority": rec.get("priority") or "Medium",
            "kind": "geography", "source": "geography",
            "basis": "information gap",
        })

    # Economy coverage and queue requests.
    eco_cov = (_safe(lambda: economy.coverage(campaign_id, path=path, now=now), {}) or {})
    for rec in eco_cov.get("recommendations") or []:
        area_name = _norm(rec.get("area")) or "Economic panel"
        panel = _norm(rec.get("panel_to_open")) or area_name
        action = _norm(rec.get("action")) or f"Open {panel} manually."
        reason = _norm(rec.get("reason"))
        candidates.append({
            "category": _category_for(panel, area_name, rec.get("key") or ""),
            "panel": panel, "target": area_name, "action": action, "reason": reason,
            "priority": rec.get("priority") or "Medium", "kind": rec.get("key") or "economy",
            "source": "economy", "basis": "information gap",
        })

    # Military information requests.
    for rec in (_safe(lambda: military.information_requests(campaign_id, state=state,
                                                             path=path, now=now), []) or []):
        panel = _norm(rec.get("panel_to_open")) or "Army Information panel"
        target = _norm(rec.get("target")) or "Visible army"
        action = _norm(rec.get("reason")) or f"Open {panel} for {target} manually."
        candidates.append({
            "category": _category_for(panel, "", rec.get("kind") or "", target),
            "panel": panel, "target": target, "action": action,
            "reason": _norm(rec.get("missing")) or _norm(rec.get("reason")),
            "priority": rec.get("priority") or "Medium",
            "kind": rec.get("kind") or "military", "source": "military",
            "basis": "information gap",
        })

    # Army panel guided collection: only the missing/partial sides, not every
    # army record, so the list stays short.
    progress = sit.get("army_progress") or {}
    for side in progress.get("sides") or []:
        if side.get("status") == "collected":
            continue
        if side.get("count", 0) == 0:
            continue
        candidates.append({
            "category": "Army Information panel", "panel": side.get("panel_to_open") or "Army Information panel",
            "target": f"{side.get('label')} army panel",
            "action": _norm(side.get("instruction")) or "Open one representative Army Information panel manually.",
            "reason": _norm(side.get("missing")) or "Detailed composition and levels are missing.",
            "priority": "High" if side.get("status") == "partial" else "Medium",
            "kind": "guided_army", "source": "army_detail", "basis": "information gap",
        })

    # Intel gaps beyond the above modules, grouped into one fallback line.
    covered_categories = {item["category"] for item in candidates}
    for gap in (sit.get("intel") or {}).get("missing_groups") or []:
        label = _norm(gap.get("label"))
        action = _norm(gap.get("action"))
        category = _category_for(action, label, gap.get("kind") or "")
        if category in covered_categories:
            continue
        candidates.append({
            "category": category, "panel": action or "Relevant game panel",
            "target": label, "action": action or f"Open the panel for {label} manually.",
            "reason": f"{label} is missing or outdated.", "priority": "Low",
            "kind": gap.get("kind") or "intel", "source": "intel", "basis": "information gap",
        })

    # Score, merge and limit.
    scored: list[dict] = []
    for item in candidates:
        key_text = _text(item["category"], item["panel"], item["target"], item["reason"],
                         item["action"])
        boost, why_bits = _strategic_boost(sit, item["category"], key_text)
        base = {"Critical": 40, "High": 30, "Medium": 20, "Low": 10}.get(
            item["priority"], 10)
        score = base + boost
        # Strategic usefulness category weights.
        if item["category"] == "Army Information panel":
            score += 4
        if item["category"] in ("Economic queues", "Diplomacy panel", "Resource overview"):
            score += 2
        scored.append({**item, "score": score, "why_bits": why_bits})
    scored.sort(key=lambda item: (-item["score"],
                                  REQUEST_CATEGORY_ORDER.index(item["category"])
                                  if item["category"] in REQUEST_CATEGORY_ORDER else 99,
                                  item["target"]))
    # Merge duplicates by category + target; keep highest score and combine reasons.
    merged: dict[str, dict] = {}
    for item in scored:
        key = item["category"].casefold() + "|" + _norm(item["target"]).casefold()
        if key in merged:
            existing = merged[key]
            existing["score"] = max(existing["score"], item["score"])
            existing["sources"] = sorted(set(existing["sources"]) | {item["source"]})
            if item["reason"] and item["reason"].casefold() not in existing["reason"].casefold():
                existing["reason"] = _text(existing["reason"], item["reason"])
            if _priority_rank(item["priority"]) < _priority_rank(existing["priority"]):
                existing["priority"] = item["priority"]
            continue
        merged[key] = {**item, "sources": [item["source"]]}
    ordered = sorted(merged.values(), key=lambda item: (-item["score"],
                                                         REQUEST_CATEGORY_ORDER.index(item["category"])
                                                         if item["category"] in REQUEST_CATEGORY_ORDER else 99,
                                                         item["target"]))
    # Avoid dozens of low-value requests: cap per category and overall.
    picked: list[dict] = []
    per_category: dict[str, int] = {}
    deferred = 0
    for item in ordered:
        if not item.get("target"):
            item["target"] = item.get("panel") or "Game panel"
        if per_category.get(item["category"], 0) >= MAX_PER_REQUEST_CATEGORY:
            deferred += 1
            continue
        if len(picked) >= max(1, int(limit)):
            deferred += 1
            continue
        per_category[item["category"]] = per_category.get(item["category"], 0) + 1
        picked.append(item)
    # Build a clear reason that says why it matters in this campaign.
    for index, item in enumerate(picked, 1):
        why_bits = []
        if item.get("why_bits"):
            why_bits.extend(item["why_bits"])
        if item["category"] == "Army Information panel":
            why_bits.append("exact unit types, levels and health are needed for combat estimates")
        elif item["category"] == "Economic queues":
            why_bits.append("queue and research data show current commitments and production time")
        elif item["category"] == "Diplomacy panel":
            why_bits.append("official relations confirm who is protected or hostile")
        elif item["category"] == "Province Administration":
            why_bits.append("province production, morale and administration drive sustainability")
        elif item["category"] == "Stock Market":
            why_bits.append("observed prices show whether a shortage can be covered by trade")
        elif item["category"] == "Strategic map":
            why_bits.append("map and province data show borders, victory points and threats")
        elif item["category"] == "Resource overview":
            why_bits.append("current stockpiles show what spending is affordable")
        if item.get("reason"):
            why_bits.insert(0, item["reason"])
        if not why_bits:
            why_bits.append("improves strategic confidence")
        action = item["action"]
        if not action.lower().startswith(("open", "manually", "inspect", "pan", "scroll", "observe")):
            action = "Manually open the panel: " + action
        item.update({
            "rank": index,
            "priority": _priority_from_rank(_priority_rank(item["priority"])),
            "area": item["target"],
            "panel": item["panel"],
            "action": action,
            "why": "; ".join(why_bits[:4]),
            "why_it_matters": "; ".join(why_bits[:4]),
            "strategic_score": item["score"],
            "merged_sources": item.get("sources") or [],
            "advisory_only": True,
            "automation": "none: the player opens every panel manually",
        })
    counts = {label: sum(1 for item in picked if item["priority"] == label)
              for label in PRIORITY_LABELS}
    return {
        "campaign_id": int(campaign_id),
        "requests": picked,
        "counts": counts,
        "total_considered": len(candidates),
        "collapsed_or_deferred": deferred,
        "max_requests": int(limit),
        "basis": "all intelligence coverage requests scored by strategic usefulness",
        "note": ("One consolidated manual collection list. Low-value duplicates are "
                 "collapsed; the app never clicks or reads the game directly."),
    }


def requests_text(data: dict | None = None) -> str:
    if not data:
        return "No reconnaissance requests."
    lines = ["CONSOLIDATED INTELLIGENCE REQUESTS (manual collection only)",
             f"Showing {len(data.get('requests') or [])} of {data.get('total_considered', 0)} "
             f"candidates; {data.get('collapsed_or_deferred', 0)} deferred or collapsed.", ""]
    rows = data.get("requests") or []
    if not rows:
        lines.append("No missing information with strategic value. Keep records fresh.")
    for item in rows:
        lines.append(f"{item['rank']}. [{item['priority']}] {item['panel']} -> {item['area']}")
        lines.append(f"   Examine: {item['action']}")
        lines.append(f"   Why it matters: {item['why']}")
    lines.append("")
    lines.append(data.get("note", "Advisory only."))
    return "\n".join(lines)


# ------------------------------------------------------------------ briefing

def briefing(campaign_id: int, level: str = "medium", state: dict | None = None,
             path=None, now: datetime | None = None,
             situation: dict | None = None, advice: dict | None = None,
             requests: dict | None = None) -> dict:
    """Unified campaign situation report in short, medium or detailed form."""
    wanted = (level or "medium").strip().lower()
    if wanted not in BRIEFING_LEVELS:
        wanted = "medium"
    sit = situation or build_situation(campaign_id, state=state, path=path, now=now)
    advice = advice or unified_recommendations(campaign_id, state=state, path=path, now=now,
                                               situation=sit)
    requests = requests or recon_requests(campaign_id, state=state, path=path, now=now,
                                          situation=sit)
    progress = _progress(sit)
    sustainability = _economic_sustainability(sit)
    readiness = _military_readiness(sit)
    vulnerabilities = _territorial_vulnerabilities(sit)
    threats = _observed_threats(sit)
    risks = _upcoming_risks(sit, sustainability, readiness)
    objectives = sit.get("objectives") or {}
    profile = sit.get("profile") or {}
    priorities = advice["recommendations"]
    missing = {
        "top_requests": requests["requests"][:4 if wanted == "short" else 8],
        "request_summary": {
            "returned": len(requests["requests"]),
            "considered": requests["total_considered"],
            "deferred": requests["collapsed_or_deferred"],
        },
        "intel_missing_groups": len((sit.get("intel") or {}).get("missing_groups") or []),
        "intel_completeness": (sit.get("intel") or {}).get("completeness") or {},
        "economic_coverage": sustainability.get("coverage_percent", 0),
    }
    data = {
        "campaign_id": int(campaign_id),
        "level": wanted,
        "generated_at": sit["generated_at"],
        "objectives": objectives,
        "profile": profile,
        "progress": progress,
        "agreements": sit.get("agreements") or [],
        "military_readiness": readiness,
        "economic_sustainability": sustainability,
        "territorial_vulnerabilities": vulnerabilities,
        "observed_threats": threats,
        "upcoming_risks": risks,
        "priorities": priorities,
        "priority_counts": advice["counts"],
        "guarded_conflicts": advice.get("guarded_conflicts") or [],
        "missing_information": missing,
        "alerts": sit.get("alerts") or [],
        "historical_changes": sit.get("historical_changes") or [],
        "command_history": sit.get("command_history") or [],
        "intel": sit.get("intel") or {},
        "advisory_only": True,
        "action_taken": "none",
        "basis_note": ("Observed records come from the campaign database and player "
                       "corrections. Projections and hypothetical items are labelled. "
                       "Combat has random rolls. All recommendations are advisory."),
    }
    data["text"] = _briefing_text(data, sit)
    return data


def _objective_lines(objectives: dict, limit: int) -> list[str]:
    labels = (("desired_finish", "Desired finish"), ("victory_conditions", "Victory conditions"),
              ("short_term_objectives", "Short-term"), ("long_term_objectives", "Long-term"),
              ("territorial_ambitions", "Territorial"), ("defensive_priorities", "Defense"),
              ("economic_priorities", "Economy"), ("military_priorities", "Military"))
    lines = []
    for key, label in labels:
        value = _norm(objectives.get(key))
        if value:
            lines.append(f"- {label}: {_truncate(value, limit)}")
    instructions = _norm(objectives.get("instructions"))
    if instructions:
        lines.append(f"- Instructions: {_truncate(instructions, limit)}")
    return lines or ["- No objectives recorded yet. Open the Campaign Command Center."]


def _priority_lines(data: dict, limit: int, detailed: bool = False) -> list[str]:
    lines = []
    for rec in data["priorities"][:limit]:
        lines.append(f"[{rec['priority']}] {rec['title']} ({rec['category']}; "
                     f"{rec['confidence']} confidence)")
        if detailed:
            lines.append(f"    Evidence: {_truncate(rec.get('evidence'), 380)}")
            lines.append(f"    Action: {_truncate(rec.get('action'), 380)}")
            lines.append(f"    Risk: {_truncate(rec.get('risk'), 260)}")
            lines.append(f"    Collective check: {_truncate(rec.get('collective_check'), 520)}")
            if rec.get("missing"):
                lines.append(f"    Missing: {_truncate(rec.get('missing'), 260)}")
    return lines or ["- No recommendations from current knowledge. Collect information first."]


def _briefing_text(data: dict, sit: dict) -> str:
    level = data["level"]
    lines = [f"CAMPAIGN SITUATION REPORT — {level.upper()} BRIEFING",
             f"Generated: {data['generated_at']} | Advisory only; nothing is sent to the game.",
             ""]
    objectives = data["objectives"]
    progress = data["progress"]
    sustainability = data["economic_sustainability"]
    readiness = data["military_readiness"]
    requests = data["missing_information"]["top_requests"]
    alerts = data["alerts"]

    if level == "short":
        lines.append("OBJECTIVES")
        lines.extend(_objective_lines(objectives, 180)[:4])
        lines.append("")
        lines.append("PROGRESS TOWARD DESIRED FINISH")
        lines.append(f"- [{progress['status']}] {progress['headline']}")
        lines.append("")
        lines.append("TOP PRIORITIES")
        lines.extend(_priority_lines(data, 3))
        lines.append("")
        lines.append("KEY SITUATION")
        lines.append(f"- Military: [{readiness['status']}] {readiness['summary']}")
        lines.append(f"- Economy: [{sustainability['status']}] {sustainability['summary']}")
        if data["territorial_vulnerabilities"]:
            vuln = data["territorial_vulnerabilities"][0]
            lines.append(f"- Border risk: {vuln['province']} ({vuln['kind']}, {vuln['basis']}).")
        else:
            lines.append("- Border risk: none recorded from current geography.")
        if data["observed_threats"]:
            top = data["observed_threats"][0]
            lines.append(f"- Observed threat: {top['name']} at {top['location'] or 'unknown'}"
                         f" [{top['threat_level']}]{' (protected by agreement)' if top['protected'] else ''}.")
        else:
            lines.append("- Observed threat: none recorded.")
        if alerts:
            lines.append(f"- Alerts: {len(alerts)} open; top: {alerts[0].get('title')}.")
        else:
            lines.append("- Alerts: none open.")
        lines.append("")
        lines.append("MISSING INFORMATION (top requests)")
        if requests:
            for item in requests[:3]:
                lines.append(f"- [{item['priority']}] {item['panel']} -> {item['area']}: {_truncate(item['why'], 180)}")
        else:
            lines.append("- No missing information with strategic value recorded.")
        lines.append("")
        lines.append("ACTIVE AGREEMENTS")
        if data["agreements"]:
            for item in data["agreements"][:4]:
                lines.append(f"- {item.get('label') or item.get('kind')} with {item.get('counterparty')} "
                             f"(official: {item.get('current_official_status') or item.get('official_status') or 'unknown'})")
        else:
            lines.append("- None recorded.")
        lines.append("")
        lines.append(data["basis_note"])
        return "\n".join(lines)

    lines.append("CURRENT OBJECTIVES")
    lines.extend(_objective_lines(objectives, 500 if level == "medium" else 2000))
    lines.append("")
    lines.append("PROGRESS TOWARD DESIRED FINISH")
    lines.append(f"- Status: {progress['status']}")
    lines.append(f"- {progress['headline']}")
    if progress["constraints"]:
        lines.append("- Observed constraints: " + "; ".join(progress["constraints"][:4]))
    if progress["objective_mentioned_provinces"]:
        lines.append("- Objective-linked provinces with recorded VP: "
                     + ", ".join(progress["objective_mentioned_provinces"]))
    lines.append(f"- {progress['note']}")
    lines.append(f"- {progress['victory_threshold_reminder']}")
    lines.append("")
    lines.append("ACTIVE AGREEMENTS")
    if data["agreements"]:
        for item in data["agreements"]:
            official = item.get("current_official_status") or item.get("official_status") or "unknown"
            detail = (f"- #{item.get('id')} {item.get('label') or item.get('kind')} with "
                      f"{item.get('counterparty')} [player-confirmed; official in-game: {official}]")
            if item.get("agreed_position"):
                detail += f"; finish: {_truncate(item['agreed_position'], 160)}"
            if item.get("conditions_invalidate"):
                detail += f"; invalidated by: {_truncate(item['conditions_invalidate'], 160)}"
            lines.append(detail)
    else:
        lines.append("- None recorded.")
    lines.append("")
    lines.append("MILITARY READINESS")
    lines.append(f"- Status: {readiness['status']}")
    lines.append(f"- {readiness['summary']}")
    lines.append(f"- Guided Army Information targets: {readiness['guided_targets_collected']}/"
                 f"{readiness['guided_targets_total']} collected; detailed armies: "
                 f"{readiness['detailed_armies']}.")
    if level == "detailed" and readiness["combat_assessments"]:
        for report in readiness["combat_assessments"]:
            win = report.get("friendly_win_pct")
            lines.append(f"- Combat estimate: {report.get('friendly_name') or 'friendly'} vs "
                         f"{report.get('opposing_name') or 'opposing'}: "
                         + (f"{win:.0f}% friendly win chance" if win is not None else "incomplete")
                         + f"; uncertainty items: {len(report.get('uncertainty') or [])}.")
    lines.append(f"- {readiness['note']}")
    lines.append("")
    lines.append("ECONOMIC SUSTAINABILITY")
    lines.append(f"- Status: {sustainability['status']}")
    lines.append(f"- {sustainability['summary']}")
    if sustainability["forecast_summary"]:
        lines.append(f"- Forecast: {sustainability['forecast_summary']}")
    if sustainability["missing_identities"]:
        lines.append("- Missing identities: " + ", ".join(sustainability["missing_identities"]))
    if level == "detailed":
        for item in sustainability["negative_projections"]:
            lines.append(f"- Projected shortage: {item['label']} in about {item['hours']:.1f} h.")
        for item in sustainability["reserve_shortfalls"]:
            lines.append(f"- Reserve shortfall: {item['label']} by {item['shortfall']:g}.")
    lines.append(f"- {sustainability['note']}")
    lines.append("")
    lines.append("TERRITORIAL VULNERABILITIES")
    if data["territorial_vulnerabilities"]:
        for item in data["territorial_vulnerabilities"][:12 if level != "detailed" else 30]:
            note = f" [{item['basis']}] {item['kind']}"
            extra = f" - {_truncate(item.get('note'), 160)}" if item.get("note") else ""
            lines.append(f"- {item['province']}{note}: {_truncate(item['detail'], 260)}{extra}")
    else:
        lines.append("- None recorded from current geography.")
    lines.append("")
    lines.append("OBSERVED THREATS")
    if data["observed_threats"]:
        for item in data["observed_threats"][:10 if level != "detailed" else 30]:
            lines.append(f"- {item['name']} / {item['owner'] or 'unknown owner'} at "
                         f"{item['location'] or 'unknown location'} [{item['threat_level']}]"
                         + (f"; capability: {item['capability']}" if item.get("capability") else "")
                         + (f"; intent: {item['intent']}" if item.get("intent") else "")
                         + ("; protected by active agreement" if item.get("protected") else ""))
    else:
        lines.append("- No current hostile army or hostile sighting recorded.")
    lines.append("")
    lines.append("UPCOMING RISKS")
    if data["upcoming_risks"]:
        for item in data["upcoming_risks"][:8 if level != "detailed" else 20]:
            lines.append(f"- [{item['basis']}] {_truncate(item['risk'], 320)}")
    else:
        lines.append("- None recorded.")
    if level == "detailed" and alerts:
        lines.append("")
        lines.append("IMPORTANT ALERTS")
        for alert in alerts[:20]:
            lines.append(f"- [{alert.get('severity')}] {command.alert_label(alert)}: "
                         f"{alert.get('title')} — {_truncate(alert.get('detail'), 320)}")
    lines.append("")
    lines.append("RECOMMENDED PRIORITIES (unified and agreement-guarded)")
    lines.extend(_priority_lines(data, 5 if level == "medium" else 15, detailed=(level == "detailed")))
    if data["guarded_conflicts"]:
        lines.append(f"- {len(data['guarded_conflicts'])} draft recommendation(s) were adjusted "
                     "to respect active agreements or instructions.")
    lines.append("")
    lines.append("MISSING INFORMATION")
    if requests:
        for item in requests[:4 if level == "medium" else 8]:
            lines.append(f"- [{item['priority']}] Open {item['panel']} -> {item['area']}. "
                         f"Examine: {_truncate(item['action'], 220)} "
                         f"Why: {_truncate(item['why'], 240)}")
    else:
        lines.append("- No missing information with strategic value recorded.")
    summary = data["missing_information"]["request_summary"]
    lines.append(f"- Request pool: {summary['returned']} shown of {summary['considered']} "
                 f"considered; {summary['deferred']} lower-value items collapsed.")
    lines.append(f"- Stored intelligence: {(data['intel'] or {}).get('stale', 0)} stale, "
                 f"{(data['intel'] or {}).get('provisional', 0)} provisional, "
                 f"{(data['intel'] or {}).get('open_conflicts', 0)} open conflict(s).")
    if level == "detailed":
        lines.append("")
        lines.append("SUPPORTING DETAIL")
        lines.append(f"- Geographic scenarios (not observed threats): "
                     f"{len((sit.get('geography') or {}).get('hypothetical_scenarios') or [])}")
        lines.append(f"- Historical changes in last 24 h: {len(data['historical_changes'])}")
        for change in data["historical_changes"][:8]:
            lines.append(f"  - {change.get('action') or 'change'}: "
                         f"{change.get('summary') or change.get('track_key') or change.get('record_id')}")
        lines.append(f"- Command Center history entries shown: {len(data['command_history'])}")
        for row in data["command_history"][:5]:
            lines.append(f"  - {row.get('summary') or row.get('action')} ({str(row.get('created_at') or '')[:16]})")
        lines.append(f"- Geography: {(sit.get('geography') or {}).get('summary') or 'no data'}")
        eco_summary = (sit.get("economy") or {}).get("summary")
        if isinstance(eco_summary, dict):
            eco_text = eco_summary.get("text") or "no data"
        else:
            eco_text = str(eco_summary or "no data")
        lines.append(f"- Economic summary: {eco_text}")
    lines.append("")
    lines.append(data["basis_note"])
    return "\n".join(lines)


def briefing_text(campaign_id: int, level: str = "medium", state: dict | None = None,
                  path=None, now: datetime | None = None) -> str:
    return briefing(campaign_id, level=level, state=state, path=path, now=now)["text"]


# ------------------------------------------------------------ advisor context

def context_text(campaign_id: int, question: str = "", state: dict | None = None,
                 path=None, now: datetime | None = None) -> str:
    """Compact unified context for advisor chat questions."""
    sit = build_situation(campaign_id, state=state, path=path, now=now)
    advice = unified_recommendations(campaign_id, state=state, path=path, now=now,
                                     situation=sit)
    requests = recon_requests(campaign_id, state=state, path=path, now=now, situation=sit)
    progress = _progress(sit)
    sustainability = _economic_sustainability(sit)
    readiness = _military_readiness(sit)
    lines = ["UNIFIED STRATEGIC ASSESSMENT (all systems; advisory only):"]
    lines.append("Player intent: " + _truncate(_objective_text(sit), 600)
                 if _objective_text(sit) else "Player intent: no objectives recorded.")
    lines.append("Progress: " + progress["headline"])
    active = sit.get("agreements") or []
    lines.append("Diplomatic restrictions: "
                 + (", ".join(f"{item.get('label') or item.get('kind')} with {item.get('counterparty')} "
                              f"[official: {item.get('current_official_status') or 'unknown'}]"
                              for item in active) if active else "no active agreements recorded")
                 + ".")
    lines.append("Economic sustainability: [" + sustainability["status"] + "] "
                 + sustainability["summary"])
    lines.append("Military readiness: [" + readiness["status"] + "] " + readiness["summary"])
    geo = sit.get("geography") or {}
    lines.append("Geography: "
                 + _truncate(geo.get("summary") or "no geographic records", 400))
    alerts = sit.get("alerts") or []
    if alerts:
        lines.append("Important alerts: " + "; ".join(
            f"[{item.get('severity')}] {item.get('title')}" for item in alerts[:4]))
    lines.append("Top unified priorities (each checks objectives, resources, capabilities, diplomacy, uncertainty):")
    for rec in advice["recommendations"][:4]:
        lines.append(f"  [{rec['priority']}] {rec['title']} ({rec['origin']}). "
                     f"Action: {_truncate(rec['action'], 260)} "
                     f"Check: {_truncate(rec['collective_check'], 360)}")
    if requests["requests"]:
        lines.append("Consolidated manual reconnaissance requests:")
        for item in requests["requests"][:4]:
            lines.append(f"  [{item['priority']}] Open {item['panel']} -> {item['area']}. "
                         f"Why: {_truncate(item['why'], 220)}")
    lines.append("Uncertainty: "
                 f"{(sit.get('intel') or {}).get('stale', 0)} stale record(s), "
                 f"{(sit.get('intel') or {}).get('open_conflicts', 0)} open conflict(s), "
                 f"{len((sit.get('intel') or {}).get('missing_groups') or [])} missing/outdated "
                 f"intelligence group(s). Capability is not hostile intent; combat has dice rolls.")
    try:
        from . import learning as _learning
        lessons = _learning.advisor_context_text()
        if lessons:
            lines.append("")
            lines.append(lessons)
    except Exception:                         # noqa: BLE001 - advisor stays usable
        pass
    return "\n".join(lines)


def advisor_context(campaign_id: int, question: str = "", state: dict | None = None,
                    path=None) -> str:
    """Existing advisor context plus the unified strategic assessment."""
    parts = []
    try:
        base = advisor.context_for(campaign_id, question, path=path)
        if base:
            parts.append(base)
    except Exception:                         # noqa: BLE001
        pass
    unified = context_text(campaign_id, question=question, state=state, path=path)
    if unified:
        parts.append(unified)
    return "\n\n".join(parts)


# --------------------------------------------------------------- quick status

def summary(campaign_id: int, state: dict | None = None, path=None,
            now: datetime | None = None) -> dict:
    """Cheap counts for sidebar/dashboard badges without a full briefing."""
    sit = _safe(lambda: build_situation(campaign_id, state=state, path=path, now=now), {}) or {}
    advice = _safe(lambda: unified_recommendations(campaign_id, state=state, path=path,
                                                   now=now, situation=sit),
                   {"recommendations": [], "counts": {}}) or {}
    requests = _safe(lambda: recon_requests(campaign_id, state=state, path=path, now=now,
                                            situation=sit), {"requests": []}) or {}
    text = (f"Priorities: {len(advice.get('recommendations') or [])}  |  "
            f"Requests: {len(requests.get('requests') or [])}  |  "
            f"Alerts: {len(sit.get('alerts') or [])}  |  "
            f"Agreements: {len(sit.get('agreements') or [])}")
    return {
        "priorities": len(advice.get("recommendations") or []),
        "priority_counts": advice.get("counts") or {},
        "requests": len(requests.get("requests") or []),
        "alerts": len(sit.get("alerts") or []),
        "agreements": len(sit.get("agreements") or []),
        "text": text,
    }
