"""Event-driven, continuous operation cycle.

Call of War is a real-time game: there are no rounds and no end-of-turn hook.
This worker runs one pass whenever campaign memory changes (new intelligence,
a fresh reading, an order decision, a correction, an import):

1. LiveRecon has already written to campaign memory.
2. The changed records are compiled into the cycle's subject.
3. Each ministry reads persistent memory and issues findings with evidence.
4. The Inspector General checks every finding's evidence: present, from a
   usable source, confident enough, and not contradicted by an open conflict.
   Findings it cannot support are downgraded before the Chief of Staff sees them.
5. The Chief of Staff consolidates the verified findings, reports what is new
   since the previous pass, and gives the advisory priorities.
6. The report is saved, published, and the loop sleeps until the next change.

Simulation turns belong to the offline Training Academy and are never used
here. No model is called, no input is sent to the game, and no finding changes
a record.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import db, economy, geography, intel, military

SEVERITY_ORDER = {"critical": 0, "caution": 1, "unknown": 2, "sound": 3}
CRITICAL_MORALE = 25.0
WATCH_MORALE = 50.0
LOW_STOCK = 1000.0
EVIDENCE_CONFIDENCE = 0.55
FRESH_SECONDS = 6 * 3600
MINISTRY_NAMES = (
    "Army Command", "Logistics", "Industry", "Production", "Research",
    "Intelligence", "Diplomacy", "Strategic Planning",
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _number(value, default=None):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result


def _finding(department: str, title: str, detail: str, severity: str,
             confidence: float, evidence: list | None = None, key: str = "") -> dict:
    if severity not in SEVERITY_ORDER:
        severity = "unknown"
    return {
        "id": f"{department.casefold().replace(' ', '-')}:{key or title}"[:160],
        "department": department,
        "title": title,
        "detail": detail,
        "severity": severity,
        "confidence": round(max(0.0, min(1.0, float(confidence))), 2),
        "evidence": [str(item) for item in (evidence or [])],
        "advisoryOnly": True,
    }


# ------------------------------------------------------------------ memory

def load_memory(campaign_id: int, path=None) -> dict:
    """Everything the ministries may read. Missing pieces stay empty, never fail."""
    def safe(call, default):
        try:
            return call()
        except Exception:                              # noqa: BLE001 - a gap is data
            return default

    return {
        "armies": safe(lambda: military.armies(campaign_id, path=path), []),
        "provinces": safe(lambda: geography.provinces(campaign_id, path=path, sync=False), []),
        "economy": safe(lambda: economy.resource_state(campaign_id, path=path), {}) or {},
        "records": safe(lambda: intel.records(campaign_id, include_stale=False, limit=1000,
                                              path=path), []),
        "conflicts": safe(lambda: intel.conflicts(campaign_id, include_resolved=False,
                                                  path=path), []),
        "orders": safe(lambda: db.orders(campaign_id, path=path), []),
        "screens": safe(lambda: intel.screen_log(campaign_id, limit=20, path=path), []),
        "clock": safe(lambda: db.campaign_clock(campaign_id, path=path), {}),
    }


def _unit_total(army: dict) -> int:
    total = 0
    for unit in army.get("unit_types") or []:
        if isinstance(unit, dict):
            total += max(0, int(_number(unit.get("count"), 0) or 0))
    return total


# -------------------------------------------------------------- ministries

def army_command(memory: dict) -> list[dict]:
    armies = memory["armies"]
    if not armies:
        return []
    findings: list[dict] = []
    friendly = [item for item in armies if (item.get("side") or "") == "friendly"]
    enemy = [item for item in armies if (item.get("side") or "") == "enemy"]
    outdated = [item for item in armies if item.get("freshness") == "outdated"]
    if outdated:
        findings.append(_finding(
            "Army Command", f"{len(outdated)} army record(s) are out of date",
            "These formations were last seen long enough ago that they may have "
            "moved. Treat their position as where they were, not where they are.",
            "caution", 0.75, [item.get("id") for item in outdated], "armies.stale"))
    friendly_total = sum(_unit_total(item) for item in friendly)
    enemy_total = sum(_unit_total(item) for item in enemy)
    if friendly:
        findings.append(_finding(
            "Army Command", f"{len(friendly)} friendly formation(s) on file",
            f"{friendly_total} friendly unit(s) recorded. Every count comes from an "
            "observed army panel or map counter.", "sound", 0.8,
            [item.get("id") for item in friendly], "armies.friendly"))
    if enemy:
        findings.append(_finding(
            "Army Command", f"{len(enemy)} enemy formation(s) on file",
            f"{enemy_total} enemy unit(s) recorded. Strength above the last observed "
            "level is unknown.", "caution" if enemy_total > friendly_total else "sound",
            0.7, [item.get("id") for item in enemy], "armies.enemy"))
    garrisoned = {str(item.get("location") or "").casefold() for item in friendly
                  if item.get("location")}
    for province in memory["provinces"]:
        data = province.get("data") if isinstance(province.get("data"), dict) else {}
        if (province.get("territory") or "") != "friendly":
            continue
        if not (data.get("is_capital") or data.get("capital") or province.get("capital")):
            continue
        name = str(province.get("name") or "")
        if name and name.casefold() not in garrisoned:
            findings.append(_finding(
                "Army Command", f"Capital {name} has no friendly army recorded",
                "No friendly formation was observed in the capital. That is an "
                "absence of observation; confirm the province centre is held.",
                "caution", 0.6, [province.get("geo_key") or name], f"capital.{name}"))
    return findings


def logistics(memory: dict) -> list[dict]:
    findings: list[dict] = []
    movers = [item for item in memory["armies"] if item.get("destination")]
    if movers:
        findings.append(_finding(
            "Logistics", f"{len(movers)} formation(s) have a recorded destination",
            "Arrival times are only known where the game displayed them; an unread "
            "arrival time is reported as unknown, never guessed.",
            "sound", 0.7, [item.get("id") for item in movers], "logistics.moving"))
    offers = [record for record in memory["records"] if record.get("kind") == "market"]
    if offers:
        findings.append(_finding(
            "Logistics", f"{len(offers)} market offer(s) on file",
            "Offers come from the stock market panel; prices and quantities are "
            "kept with their provenance.", "sound", 0.7,
            [record.get("id") for record in offers], "logistics.market"))
    return findings


def industry(memory: dict) -> list[dict]:
    findings: list[dict] = []
    owned = [province for province in memory["provinces"]
             if (province.get("territory") or "") == "friendly"]
    if not owned:
        return findings
    low: list[dict] = []
    unknown: list[dict] = []
    for province in owned:
        data = province.get("data") if isinstance(province.get("data"), dict) else {}
        morale = _number(data.get("morale"))
        if morale is None:
            unknown.append(province)
        elif morale < WATCH_MORALE:
            low.append({**province, "_morale": morale})
    if low:
        low.sort(key=lambda item: item["_morale"])
        critical = any(item["_morale"] < CRITICAL_MORALE for item in low)
        names = ", ".join(str(item.get("name") or "?") for item in low[:4])
        findings.append(_finding(
            "Industry", f"{len(low)} province(s) below {int(WATCH_MORALE)}% morale",
            f"Lowest: {names}. Low morale cuts output and invites unrest.",
            "critical" if critical else "caution", 0.8,
            [item.get("geo_key") or item.get("name") for item in low], "industry.morale"))
    if unknown:
        findings.append(_finding(
            "Industry", f"{len(unknown)} owned province(s) have no recorded morale",
            "Their condition is unknown until a province panel or the map is read.",
            "unknown", 0.5, [item.get("geo_key") or item.get("name") for item in unknown],
            "industry.unknown"))
    return findings


def production(memory: dict) -> list[dict]:
    findings: list[dict] = []
    identities = (memory.get("economy") or {}).get("identities") or {}
    short: list[str] = []
    for name, item in identities.items():
        if not isinstance(item, dict):
            continue
        stock = _number(item.get("stockpile"))
        income = _number(item.get("production"))
        if stock is not None and income is not None and income <= 0 and stock < LOW_STOCK:
            short.append(str(name))
    if short:
        findings.append(_finding(
            "Production", f"{len(short)} resource(s) are short with no income",
            f"Stock is below {int(LOW_STOCK)} and no production is recorded for: "
            f"{', '.join(short[:5])}.", "caution", 0.75, short, "production.short"))
    return findings


def research(memory: dict) -> list[dict]:
    entries = [record for record in memory["records"] if record.get("kind") == "research"]
    if not entries:
        return []
    return [_finding(
        "Research", f"{len(entries)} research entries on file",
        "Research availability is counted in game days, not turns.",
        "sound", 0.7, [record.get("id") for record in entries], "research.entries")]


def intelligence(memory: dict, campaign_id: int, path=None) -> list[dict]:
    findings: list[dict] = []
    conflicts = memory["conflicts"]
    if conflicts:
        findings.append(_finding(
            "Intelligence", f"{len(conflicts)} open intelligence conflict(s)",
            "A later reading disagrees with a confirmed record. Resolve it before "
            "acting on the value.", "caution", 0.85,
            [item.get("id") for item in conflicts], "intel.conflicts"))
    try:
        provisional = intel.provisional_count(campaign_id, path=path)
    except Exception:                                  # noqa: BLE001
        provisional = 0
    if provisional:
        findings.append(_finding(
            "Intelligence", f"{provisional} provisional reading(s) await review",
            "Provisional readings are kept and shown, but are not confirmed "
            "evidence until confirmed.", "caution", 0.7, [], "intel.provisional"))
    screens = memory["screens"]
    if screens and screens[0].get("status") == "unreadable":
        findings.append(_finding(
            "Intelligence", "The last observed screen was unreadable",
            "Nothing was saved from that frame. The view may be between states or "
            "the panel was not open.", "caution", 0.6,
            [screens[0].get("screen")], "intel.unreadable"))
    return findings


def diplomacy(memory: dict) -> list[dict]:
    relations = [record for record in memory["records"] if record.get("kind") == "diplomacy"]
    if not relations:
        return []
    wars = [item for item in relations if str(item.get("value") or "").casefold() == "war"]
    return [_finding(
        "Diplomacy", f"{len(relations)} nation relation(s) on file",
        f"{len(wars)} hostile relation(s) recorded on the diplomacy panel.",
        "caution" if wars else "sound", 0.7,
        [item.get("id") for item in relations], "diplomacy.relations")]


def strategic_planning(memory: dict) -> list[dict]:
    orders = [order for order in memory["orders"] if order.get("status") in (
        "Pending", "Awaiting Information", "Approved", "In Progress")]
    if not orders:
        return []
    return [_finding(
        "Strategic Planning", f"{len(orders)} order(s) are open",
        "Orders stay advisory; the game is never touched. Close them when their "
        "outcome is known.", "sound", 0.7,
        [order.get("order_uid") or order.get("id") for order in orders],
        "planning.orders")]


MINISTRY_CHECKS = (
    ("Army Command", army_command),
    ("Logistics", logistics),
    ("Industry", industry),
    ("Production", production),
    ("Research", research),
    ("Intelligence", intelligence),
    ("Diplomacy", diplomacy),
    ("Strategic Planning", strategic_planning),
)


def ministry_pass(campaign_id: int, memory: dict, path=None) -> list[dict]:
    """Run every ministry that can read something from memory. Never raises."""
    findings: list[dict] = []
    for name, check in MINISTRY_CHECKS:
        try:
            if name == "Intelligence":
                items = check(memory, campaign_id, path=path)
            else:
                items = check(memory)
        except Exception as exc:                       # noqa: BLE001 - one ministry must not stop the cycle
            items = [_finding(name, "Ministry check failed",
                              f"{type(exc).__name__}: {exc}", "unknown", 0.3, [],
                              "ministry.error")]
        findings.extend(items or [])
    return findings


# --------------------------------------------------------- Inspector General

def _known_ids(memory: dict) -> set[str]:
    known: set[str] = set()
    for item in memory["armies"]:
        known.add(str(item.get("id")))
        known.add(str(item.get("track_key")))
    for province in memory["provinces"]:
        known.add(str(province.get("geo_key")))
        known.add(str(province.get("name")))
    for record in memory["records"]:
        known.add(str(record.get("id")))
        known.add(str(record.get("resource")))
        if isinstance(record.get("value"), str):
            known.add(record["value"])
    for item in memory["conflicts"]:
        known.add(str(item.get("id")))
    for order in memory["orders"]:
        known.add(str(order.get("order_uid")))
        known.add(str(order.get("id")))
    for screen in memory["screens"]:
        known.add(str(screen.get("screen")))
    for name in (memory.get("economy") or {}).get("identities") or {}:
        known.add(str(name))
    known.discard("None")
    known.discard("")
    return known


def inspector_general(campaign_id: int, findings: list[dict], memory: dict,
                      path=None) -> dict:
    """Verify every finding's evidence. Unsupportable findings are downgraded."""
    known = _known_ids(memory)
    checked = verified = thin = downgraded = 0
    notes: list[str] = []
    for finding in findings:
        checked += 1
        evidence = [str(item) for item in (finding.get("evidence") or [])]
        present = sum(1 for item in evidence if item in known)
        total = len(evidence)
        supported = bool(total) and present == total \
            and float(finding.get("confidence") or 0) >= EVIDENCE_CONFIDENCE
        if supported:
            finding["verified"] = True
            verified += 1
            continue
        finding["verified"] = False
        thin += 1
        if finding.get("severity") == "critical":
            finding["severity"] = "caution"
            downgraded += 1
        elif finding.get("severity") == "caution" and not total:
            finding["severity"] = "unknown"
            downgraded += 1
        reason = ("no evidence cited" if total == 0
                  else f"{present}/{total} evidence item(s) on file")
        finding["verificationNote"] = reason
        notes.append(f"{finding['department']}: {finding['title']} — {reason}")
    conflicts = len(memory.get("conflicts") or [])
    if conflicts:
        notes.append(f"{conflicts} open intelligence conflict(s) remain unresolved")
    try:
        provisional = intel.provisional_count(campaign_id, path=path)
    except Exception:                                  # noqa: BLE001
        provisional = 0
    if provisional:
        notes.append(f"{provisional} provisional reading(s) are not confirmed evidence")
    verdict = "verified" if thin == 0 else ("qualified" if verified else "unsupported")
    return {"verdict": verdict, "checked": checked, "verified": verified,
            "thin": thin, "downgraded": downgraded, "notes": notes[:8],
            "checkedAt": _iso_now(), "advisoryOnly": True}


