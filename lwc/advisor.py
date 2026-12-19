"""Campaign-wide advice and the advisor chat.

The rules engine in analysis.py reads one picture. This module reads the whole
intelligence store: provinces, armies, production, espionage reports, diplomacy
and history. Every recommendation names the records behind it and says which
missing information could change the answer.

No cloud calls. The chat uses the local text model and only the records that this
module retrieves from the campaign database.
"""
from __future__ import annotations

import math
import re

from . import command, intel, military

RESOURCE_NAMES = ("food", "goods", "metal", "oil", "rare", "money", "manpower")

STOP = {"the", "a", "an", "is", "are", "my", "me", "i", "to", "of", "for", "in", "on", "what",
        "which", "should", "can", "do", "does", "and", "or", "how", "that", "this", "it", "be",
        "with", "at", "from", "have", "has", "was", "were", "will", "would", "could", "you",
        "your", "we", "our", "about", "give", "tell", "most", "best", "now", "next"}


def _numbers(value: str | None) -> list[float]:
    if not value:
        return []
    out = []
    for token in re.findall(r"\d[\d.,]*", value):
        try:
            out.append(float(token.replace(",", "")))
        except ValueError:
            continue
    return out


def _rec(priority: str, category: str, title: str, evidence: str, action: str,
         reasoning: str, confidence: str, risk: str, records: list[dict],
         missing: str = "", stats: dict | None = None) -> dict:
    return {
        "priority": priority, "category": category, "title": title, "evidence": evidence,
        "action": action, "benefit": reasoning, "risk": risk, "confidence": confidence,
        "stats": stats or {}, "sources": [f"#{row['id']} {row['subject']} {row.get('value') or ''}"
                                          .strip() for row in records][:6],
        "missing": missing,
    }


