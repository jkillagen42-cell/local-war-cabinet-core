"""Searchable real-gameplay evidence library with dedupe and provenance.

During Live Reconnaissance, screenshots of useful game panels are copied into a
local library. Files are classified, deduplicated with a content hash and a
perceptual hash, and stored with provenance. This module never sends input to
the game and never uploads data.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import classify, paths, recorder

EVIDENCE_LIMIT = 2000
EVIDENCE_MAX_BYTES = 300 * 1024 * 1024

SCREEN_CATEGORY = {
    "army_info": ("army_information", "Army Information and military composition"),
    "military_production": ("production", "Military production queues"),
    "diplomacy": ("diplomacy", "Diplomacy"),
    "coalition": ("diplomacy", "Coalition information"),
    "espionage": ("espionage", "Espionage reports"),
    "resource_overview": ("economic", "Economic information and resource overview"),
    "stock_market": ("stock_market", "Stock Market"),
    "province_admin": ("province_administration", "Province Administration"),
    "research": ("research", "Research"),
    "construction": ("construction", "Construction queues"),
    "combat_report": ("battle_reports", "Battle reports and combat outcomes"),
    "battle_report": ("battle_reports", "Battle reports and combat outcomes"),
    "strategic_map": ("geographic", "Geographic view"),
    "victory_points": ("geographic", "Geographic view and victory points"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS evidence_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash TEXT NOT NULL,
    phash INTEGER,
    campaign_id INTEGER,
    session TEXT,
    screen TEXT,
    label TEXT,
    category TEXT,
    path TEXT NOT NULL,
    original_path TEXT,
    bytes INTEGER DEFAULT 0,
    width INTEGER,
    height INTEGER,
    created_at TEXT NOT NULL,
    captured_at TEXT,
    source TEXT DEFAULT 'live_recon',
    provenance_json TEXT,
    status TEXT NOT NULL DEFAULT 'kept',
    notes TEXT
);
CREATE TABLE IF NOT EXISTS evidence_duplicate (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash TEXT,
    phash INTEGER,
    screen TEXT,
    category TEXT,
    original_path TEXT,
    duplicate_of INTEGER,
    campaign_id INTEGER,
    session TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_campaign ON evidence_item (campaign_id, category);
CREATE INDEX IF NOT EXISTS idx_evidence_screen ON evidence_item (screen);
CREATE INDEX IF NOT EXISTS idx_evidence_hash ON evidence_item (content_hash);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def _conn():
    path = paths.evidence_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_library() -> Path:
    with _conn() as conn:
        conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1')")
    return paths.evidence_db_path()


def _store_phash(value):
    """SQLite INTEGER is signed 64-bit; keep a stable signed form."""
    if value is None:
        return None
    value = int(value) & ((1 << 64) - 1)
    return value - (1 << 64) if value >= (1 << 63) else value


def _load_phash(value):
    if value is None:
        return None
    return int(value) & ((1 << 64) - 1)


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _image_info(path: Path) -> tuple[int, int, int | None]:
    try:
        from PIL import Image
        with Image.open(path) as image:
            width, height = image.size
            phash = recorder.dhash(image)
            return width, height, int(phash)
    except Exception:                         # noqa: BLE001 - non-image or optional Pillow
        return 0, 0, None


def _false_positive_text(provenance: dict | None) -> bool:
    blob = json.dumps(provenance or {}, default=str).lower()
    for word in ("sign in", "homepage", "login", "browser", "new tab"):
        if word in blob:
            return True
    return False


def collect(campaign_id: int, image_path: Path | str, screen: str | None = None,
            label: str = "", session: str = "", source: str = "live_recon",
            provenance: dict | None = None, captured_at: str | None = None,
            root: Path | str | None = None) -> dict:
    """Store one useful game-panel screenshot, or record a duplicate."""
    source_path = Path(image_path)
    if not source_path.exists() or not source_path.is_file():
        return {"saved": False, "reason": "file not found"}
    if source_path.stat().st_size == 0:
        return {"saved": False, "reason": "empty file"}
    if _false_positive_text(provenance):
        return {"saved": False, "reason": "homepage or browser content is not game evidence"}
    resolved_screen = str(screen or "").strip()
    if not resolved_screen:
        preliminary = classify.classify("", source_path.name)
        resolved_screen = preliminary.get("screen") or "unknown"
    if resolved_screen not in SCREEN_CATEGORY:
        return {"saved": False, "reason": "not a useful game panel", "screen": resolved_screen}
    category, default_label = SCREEN_CATEGORY[resolved_screen]
    label = (label or default_label).strip()[:160]
    try:
        content_hash, size = _hash_file(source_path)
    except OSError as exc:
        return {"saved": False, "reason": f"read failed: {exc}"}
    width, height, phash = _image_info(source_path)
    phash_unsigned = _load_phash(phash)
    phash = _store_phash(phash)
    library_root = Path(root) if root else paths.evidence_library_dir()
    stamp = _now()
    with _conn() as conn:
        existing = conn.execute("SELECT id, phash, screen, category FROM evidence_item "
                                "WHERE content_hash = ? LIMIT 1", (content_hash,)).fetchone()
        duplicate_of = int(existing["id"]) if existing else None
        if duplicate_of is None and phash_unsigned is not None:
            rows = conn.execute("SELECT id, phash FROM evidence_item WHERE phash IS NOT NULL "
                                "AND screen = ? AND category = ?", (resolved_screen, category)).fetchall()
            for row in rows:
                existing_hash = _load_phash(row["phash"])
                if existing_hash is not None and recorder.is_duplicate(
                        existing_hash, phash_unsigned, limit=2):
                    duplicate_of = int(row["id"])
                    break
        if duplicate_of is not None:
            conn.execute(
                "INSERT INTO evidence_duplicate (content_hash, phash, screen, category, "
                "original_path, duplicate_of, campaign_id, session, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (content_hash, phash, resolved_screen, category, str(source_path),
                 duplicate_of, campaign_id, session, stamp))
            return {"saved": False, "duplicate": True, "duplicate_of": duplicate_of,
                    "screen": resolved_screen, "category": category, "label": label}
        total = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(bytes), 0) AS bytes "
                             "FROM evidence_item").fetchone()
        if int(total["n"]) >= EVIDENCE_LIMIT or int(total["bytes"]) + size > EVIDENCE_MAX_BYTES:
            return {"saved": False, "reason": "evidence library limit reached; prune old files first",
                    "screen": resolved_screen, "category": category}
        target_dir = library_root / f"campaign_{int(campaign_id)}" / category
        target_dir.mkdir(parents=True, exist_ok=True)
        suffix = source_path.suffix.lower() or ".png"
        target = target_dir / f"{content_hash[:12]}_{resolved_screen}{suffix}"
        try:
            if target.resolve() != source_path.resolve():
                shutil.copy2(source_path, target)
        except OSError as exc:
            return {"saved": False, "reason": f"copy failed: {exc}"}
        provenance_text = json.dumps(provenance or {}, default=str)
        cur = conn.execute(
            "INSERT INTO evidence_item (content_hash, phash, campaign_id, session, screen, label, "
            "category, path, original_path, bytes, width, height, created_at, captured_at, "
            "source, provenance_json, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (content_hash, phash, int(campaign_id), session, resolved_screen, label, category,
             str(target), str(source_path), size, width, height, stamp,
             captured_at or (provenance or {}).get("observed_at"), source, provenance_text, "kept"))
        item_id = int(cur.lastrowid)
        item = item_dict(conn.execute("SELECT * FROM evidence_item WHERE id = ?",
                                      (item_id,)).fetchone())
    return {"saved": True, "duplicate": False, "item": item, "id": item_id,
            "screen": resolved_screen, "category": category}


def collect_from_live(campaign_id: int, image_path: Path | str, screen: str,
                      label: str = "", session: str = "", provenance: dict | None = None) -> dict:
    """Safe hook called by Live Recon. Never raises into the live worker."""
    try:
        return collect(campaign_id, image_path, screen=screen, label=label, session=session,
                       source="live_recon", provenance=provenance)
    except Exception as exc:                 # noqa: BLE001 - evidence must not stop live
        return {"saved": False, "reason": f"evidence hook error: {type(exc).__name__}: {exc}"}


def item_dict(row) -> dict:
    data = dict(row)
    try:
        data["provenance"] = json.loads(data.get("provenance_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        data["provenance"] = {}
    return data


def get(item_id: int) -> dict | None:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM evidence_item WHERE id = ?",
                           (int(item_id),)).fetchone()
    return item_dict(row) if row else None


def search(query: str = "", category: str | None = None, screen: str | None = None,
           campaign_id: int | None = None, session: str | None = None,
           limit: int = 100) -> list[dict]:
    clauses = ["1=1"]
    params: list = []
    if category:
        clauses.append("category = ?")
        params.append(category)
    if screen:
        clauses.append("screen = ?")
        params.append(screen)
    if campaign_id is not None:
        clauses.append("campaign_id = ?")
        params.append(int(campaign_id))
    if session:
        clauses.append("session = ?")
        params.append(session)
    text = str(query or "").strip()
    if text:
        like = f"%{text}%"
        clauses.append("(label LIKE ? OR screen LIKE ? OR category LIKE ? OR path LIKE ? "
                       "OR original_path LIKE ? OR provenance_json LIKE ? OR notes LIKE ?)")
        params.extend([like] * 7)
    sql = ("SELECT * FROM evidence_item WHERE " + " AND ".join(clauses)
           + " ORDER BY id DESC LIMIT ?")
    params.append(max(1, int(limit)))
    with _conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [item_dict(row) for row in rows]


def stats(campaign_id: int | None = None) -> dict:
    with _conn() as conn:
        where = " WHERE campaign_id = ?" if campaign_id is not None else ""
        params = (int(campaign_id),) if campaign_id is not None else ()
        row = conn.execute("SELECT COUNT(*) AS files, COALESCE(SUM(bytes), 0) AS bytes "
                           "FROM evidence_item" + where, params).fetchone()
        dup = conn.execute("SELECT COUNT(*) AS n FROM evidence_duplicate"
                           + where, params).fetchone()
        by_category = {r["category"]: r["n"] for r in conn.execute(
            "SELECT category, COUNT(*) AS n FROM evidence_item" + where
            + " GROUP BY category ORDER BY n DESC", params).fetchall()}
        by_screen = {r["screen"]: r["n"] for r in conn.execute(
            "SELECT screen, COUNT(*) AS n FROM evidence_item" + where
            + " GROUP BY screen ORDER BY n DESC", params).fetchall()}
        newest = conn.execute("SELECT id, created_at, screen, category FROM evidence_item"
                              + where + " ORDER BY id DESC LIMIT 1", params).fetchone()
    return {"files": int(row["files"] or 0), "bytes": int(row["bytes"] or 0),
            "megabytes": round((row["bytes"] or 0) / 1_048_576, 3),
            "duplicates_skipped": int(dup["n"] or 0), "by_category": by_category,
            "by_screen": by_screen, "newest": dict(newest) if newest else None,
            "limit_files": EVIDENCE_LIMIT, "limit_megabytes": EVIDENCE_MAX_BYTES // 1_048_576,
            "database": str(paths.evidence_db_path()),
            "folder": str(paths.evidence_library_dir())}


def category_labels() -> dict[str, str]:
    labels = {}
    for category, label in SCREEN_CATEGORY.values():
        labels.setdefault(category, label)
    return labels


def simulator_hints() -> dict:
    """Map real evidence coverage to the offline simulator's uncertain areas."""
    data = stats()
    counts = data.get("by_category") or {}
    mapping = (
        ("Army composition and combat simulation", ["army_information"]),
        ("Economic development and resource management", ["economic", "province_administration",
                                                           "stock_market"]),
        ("Research priorities", ["research"]),
        ("Military production", ["production", "construction"]),
        ("Diplomacy and coalition strategy", ["diplomacy"]),
        ("Territorial expansion and victory-point planning", ["geographic"]),
        ("Battle outcomes", ["battle_reports"]),
        ("Espionage and hidden threats", ["espionage"]),
    )
    mechanics = []
    for mechanic, categories in mapping:
        items = sum(int(counts.get(category, 0)) for category in categories)
        mechanics.append({
            "mechanic": mechanic, "categories": categories, "evidence_items": items,
            "status": "real_evidence_available" if items else "no_real_evidence",
            "note": ("Real gameplay screenshots exist for this area; compare practice results "
                     "with them." if items else
                     "No real gameplay evidence yet; this simulator area stays labelled unverified."),
        })
    hints = [f"{item['mechanic']}: no real evidence yet." for item in mechanics
             if not item["evidence_items"]]
    return {"counts": counts, "total_files": data.get("files", 0),
            "mechanics": mechanics, "hints": hints,
            "note": "Evidence coverage is not accuracy proof. Recognition needs manual ground truth."}


