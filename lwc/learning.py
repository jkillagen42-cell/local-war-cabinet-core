"""Persistent experience memory, lessons and controlled knowledge transfer.

Lightweight local memory only: SQLite records, experience replay, strategic
rule refinement and retrieval. No neural-network retraining and no network.
Training lessons stay in the academy database. Only promoted, evidence-backed
validated strategic lessons are visible to the Campaign Advisor.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import academy_sim, training

MIN_EVIDENCE = 3
MIN_CONFIDENCE = 0.65

KNOWLEDGE_CATEGORIES = (
    "confirmed_game_mechanics",
    "observed_gameplay_evidence",
    "experimental_strategies",
    "unverified_hypotheses",
    "validated_strategic_lessons",
)
KNOWLEDGE_LABELS = {
    "confirmed_game_mechanics": "Confirmed game mechanics",
    "observed_gameplay_evidence": "Observed gameplay evidence",
    "experimental_strategies": "Experimental strategies",
    "unverified_hypotheses": "Unverified hypotheses",
    "validated_strategic_lessons": "Validated strategic lessons",
}
LESSON_STATUS_LABELS = {
    "experimental": "Experimental lesson",
    "supervisor_endorsed": "Endorsed by supervisor",
    "challenged": "Challenged by supervisor",
    "rejected": "Rejected",
    "promoted": "Promoted to Campaign Advisor",
}
TRUSTED_CATEGORIES = ("validated_strategic_lessons",)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (json.JSONDecodeError, TypeError):
        return default


# ----------------------------------------------------------- decisions/memory

def record_decision(campaign_id: int, turn: int, kind: str, chosen: dict,
                    alternatives: list | None = None, reasoning: str = "",
                    expected: dict | None = None, confidence: float | None = None) -> int:
    training.init_academy()
    with training.campaign_conn(campaign_id) as conn:
        cur = conn.execute(
            "INSERT INTO decision (turn, kind, chosen_json, alternatives_json, reasoning, "
            "expected_json, outcome_status, confidence, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (int(turn), str(kind), json.dumps(chosen or {}),
             json.dumps(alternatives or []), str(reasoning or ""),
             json.dumps(expected or {}), "pending",
             float(confidence if confidence is not None else 0.55), _now()))
        return int(cur.lastrowid)


def apply_outcome(campaign_id: int, decision_id: int, actual: dict,
                  mistakes: list | None = None) -> dict:
    with training.campaign_conn(campaign_id) as conn:
        row = conn.execute("SELECT * FROM decision WHERE id = ?",
                           (int(decision_id),)).fetchone()
        if row is None:
            raise ValueError(f"Unknown decision {decision_id}")
        expected = _loads(row["expected_json"], {})
        actual = dict(actual or {})
        mistakes_list = list(mistakes if mistakes is not None else actual.get("mistakes") or [])
        exp_obj = float(expected.get("objective_delta", 0.0) or 0.0)
        exp_score = float(expected.get("score_delta", 0.0) or 0.0)
        act_obj = float(actual.get("objective_delta", 0.0) or 0.0)
        act_score = float(actual.get("score_delta", 0.0) or 0.0)
        met = (act_obj >= max(0.5, exp_obj * 0.5) and act_score >= max(0.5, exp_score * 0.5)
               and not mistakes_list)
        if met:
            status = "success"
        elif act_obj >= 0 and act_score >= 0 and len(mistakes_list) <= 1:
            status = "partial"
        else:
            status = "failure"
            if not mistakes_list:
                mistakes_list.append("expected_outcome_not_met")
        score = round(act_obj - exp_obj * 0.4 + act_score * 0.5, 2)
        base_conf = float(row["confidence"] or 0.55)
        new_conf = max(0.05, min(0.95, base_conf + (0.08 if status == "success"
                                                   else -0.10 if status == "failure" else 0.0)))
        conn.execute(
            "UPDATE decision SET actual_json = ?, score = ?, outcome_status = ?, "
            "mistakes_json = ?, confidence = ?, evaluated_at = ? WHERE id = ?",
            (json.dumps(actual), score, status, json.dumps(mistakes_list), round(new_conf, 2),
             _now(), int(decision_id)))
    return {"id": int(decision_id), "outcome_status": status, "score": score,
            "mistakes": mistakes_list, "confidence": round(new_conf, 2)}


def _decision_dict(row) -> dict:
    data = dict(row)
    data["chosen"] = _loads(data.get("chosen_json"), {})
    data["alternatives"] = _loads(data.get("alternatives_json"), [])
    data["expected"] = _loads(data.get("expected_json"), {})
    data["actual"] = _loads(data.get("actual_json"), {})
    data["mistakes"] = _loads(data.get("mistakes_json"), [])
    data["reassessment"] = _loads(data.get("reassessment_json"), None)
    return data


def decisions(campaign_id: int, limit: int = 250, outcome: str | None = None) -> list[dict]:
    with training.campaign_conn(campaign_id) as conn:
        if outcome:
            rows = conn.execute(
                "SELECT * FROM decision WHERE outcome_status = ? ORDER BY id DESC LIMIT ?",
                (outcome, int(limit))).fetchall()
        else:
            rows = conn.execute("SELECT * FROM decision ORDER BY id DESC LIMIT ?",
                                (int(limit),)).fetchall()
    return [_decision_dict(row) for row in rows]


def decision(campaign_id: int, decision_id: int) -> dict | None:
    with training.campaign_conn(campaign_id) as conn:
        row = conn.execute("SELECT * FROM decision WHERE id = ?",
                           (int(decision_id),)).fetchone()
    return _decision_dict(row) if row else None


def experience_replay(campaign_id: int, limit: int = 10) -> list[dict]:
    """Return the most informative past decisions for review and rule refinement."""
    rows = decisions(campaign_id, limit=400)
    evaluated = [row for row in rows if row.get("outcome_status") != "pending"]

    def weight(row):
        status = row.get("outcome_status")
        base = 2.0 if status == "failure" else 1.2 if status == "partial" else 0.8
        return base + abs(float(row.get("score") or 0.0)) * 0.05 + len(row.get("mistakes") or []) * 0.4

    evaluated.sort(key=weight, reverse=True)
    return evaluated[:max(1, int(limit))]


def outcome_summary(campaign_id: int) -> dict:
    rows = decisions(campaign_id, limit=2000)
    counts = {"success": 0, "partial": 0, "failure": 0, "pending": 0}
    mistakes: dict[str, int] = {}
    for row in rows:
        status = row.get("outcome_status") or "pending"
        counts[status] = counts.get(status, 0) + 1
        for item in row.get("mistakes") or []:
            mistakes[str(item)] = mistakes.get(str(item), 0) + 1
    return {"total": len(rows), "outcomes": counts, "mistakes": mistakes,
            "evaluated": len(rows) - counts["pending"]}


def record_exercise_result(campaign_id: int) -> dict:
    state = training.load_state(campaign_id)
    result = academy_sim.evaluate_exercise(state)
    scenario = academy_sim.scenario_info(state.get("scenario", "economic_development"))
    with training.campaign_conn(campaign_id) as conn:
        cur = conn.execute(
            "INSERT INTO exercise_result (exercise_key, category, title, status, score, turns, "
            "turns_target, notes, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (state.get("scenario"), result.get("category"), scenario.get("title"),
             result.get("status"), float(result.get("score") or 0),
             int(result.get("turn") or 0), int(result.get("max_turns") or 0),
             "; ".join(result.get("incomplete_mechanics") or [])[:500], _now()))
        result["result_id"] = int(cur.lastrowid)
    return result


def exercise_results(campaign_id: int, limit: int = 50) -> list[dict]:
    with training.campaign_conn(campaign_id) as conn:
        rows = conn.execute("SELECT * FROM exercise_result ORDER BY id DESC LIMIT ?",
                            (int(limit),)).fetchall()
    return [dict(row) for row in rows]


# -------------------------------------------------------------------- lessons

def _lesson_dict(conn, row) -> dict:
    data = dict(row)
    data["source_decision_ids"] = _loads(data.get("source_decisions"), [])
    data["status_label"] = LESSON_STATUS_LABELS.get(data.get("status"), data.get("status"))
    data["revisions"] = [dict(item) for item in conn.execute(
        "SELECT id, version, action, note, created_at FROM lesson_revision "
        "WHERE lesson_id = ? ORDER BY id DESC", (row["id"],)).fetchall()]
    return data


def _lesson_snapshot(row) -> dict:
    data = dict(row) if not isinstance(row, dict) else dict(row)
    data.pop("revisions", None)
    data.pop("status_label", None)
    return data


def lessons(campaign_id: int | None = None, status: str | None = None) -> list[dict]:
    with training.academy_conn() as conn:
        if campaign_id is not None and status:
            rows = conn.execute("SELECT * FROM lesson WHERE campaign_id = ? AND status = ? "
                                "ORDER BY updated_at DESC, id DESC", (int(campaign_id), status)).fetchall()
        elif campaign_id is not None:
            rows = conn.execute("SELECT * FROM lesson WHERE campaign_id = ? ORDER BY updated_at DESC, "
                                "id DESC", (int(campaign_id),)).fetchall()
        elif status:
            rows = conn.execute("SELECT * FROM lesson WHERE status = ? ORDER BY updated_at DESC, "
                                "id DESC", (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM lesson ORDER BY updated_at DESC, id DESC").fetchall()
        return [_lesson_dict(conn, row) for row in rows]


def lesson(lesson_id: int) -> dict | None:
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM lesson WHERE id = ?", (int(lesson_id),)).fetchone()
        return _lesson_dict(conn, row) if row else None


def lesson_revisions(lesson_id: int) -> list[dict]:
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM lesson_revision WHERE lesson_id = ? ORDER BY id DESC",
                            (int(lesson_id),)).fetchall()
    return [dict(row) for row in rows]


def extract_lessons(campaign_id: int, min_evidence: int = 2) -> list[dict]:
    """Refine strategic rules from evaluated decisions. New lessons are experimental only."""
    state = training.load_state(campaign_id)
    scenario_key = state.get("scenario", "economic_development")
    scenario = academy_sim.scenario_info(scenario_key)
    rows = [row for row in decisions(campaign_id, limit=2000)
            if row.get("outcome_status") in ("success", "partial", "failure")]
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["kind"], []).append(row)
    created: list[int] = []
    stamp = _now()
    with training.academy_conn() as conn:
        for kind, group in groups.items():
            if len(group) < max(1, int(min_evidence)):
                continue
            success = sum(1 for row in group if row.get("outcome_status") == "success")
            failure = sum(1 for row in group if row.get("outcome_status") == "failure")
            total = len(group)
            confidence = round((success + 0.5) / (total + 2.0), 2)
            action_label = academy_sim.ACTION_LABELS.get(kind, kind)
            if success >= failure and success > 0:
                statement = (f"In scenario '{scenario.get('title')}', {action_label.lower()} met or "
                             f"beat the expected practice outcome in {success} of {total} evaluated "
                             "decisions.")
                confidence = round((success + 0.5) / (total + 2.0), 2)
            elif failure > 0:
                statement = (f"In scenario '{scenario.get('title')}', {action_label.lower()} missed "
                             f"the expected practice outcome in {failure} of {total} evaluated "
                             "decisions; review preconditions, resources and alternatives.")
            else:
                statement = (f"In scenario '{scenario.get('title')}', {action_label.lower()} produced "
                             f"only partial outcomes in {total} evaluated decisions; the evidence "
                             "does not yet show a reliable gain. Review preconditions and alternatives.")
            source_ids = [row["id"] for row in group]
            existing = conn.execute(
                "SELECT * FROM lesson WHERE campaign_id = ? AND scenario = ? AND decision_kind = ? "
                "ORDER BY id DESC LIMIT 1", (int(campaign_id), scenario_key, kind)).fetchone()
            payload = (scenario_key, kind, scenario.get("category"), statement, confidence, total,
                       success, failure, json.dumps(source_ids), stamp)
            if existing is None:
                cur = conn.execute(
                    "INSERT INTO lesson (campaign_id, scenario, decision_kind, category, statement, "
                    "status, confidence, evidence_count, success_count, failure_count, "
                    "source_decisions, version, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                    (int(campaign_id), scenario_key, kind, scenario.get("category"), statement,
                     "experimental", confidence, total, success, failure, json.dumps(source_ids),
                     stamp, stamp))
                lesson_id = int(cur.lastrowid)
                new_row = conn.execute("SELECT * FROM lesson WHERE id = ?", (lesson_id,)).fetchone()
                conn.execute(
                    "INSERT INTO lesson_revision (lesson_id, version, action, snapshot_json, note, "
                    "created_at) VALUES (?,?,?,?,?,?)",
                    (lesson_id, 1, "created", json.dumps(_lesson_snapshot(new_row)), "From training decisions",
                     stamp))
            else:
                old_snapshot = _lesson_snapshot(existing)
                new_status = ("experimental" if existing["status"] != "promoted"
                              else "promoted")
                version = int(existing["version"]) + 1
                conn.execute(
                    "UPDATE lesson SET statement = ?, status = ?, confidence = ?, evidence_count = ?, "
                    "success_count = ?, failure_count = ?, source_decisions = ?, version = ?, "
                    "updated_at = ? WHERE id = ?",
                    (statement, new_status, confidence, total, success, failure,
                     json.dumps(source_ids), version, stamp, existing["id"]))
                new_row = conn.execute("SELECT * FROM lesson WHERE id = ?",
                                       (existing["id"],)).fetchone()
                conn.execute(
                    "INSERT INTO lesson_revision (lesson_id, version, action, snapshot_json, note, "
                    "created_at) VALUES (?,?,?,?,?,?)",
                    (existing["id"], version, "updated", json.dumps(_lesson_snapshot(new_row)),
                     f"Evidence now {total} decisions ({success} success, {failure} failure)",
                     stamp))
                lesson_id = int(existing["id"])
            created.append(lesson_id)
    training.record_event(campaign_id, "lessons", "Lessons refined",
                         {"lesson_ids": created,
                          "note": "Experimental lessons only; supervisor must endorse and validate."},
                         turn=int(state.get("turn", 0)))
    return [lesson(item) for item in created if lesson(item)]


def revisit_decisions(campaign_id: int, lesson_id: int | None = None) -> dict:
    """Re-read previous decisions when lessons improve. Actual outcomes are never changed."""
    relevant = lessons(campaign_id)
    if lesson_id is not None:
        picked = [item for item in relevant if int(item["id"]) == int(lesson_id)]
        relevant = picked or relevant
    relevant = [item for item in relevant
                if item.get("status") in ("experimental", "supervisor_endorsed", "promoted",
                                           "challenged")]
    rows = decisions(campaign_id, limit=500)
    reviewed = 0
    stamp = _now()
    with training.campaign_conn(campaign_id) as conn:
        for row in rows:
            matches = []
            for item in relevant:
                if item.get("decision_kind") == row.get("kind"):
                    matches.append({
                        "lesson_id": item["id"],
                        "lesson_version": item["version"],
                        "status": item["status"],
                        "confidence": item["confidence"],
                        "statement": item["statement"],
                        "relation": "same action in this scenario",
                    })
            if not matches:
                continue
            previous = _loads(row.get("reassessment_json"), {})
            count = int(previous.get("review_count", 0)) + 1
            payload = {
                "review_count": count,
                "reviewed_at": stamp,
                "lessons": matches[:5],
                "note": ("Revisited with current lessons. Actual outcome is preserved; use the "
                         "lessons as advisory context for future decisions."),
                "actual_outcome_kept": row.get("outcome_status"),
            }
            conn.execute(
                "UPDATE decision SET reassessment_json = ?, reviewed_at = ?, lesson_id = ? "
                "WHERE id = ?",
                (json.dumps(payload), stamp, matches[0]["lesson_id"], row["id"]))
            reviewed += 1
    training.record_event(campaign_id, "revisit", "Previous decisions revisited",
                         {"reviewed": reviewed, "lessons": [item["id"] for item in relevant]})
    return {"reviewed": reviewed, "lessons_considered": len(relevant), "reviewed_at": stamp}


# ---------------------------------------------------------- knowledge transfer

def _knowledge_dict(conn, row) -> dict:
    data = dict(row)
    data["source_refs"] = _loads(data.get("source_refs"), [])
    data["active"] = bool(data.get("active"))
    data["category_label"] = KNOWLEDGE_LABELS.get(data.get("category"), data.get("category"))
    data["trusted"] = bool(data.get("active")) and data.get("status") == "promoted" \
        and data.get("category") in TRUSTED_CATEGORIES
    data["revisions"] = [dict(item) for item in conn.execute(
        "SELECT id, version, action, note, created_at FROM knowledge_revision "
        "WHERE item_id = ? ORDER BY id DESC", (row["id"],)).fetchall()]
    return data


def _knowledge_snapshot(row) -> dict:
    data = dict(row) if not isinstance(row, dict) else dict(row)
    data.pop("revisions", None)
    data.pop("category_label", None)
    data.pop("trusted", None)
    data.pop("source_refs", None)
    return data


def propose_knowledge(category: str, title: str, content: str, evidence_count: int = 0,
                      confidence: float = 0.0, source_refs: list | None = None,
                      campaign_id: int | None = None, lesson_id: int | None = None) -> dict:
    """Add an item in its own category. Nothing becomes trusted automatically."""
    if category not in KNOWLEDGE_CATEGORIES:
        raise ValueError(f"Unknown knowledge category: {category}")
    if category in ("confirmed_game_mechanics", "observed_gameplay_evidence") and not source_refs:
        raise ValueError("Confirmed mechanics and observed evidence need source references.")
    refs = list(source_refs or [])
    if category == "confirmed_game_mechanics":
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            origin = str(ref.get("source") or ref.get("origin") or "").lower()
            if (ref.get("practice_only") is True or "simulat" in origin
                    or origin in ("academy_sim", "practice", "practice_only")
                    or ref.get("practice_value") is True):
                raise ValueError("Practice-only simulation values cannot become confirmed game mechanics.")
        text = f"{title} {content}".lower()
        if "practice-only" in text or "practice only" in text or "simulator value" in text:
            raise ValueError("Practice-only simulation values cannot become confirmed game mechanics.")
    if category == "observed_gameplay_evidence":
        try:
            from . import evidence_library
        except Exception:                     # noqa: BLE001 - optional import
            evidence_library = None
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            if ref.get("unverified_ocr") is True or ref.get("unverified") is True:
                raise ValueError("Unverified OCR output cannot become observed gameplay evidence.")
            try:
                ref_confidence = float(ref.get("reader_confidence"))
            except (TypeError, ValueError):
                ref_confidence = None
            if ref_confidence is not None and ref_confidence < 0.65:
                raise ValueError("Unverified OCR output cannot become observed gameplay evidence.")
            if evidence_library is not None and ref.get("evidence_id") is not None:
                item = evidence_library.get(int(ref["evidence_id"]))
                if item is not None and not evidence_library.evidence_trust(item)["trusted_as_fact"]:
                    raise ValueError("Unverified OCR output cannot become observed gameplay evidence.")
    status = ("pending_validation" if category in TRUSTED_CATEGORIES else "recorded")
    stamp = _now()
    with training.academy_conn() as conn:
        cur = conn.execute(
            "INSERT INTO knowledge_item (category, title, content, status, confidence, "
            "evidence_count, source_refs, campaign_id, lesson_id, version, active, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?,?,1,0,?,?)",
            (category, str(title).strip()[:200], str(content).strip(), status,
             max(0.0, min(1.0, float(confidence))), max(0, int(evidence_count)),
             json.dumps(list(source_refs or [])), campaign_id, lesson_id, stamp, stamp))
        item_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM knowledge_item WHERE id = ?", (item_id,)).fetchone()
        conn.execute(
            "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, note, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (item_id, 1, "proposed", json.dumps(_knowledge_snapshot(row)), "Category: " + category,
             stamp))
        return _knowledge_dict(conn, row)


def knowledge_items(category: str | None = None, status: str | None = None,
                    awaiting: bool = False) -> list[dict]:
    with training.academy_conn() as conn:
        if awaiting:
            rows = conn.execute(
                "SELECT * FROM knowledge_item WHERE status = 'pending_validation' "
                "ORDER BY updated_at DESC, id DESC").fetchall()
        elif category and status:
            rows = conn.execute("SELECT * FROM knowledge_item WHERE category = ? AND status = ? "
                                "ORDER BY updated_at DESC, id DESC", (category, status)).fetchall()
        elif category:
            rows = conn.execute("SELECT * FROM knowledge_item WHERE category = ? "
                                "ORDER BY updated_at DESC, id DESC", (category,)).fetchall()
        elif status:
            rows = conn.execute("SELECT * FROM knowledge_item WHERE status = ? "
                                "ORDER BY updated_at DESC, id DESC", (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM knowledge_item ORDER BY updated_at DESC, id DESC").fetchall()
        return [_knowledge_dict(conn, row) for row in rows]


def knowledge_item(item_id: int) -> dict | None:
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM knowledge_item WHERE id = ?", (int(item_id),)).fetchone()
        return _knowledge_dict(conn, row) if row else None


def knowledge_revisions(item_id: int) -> list[dict]:
    with training.academy_conn() as conn:
        rows = conn.execute("SELECT * FROM knowledge_revision WHERE item_id = ? ORDER BY id DESC",
                            (int(item_id),)).fetchall()
    return [dict(row) for row in rows]


def promote_knowledge(item_id: int, supervisor_approved: bool = False, note: str = "") -> dict:
    """Promote a lesson only after supervisor approval and sufficient evidence."""
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM knowledge_item WHERE id = ?", (int(item_id),)).fetchone()
        if row is None:
            return {"promoted": False, "reason": "Knowledge item not found."}
        category = row["category"]
        if category not in TRUSTED_CATEGORIES:
            return {"promoted": False, "item": _knowledge_dict(conn, row),
                    "reason": (f"Category '{category}' stays separate and cannot enter trusted "
                               "Campaign Advisor knowledge.")}
        if not supervisor_approved:
            _blocked_revision(conn, row, "promotion_blocked", "Supervisor approval is required.")
            return {"promoted": False, "item": _knowledge_dict(conn, row),
                    "reason": "Supervisor approval is required before promotion."}
        reasons = []
        if int(row["evidence_count"] or 0) < MIN_EVIDENCE:
            reasons.append(f"evidence {row['evidence_count']}/{MIN_EVIDENCE}")
        if float(row["confidence"] or 0.0) < MIN_CONFIDENCE:
            reasons.append(f"confidence {row['confidence']:.2f}/{MIN_CONFIDENCE:.2f}")
        if not _loads(row["source_refs"], []):
            reasons.append("source decision references missing")
        if reasons:
            reason = "Insufficient evidence for trusted knowledge: " + ", ".join(reasons)
            _blocked_revision(conn, row, "promotion_blocked", reason)
            return {"promoted": False, "item": _knowledge_dict(conn, row), "reason": reason}
        stamp = _now()
        version = int(row["version"]) + 1
        conn.execute(
            "UPDATE knowledge_item SET status = 'promoted', active = 1, version = ?, "
            "promoted_at = ?, updated_at = ? WHERE id = ?",
            (version, stamp, stamp, int(item_id)))
        updated = conn.execute("SELECT * FROM knowledge_item WHERE id = ?",
                               (int(item_id),)).fetchone()
        conn.execute(
            "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, note, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (int(item_id), version, "promoted", json.dumps(_knowledge_snapshot(updated)),
             note or "Supervisor-approved promotion after evidence threshold.", stamp))
        return {"promoted": True, "item": _knowledge_dict(conn, updated),
                "reason": "Promoted to validated strategic lessons."}


def _blocked_revision(conn, row, action: str, reason: str) -> None:
    conn.execute(
        "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, note, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (row["id"], int(row["version"]), action, json.dumps(_knowledge_snapshot(row)), reason,
         _now()))


def promote_lesson_to_knowledge(campaign_id: int, lesson_id: int,
                                supervisor_approved: bool = False, note: str = "") -> dict:
    item = lesson(lesson_id)
    if not item or int(item["campaign_id"]) != int(campaign_id):
        return {"promoted": False, "reason": "Lesson not found for this training campaign."}
    if not supervisor_approved:
        return {"promoted": False, "reason": "Supervisor approval is required."}
    if item.get("status") != "supervisor_endorsed":
        return {"promoted": False,
                "reason": ("Lesson must be endorsed by the supervisor first; current status is "
                           f"'{item.get('status')}'.")}
    if item["evidence_count"] < MIN_EVIDENCE or item["confidence"] < MIN_CONFIDENCE:
        return {"promoted": False,
                "reason": (f"Evidence threshold not met ({item['evidence_count']}/{MIN_EVIDENCE} "
                           f"decisions, confidence {item['confidence']:.2f}/{MIN_CONFIDENCE:.2f}).")}
    existing = [entry for entry in knowledge_items(category="validated_strategic_lessons")
                if entry.get("lesson_id") == int(lesson_id) and entry.get("status") == "promoted"]
    if existing:
        return {"promoted": False, "item": existing[0], "reason": "Lesson is already promoted."}
    source_refs = [{"decision_id": decision_id, "training_campaign_id": int(campaign_id)}
                   for decision_id in item.get("source_decision_ids") or []]
    proposal = propose_knowledge(
        "validated_strategic_lessons", f"{item.get('scenario')} — {item.get('decision_kind')}",
        item["statement"], evidence_count=item["evidence_count"],
        confidence=item["confidence"], source_refs=source_refs,
        campaign_id=int(campaign_id), lesson_id=int(lesson_id))
    result = promote_knowledge(proposal["id"], supervisor_approved=True, note=note)
    if result.get("promoted"):
        stamp = _now()
        with training.academy_conn() as conn:
            conn.execute("UPDATE lesson SET status = 'promoted', promoted_at = ?, updated_at = ? "
                         "WHERE id = ?", (stamp, stamp, int(lesson_id)))
            updated = conn.execute("SELECT * FROM lesson WHERE id = ?", (int(lesson_id),)).fetchone()
            conn.execute(
                "INSERT INTO lesson_revision (lesson_id, version, action, snapshot_json, note, "
                "created_at) VALUES (?,?,?,?,?,?)",
                (int(lesson_id), int(updated["version"]), "promoted",
                 json.dumps(_lesson_snapshot(updated)), note or result.get("reason", ""), stamp))
        result["lesson"] = lesson(int(lesson_id))
    return result


def rollback_knowledge(item_id: int, note: str = "") -> dict:
    with training.academy_conn() as conn:
        row = conn.execute("SELECT * FROM knowledge_item WHERE id = ?", (int(item_id),)).fetchone()
        if row is None:
            return {"rolled_back": False, "reason": "Knowledge item not found."}
        if row["status"] != "promoted" or not row["active"]:
            return {"rolled_back": False, "item": _knowledge_dict(conn, row),
                    "reason": "Only an active promoted lesson can be rolled back."}
        before = _knowledge_dict(conn, row)
        stamp = _now()
        version = int(row["version"]) + 1
        conn.execute(
            "UPDATE knowledge_item SET status = 'rolled_back', active = 0, version = ?, "
            "rolled_back_at = ?, updated_at = ? WHERE id = ?",
            (version, stamp, stamp, int(item_id)))
        updated = conn.execute("SELECT * FROM knowledge_item WHERE id = ?",
                               (int(item_id),)).fetchone()
        conn.execute(
            "INSERT INTO knowledge_revision (item_id, version, action, snapshot_json, note, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (int(item_id), version, "rolled_back", json.dumps(_knowledge_snapshot(before)),
             note or "Rolled back from trusted Campaign Advisor knowledge.", stamp))
        lesson_id = row["lesson_id"]
        if lesson_id:
            lesson_row = conn.execute("SELECT * FROM lesson WHERE id = ?", (lesson_id,)).fetchone()
            if lesson_row:
                conn.execute(
                    "UPDATE lesson SET status = 'supervisor_endorsed', rolled_back_at = ?, "
                    "updated_at = ? WHERE id = ?", (stamp, stamp, lesson_id))
                conn.execute(
                    "INSERT INTO lesson_revision (lesson_id, version, action, snapshot_json, note, "
                    "created_at) VALUES (?,?,?,?,?,?)",
                    (lesson_id, int(lesson_row["version"]), "rollback",
                     json.dumps(_lesson_snapshot(lesson_row)), note or "Knowledge rolled back.",
                     stamp))
        return {"rolled_back": True, "item": _knowledge_dict(conn, updated),
                "revision": len(before.get("revisions") or []) + 1,
                "reason": "Lesson removed from trusted knowledge; history is kept."}


def trusted_knowledge(category: str = "validated_strategic_lessons") -> list[dict]:
    return [item for item in knowledge_items(category=category, status="promoted")
            if item.get("active") and item.get("category") in TRUSTED_CATEGORIES]


def awaiting_validation() -> dict:
    items = knowledge_items(awaiting=True)
    candidate_lessons = [item for item in lessons()
                         if item.get("status") in ("experimental", "supervisor_endorsed",
                                                   "challenged")]
    return {"knowledge_items": items, "lessons": candidate_lessons,
            "thresholds": {"min_evidence": MIN_EVIDENCE, "min_confidence": MIN_CONFIDENCE}}


def advisor_context_text(max_items: int = 5) -> str:
    """Only promoted validated lessons. Empty when none exist (main Advisor unchanged)."""
    items = trusted_knowledge()
    if not items:
        return ""
    lines = ["VALIDATED TRAINING LESSONS (advisory; earned in offline practice, not game facts):"]
    for item in items[:max_items]:
        lines.append(
            f"- [{item['category_label']}; confidence {float(item['confidence']):.2f}; "
            f"evidence {item['evidence_count']} decisions; version {item['version']}] "
            f"{item['title']}: {item['content']}")
    lines.append("Use these lessons as advisory context only. Confirmed rules and campaign "
                 "intelligence take priority. No training automation touches the live game.")
    return "\n".join(lines)