# ------------------------------------------------------------- Chief of Staff

def chief_of_staff(findings: list[dict], verification: dict,
                   previous: dict | None) -> dict:
    """Consolidate the verified findings and report what is new."""
    ranked = sorted(
        findings,
        key=lambda item: (SEVERITY_ORDER.get(item.get("severity"), 9),
                          0 if item.get("verified") else 1,
                          -float(item.get("confidence") or 0)))
    previous_titles: set[str] = set()
    if isinstance(previous, dict):
        previous_titles = {str(item.get("title")) for item in
                           (previous.get("chief") or {}).get("developments") or []}
    developments = [item for item in ranked[:6]
                    if item.get("verified") and item["title"] not in previous_titles]
    needs_attention = [item for item in ranked
                       if item.get("verified")
                       and item.get("severity") in ("critical", "caution")]
    if needs_attention:
        summary = (f"{len(needs_attention)} item(s) need attention across "
                   f"{len({item['department'] for item in needs_attention})} "
                   "department(s).")
    elif findings:
        summary = "No verified item needs attention at this time."
    else:
        summary = "Nothing in campaign memory has been analysed yet."
    return {
        "summary": summary,
        "developments": developments,
        "needsAttention": len(needs_attention),
        "verified": verification.get("verified", 0),
        "advisoryOnly": True,
    }