def text_listing(items: list[dict]) -> str:
    if not items:
        return ("No evidence items yet. Live Reconnaissance automatically saves useful panels "
                "when they are opened manually.")
    lines = []
    for item in items:
        lines.append(f"#{item['id']} [{item.get('category')}] {item.get('label')} | "
                     f"screen={item.get('screen')} | session={item.get('session') or '-'} | "
                     f"{item.get('width')}x{item.get('height')} | {item.get('bytes')} bytes | "
                     f"{item.get('created_at')}")
        lines.append(f"    file: {item.get('path')}")
        prov = item.get("provenance") or {}
        if prov:
            lines.append("    provenance: " + ", ".join(
                f"{key}={prov.get(key)}" for key in ("session", "frame", "screen", "observed_at")
                if prov.get(key) is not None))
    return "\n".join(lines)

# -------------------------------------------- learning from real evidence

CATEGORY_SCENARIOS = {
    "army_information": ["army_composition", "offensive_planning", "combat_simulation"],
    "production": ["military_production", "defensive_planning"],
    "construction": ["military_production", "economic_development"],
    "diplomacy": ["diplomacy", "coalition_strategy"],
    "espionage": ["defensive_planning", "coalition_strategy"],
    "economic": ["economic_development", "resource_management"],
    "stock_market": ["economic_development", "resource_management"],
    "province_administration": ["resource_management", "defensive_planning"],
    "research": ["research_priorities"],
    "battle_reports": ["combat_simulation", "offensive_planning"],
    "geographic": ["territorial_expansion", "victory_point_management"],
}