def advise(campaign_id: int, state: dict | None = None, path=None) -> list[dict]:
    """Recommendations that use the whole store, not only the last screenshot."""
    rows = intel.records(campaign_id, include_stale=False, limit=2000, path=path)
    gaps = intel.missing(campaign_id, path=path)
    missing_kinds = {gap["kind"] for gap in gaps if gap["state"] == "missing"}
    out: list[dict] = []

    provinces = [r for r in rows if r["kind"] == "province" and r["attribute"] == "morale"]
    production = [r for r in rows if r["kind"] == "production"]
    espionage = [r for r in rows if r["kind"] == "espionage"]
    armies = [r for r in rows if r["kind"] == "army"]
    diplomacy = [r for r in rows if r["kind"] == "diplomacy"]
    resources = [r for r in rows if r["kind"] == "resource"]

    # 1. Weak provinces: low morale costs production.
    weak = [r for r in provinces if (r["numeric"] or 100) < 50]
    if weak:
        names = ", ".join(f"{r['subject']} {r['value']}" for r in weak[:5])
        out.append(_rec(
            "High", "Economy", "Low-morale provinces limit your output",
            f"{len(weak)} province(s) are below 50% morale: {names}.",
            "Raise morale now: keep food and goods above zero, avoid new wars and use "
            "morale buildings in the weakest hub.",
            "Morale drives resource production and unit speed. Weak provinces get weaker "
            "each turn and can drop to 0% production.",
            "Moderate", "Spending resources on morale slows unit production for a few hours.",
            weak, "Morale trend over time (collect province screens twice) shows if it is falling."))

    # 2. Economy sustainability from stockpiles and production.
    if resources:
        zero = [r for r in resources if (r["numeric"] or 0) <= 0]
        if zero:
            out.append(_rec(
                "Critical", "Economy",
                "A resource has run out",
                ", ".join(f"{r['subject']} = {r['value']}" for r in zero[:4]),
                "Pause construction that uses it and trade or conquer for the missing stock.",
                "Zero stock stops production in every province that needs it.",
                "High", "Trading costs gold and can reveal your shortage.",
                zero, "The exact hourly use is needed to know when the next resource runs out."))
    if production and resources:
        demand = sum((r["numeric"] or 0) for r in production) or 0
        stock = sum((r["numeric"] or 0) for r in resources if r["subject"] in ("food", "goods"))
        if stock and demand:
            hours = stock / max(1.0, demand)
            if hours < 12:
                out.append(_rec(
                    "Medium", "Economy", "Stockpiles are thin for the current output",
                    f"Stock {stock:,.0f} against listed production {demand:,.0f} per hour.",
                    "Hold back new builds until the stock is above one day of output.",
                    "One day of stock absorbs a lost province or a trade delay.",
                    "Low", "Production numbers may be partial if only some provinces were read.",
                    resources + production,
                    "Production per hour for every province, not only the ones on screen."))

    # 3. Espionage: enemy build-up or destruction.
    for report in espionage[:6]:
        text = (report["value"] or "").lower()
        if "destroyed" in text or "damaged" in text:
            out.append(_rec(
                "High", "Foreign", f"Damage reported at {report['subject']}",
                f"{report['subject']}: {report['value']} "
                f"(report date {report.get('report_date') or 'unknown'}).",
                f"Follow up with another spy mission on {report['subject']} to see if the "
                "target rebuilt, and time an attack before it recovers.",
                "A damaged province has lower production and weaker defence for a short time.",
                "Moderate", "The report may be old; the target may have rebuilt already.",
                [report], "A newer report on the same province."))
        elif "morale" in text:
            out.append(_rec(
                "Medium", "Foreign", f"Morale change at {report['subject']}",
                f"{report['subject']}: {report['value']} "
                f"(report date {report.get('report_date') or 'unknown'}).",
                f"Add {report['subject']} to the list of soft targets for the next offensive.",
                "Low morale weakens defence and production in that province.",
                "Low", "Morale recovers over time, and the report may be outdated.",
                [report], "Current morale of that province."))

    # 4. Diplomacy and coalition gaps.
    relations = {r["subject"].lower(): (r["value"] or "").lower() for r in diplomacy}
    if relations:
        peaceful = [name for name, value in relations.items() if value in ("peace", "neutral", "")]
        if peaceful:
            out.append(_rec(
                "Medium", "Diplomacy", "Borders with no agreement",
                "No right of way or alliance recorded with: " + ", ".join(peaceful[:6]) + ".",
                "Offer a right of way or non-aggression pact to the neighbour you do not plan "
                "to attack, so you can mass units on one front.",
                "One quiet border frees units for the decisive front.",
                "Low", "A neighbour may refuse or share your offer with your enemy.",
                diplomacy, "Which of those nations already has a pact with your enemy."))

    # 5. Army composition: unarmoured mass without anti-tank cover.
    if armies:
        text = " ".join((r["value"] or "").lower() for r in armies)
        if "tank" in text and "anti" not in text:
            out.append(_rec(
                "Medium", "Military", "No anti-tank cover recorded",
                "Armies contain tank units but no anti-tank unit was seen in the records.",
                "Add a few anti-tank or tank-destroyer units to the stack that faces enemy armour.",
                "Armour classes get a bonus against unarmoured units, so a mixed stack loses fewer units.",
                "Moderate", "Anti-tank units are slow and weak against infantry.",
                armies, "The enemy's actual unit mix."))

    # 6. Intelligence gaps -> guided collection.
    if missing_kinds:
        labels = [gap["label"] for gap in gaps if gap["state"] == "missing"][:4]
        out.append(_rec(
            "Low", "Intelligence", "Your picture has gaps",
            "Nothing collected yet for: " + ", ".join(labels) + ".",
            "Start Intelligence Recording and open those screens, then press Stop and Analyze.",
            "Every extra screen makes the numbers and the advice more reliable.",
            "High", "A wrong number is worse than no number, so gaps are left empty on purpose.",
            [], "The screens in the list above."))

    out.extend(_from_state(state or {}))
    try:
        out.extend(military.recommendations(campaign_id, state=state, path=path))
    except Exception:                     # noqa: BLE001 - military memory is optional
        pass
    # Player-confirmed agreements, objectives and instructions take priority over
    # automatic advice. Conflicting drafts are set aside and alerts are refreshed.
    out = command.apply_command_context(campaign_id, out, state=state, path=path)
    order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
    out.sort(key=lambda rec: order.get(rec["priority"], 9))
    return out