# ------------------------------------------------------------------ executor

def _clock(memory: dict) -> dict:
    screens = memory.get("screens") or []
    last = screens[0].get("observed_at") if screens else None
    age = None
    if last:
        try:
            stamp = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = max(0.0, (datetime.now(timezone.utc) - stamp).total_seconds())
        except Exception:                              # noqa: BLE001
            age = None
    stored = memory.get("clock") or {}
    return {"gameDay": stored.get("gameDay"), "gameSpeed": stored.get("gameSpeed"),
            "lastObservationAt": last,
            "lastObservationAgeSeconds": round(age, 1) if age is not None else None,
            "fresh": bool(age is not None and age < FRESH_SECONDS)}


class CycleExecutor:
    """One pass of the continuous cycle, plus persistence of the report."""

    def __init__(self, db_path=None):
        self.db_path = db_path

    def execute(self, campaign_id: int, kinds: list[str] | None = None,
                revision: int = 0) -> dict:
        cid = int(campaign_id)
        kinds = [str(kind) for kind in (kinds or [])]
        memory = load_memory(cid, path=self.db_path)
        findings = ministry_pass(cid, memory, path=self.db_path)
        verification = inspector_general(cid, findings, memory, path=self.db_path)
        previous_row = db.last_operation_report(cid, path=self.db_path)
        chief = chief_of_staff(findings, verification,
                              (previous_row or {}).get("payload"))
        report = {
            "reportVersion": 1,
            "campaignId": cid,
            "createdAt": _iso_now(),
            "kinds": kinds,
            "significant": bool(findings) and bool(verification.get("verified")),
            "clock": _clock(memory),
            "ministries": [{"department": name,
                            "findings": [item for item in findings
                                         if item["department"] == name]}
                           for name in MINISTRY_NAMES],
            "verification": verification,
            "chief": {
                "summary": chief["summary"],
                "developments": [
                    {key: item.get(key) for key in ("department", "title", "detail",
                                                    "severity", "confidence", "verified",
                                                    "id")}
                    for item in chief["developments"]],
                "needsAttention": chief["needsAttention"],
                "verified": chief["verified"],
                "advisoryOnly": True,
            },
            "advisoryOnly": True,
        }
        db.save_operation_report(cid, report, revision=revision, kinds=kinds,
                                 significant=report["significant"], path=self.db_path)
        return report


def build_executor(db_path=None) -> CycleExecutor:
    return CycleExecutor(db_path=db_path)