def evidence_trust(item: dict | None) -> dict:
    """Classify OCR evidence quality. Unverified OCR is never a confirmed fact."""
    item = item or {}
    prov = item.get("provenance") or {}
    try:
        confidence = float(prov.get("reader_confidence")) if prov.get("reader_confidence") is not None else None
    except (TypeError, ValueError):
        confidence = None
    if prov.get("unverified_ocr") or prov.get("unverified"):
        return {"status": "unverified_ocr", "trusted_as_fact": False, "reader_confidence": confidence,
                "reason": "Provenance marks this OCR result as unverified."}
    if confidence is None:
        return {"status": "unknown_confidence", "trusted_as_fact": False, "reader_confidence": None,
                "reason": "No reader confidence is recorded; use it for review only."}
    if confidence < 0.65:
        return {"status": "unverified_ocr", "trusted_as_fact": False, "reader_confidence": confidence,
                "reason": "Reader confidence is below 0.65; verify manually before treating it as fact."}
    return {"status": "verified_ocr", "trusted_as_fact": True, "reader_confidence": confidence,
            "reason": "Reader confidence is at or above 0.65; provenance is present."}


def recent_items(since_id: int | None = None, limit: int = 50) -> list[dict]:
    with _conn() as conn:
        if since_id is None:
            rows = conn.execute("SELECT * FROM evidence_item ORDER BY id DESC LIMIT ?",
                                (max(1, int(limit)),)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM evidence_item WHERE id > ? ORDER BY id LIMIT ?",
                                (int(since_id), max(1, int(limit)))).fetchall()
    return [item_dict(row) for row in rows]