def _from_state(state: dict) -> list[dict]:
    """Keep the single-picture findings when they add something new."""
    out = []
    for army in state.get("armies", [])[:3]:
        relation = (army.get("relation") or "unknown").lower()
        if relation not in ("enemy", "unknown"):
            continue
        units = army.get("units") or []
        strength = sum(int(unit.get("count") or 0) for unit in units)
        if strength >= 15 or not units:
            continue
        out.append(_rec(
            "Low", "Military", f"Weak enemy stack near {army.get('province') or 'the front'}",
            f"{army.get('owner') or 'Unknown owner'} has about {strength} units in "
            f"{army.get('province') or 'an unnamed province'}.",
            "Scout it, then attack with a stack twice its size if the scout confirms it.",
            "A smaller enemy stack cannot hold a province against a larger force for long.",
            "Low", "Hidden units, bunkers and reinforcements change the fight.",
            [], "The exact unit list from a battle panel."))
    return out


def retrieve(campaign_id: int, question: str, limit: int = 20, path=None) -> list[dict]:
    """Records that match the words of the question, newest first on ties."""
    words = [word for word in re.findall(r"[a-z0-9]+", question.lower())
             if word not in STOP and len(word) > 2]
    rows = intel.records(campaign_id, include_stale=True, limit=2000, path=path)
    if not rows:
        return []
    scored = []
    for row in rows:
        haystack = " ".join(str(row.get(key) or "") for key in
                            ("subject", "attribute", "value", "notes", "screen")).lower()
        score = 0
        for word in words:
            if word in haystack:
                # A province or country name is a stronger match than a generic word.
                score += 3 if word in (row["subject"] or "").lower() else 1
        if score:
            scored.append((score, row["observed_at"], row))
    if not scored:
        # Nothing matched: fall back to the newest records so the answer has a base.
        return rows[:limit]
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [row for _, _, row in scored[:limit]]


def context_for(campaign_id: int, question: str, path=None) -> str:
    gaps = [gap for gap in intel.missing(campaign_id, path=path) if gap["state"] != "fresh"]
    rows = retrieve(campaign_id, question, path=path)
    lines = []
    try:
        intent = command.context_text(campaign_id, path=path)
    except Exception:                     # noqa: BLE001 - chat still works without intent
        intent = ""
    if intent:
        lines.append(intent)
        lines.append("")
    try:
        military_context = military.context_text(campaign_id, path=path)
    except Exception:                     # noqa: BLE001 - chat still works without it
        military_context = ""
    if military_context:
        lines.append(military_context)
        lines.append("")
    if rows:
        lines.append("Campaign records (id, kind, subject, attribute, value, confidence, seen):")
        for row in rows:
            lines.append(f"#{row['id']} {row['kind']} | {row['subject']} | "
                         f"{row['attribute'] or '-'} | {row['value'] or '-'} | "
                         f"{row['confidence']:.0%} | {row['observed_at'][:16]}"
                         + (" | STALE" if row["stale"] else ""))
    else:
        lines.append("The campaign database has no records yet.")
    if gaps:
        lines.append("Missing or outdated: " + ", ".join(gap["label"] for gap in gaps) + ".")
    return "\n".join(lines)


CHAT_SYSTEM = """You are the strategic intelligence officer for one Call of War campaign.
Use only the campaign records and the player-confirmed Campaign Command Center given to you.
The player's objectives, restrictions and agreements take priority. Never recommend hostile
action against a side covered by an active player-confirmed agreement or instruction, unless
the information shows a verified violation. If a draft idea conflicts with the player's
intent, say so and offer advice that respects it.
Separate confirmed intelligence from provisional or assumed facts. Military capability is
not hostile intent. An army that leaves view is last known, not destroyed. Never say an
agreement is abandoned automatically; only the player changes it. Final decisions are the
player's. When information is missing, name the in-game panel to open.
Do not add numbers that are not in the records.
If the records do not answer the question, say what screen the player must collect next.
Mention the record ids you used, like #12.
Be short: at most six sentences, then a line that starts with "Confidence:" and one that
starts with "Risks:".
Account for dice rolls: Call of War combat has a random roll, so never promise a victory.
"""


def chat_prompt(question: str, context: str, nation: str = "") -> str:
    head = f"Campaign nation: {nation}.\n" if nation else ""
    return (f"{head}Campaign records:\n{context}\n\n"
            f"Question from the player: {question}\n"
            "Answer with the records above only.")


def rough_plan_hours(stock: float, per_hour: float) -> float | None:
    """Helper for the dashboard: hours until a stockpile at this rate is empty."""
    if not per_hour or per_hour <= 0:
        return None
    return math.floor(stock / per_hour)