def recognition_review(limit: int = 400) -> dict:
    """Use real evidence to find recognition and simulator-assumption weaknesses."""
    items = search(limit=limit)
    verified = []
    unverified = []
    unknown = []
    category_counts: dict[str, int] = {}
    scenario_targets: dict[str, int] = {}
    unverified_ids = []
    for item in items:
        trust = evidence_trust(item)
        category_counts[item["category"]] = category_counts.get(item["category"], 0) + 1
        if trust["status"] == "verified_ocr":
            verified.append(item["id"])
        elif trust["status"] == "unverified_ocr":
            unverified.append(item["id"])
            unverified_ids.append(item["id"])
        else:
            unknown.append(item["id"])
    hints = simulator_hints()
    targets = []
    for category in category_counts:
        for scenario in CATEGORY_SCENARIOS.get(category, []):
            scenario_targets[scenario] = scenario_targets.get(scenario, 0) + 1
            targets.append({"category": category, "scenario": scenario,
                            "evidence_items": category_counts[category],
                            "trusted_as_fact": category_counts.get(category, 0) > 0 and not any(
                                item.get("category") == category
                                and evidence_trust(item)["status"] != "verified_ocr"
                                for item in items)})
    gaps = [entry["mechanic"] for entry in hints.get("mechanics") or []
            if not entry.get("evidence_items")]
    weaknesses = []
    if unverified:
        weaknesses.append({
            "kind": "unverified_ocr_evidence", "count": len(unverified),
            "title": "Collected evidence has unverified OCR output",
            "detail": (f"{len(unverified)} evidence item(s) have low or unconfirmed reader confidence. "
                       "Do not treat them as facts; review the panels manually."),
            "evidence_ids": unverified_ids[:20]})
    if unknown:
        weaknesses.append({
            "kind": "evidence_without_confidence", "count": len(unknown),
            "title": "Collected evidence has no reader confidence",
            "detail": f"{len(unknown)} evidence item(s) need manual review before recognition is trusted."})
    if gaps:
        weaknesses.append({
            "kind": "evidence_coverage_gap", "count": len(gaps),
            "title": "Some simulator areas have no real gameplay evidence",
            "detail": "Missing real evidence: " + ", ".join(gaps),
            "missing": gaps})
    if items:
        weaknesses.append({
            "kind": "recent_gameplay_evidence", "count": len(items),
            "title": "New real gameplay evidence can test recognition and simulator assumptions",
            "detail": ("Compare these panels with recognition output and offline simulator assumptions. "
                       "Evidence coverage does not prove accuracy."),
            "categories": category_counts})
    return {
        "total": len(items), "verified_ocr": len(verified), "unverified_ocr": len(unverified),
        "unknown_confidence": len(unknown), "unverified_ids": unverified_ids[:50],
        "by_category": category_counts, "scenario_targets": scenario_targets,
        "learning_targets": targets, "simulator_gaps": gaps, "weaknesses": weaknesses,
        "note": ("Real evidence is used to find recognition and simulator-assumption weaknesses. "
                 "Unverified OCR output is never recorded as an established fact."),
    }
