"""Phase 2 checks: loopback API, schema v10, orders, intel text and events.

All data is synthetic and kept in temporary folders. No game window, no
Tesseract and no model are needed; the LiveRecon engine is a small fake here.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lwc import adapter, api, collection, db, events, intel, military  # noqa: E402
from lwc.config import Settings  # noqa: E402

CHECKS = {"passed": 0, "failed": 0, "messages": []}
PROVINCE_TEXT = (
    "Province Administration\n"
    "Springfield 63% +4,308 +430\n"
    "Chicago 79% +4,601 +501\n"
)
SECOND_TEXT = (
    "Province Administration\n"
    "Denver 40% +1,500 +150\n"
    "Columbus 65% +2,000 +200\n"
)


def check(name: str, condition: bool, detail: str = ""):
    if condition:
        CHECKS["passed"] += 1
    else:
        CHECKS["failed"] += 1
        CHECKS["messages"].append(f"{name}: {detail}")


def wait_until(predicate, timeout: float = 5.0, step: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception:                                  # noqa: BLE001
            pass
        time.sleep(step)
    try:
        return bool(predicate())
    except Exception:                                      # noqa: BLE001
        return False


def new_db_path(name: str = "api") -> Path:
    folder = Path(tempfile.mkdtemp(prefix=f"lwc_{name}_"))
    return folder / "cabinet.db"


class Client:
    """Small urllib client for the loopback server."""

    def __init__(self, base: str, token: str):
        self.base = base
        self.token = token

    def request(self, method: str, path: str, body=None, token=True,
                headers: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            request.add_header("X-LWC-Token", self.token)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                raw = response.read()
                payload = json.loads(raw.decode("utf-8")) if raw else None
                return response.status, {key.lower(): value for key, value in
                                         response.getheaders()}, payload
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else None
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = raw.decode("utf-8", "replace")
            return error.code, {key.lower(): value for key, value in
                                error.headers.items()}, payload


class FakeWindow:
    def __init__(self, handle: int, title: str, process: str,
                 rect=(40, 40, 1240, 840)):
        self.handle = handle
        self.title = title
        self.process = process
        self.rect = rect

    def label(self) -> str:
        left, top, right, bottom = self.rect
        return f"{self.title[:60]}  [{self.process}]  {right - left}x{bottom - top}"


class FakeEngine:
    """Stands in for lwc.live.LiveRecon; no capture thread touches the OS."""

    def __init__(self, campaign_id, window, **kwargs):
        self.campaign_id = campaign_id
        self.window = window
        self.on_event = kwargs.get("on_event")
        self.kwargs = kwargs
        self.session = "fake-session"
        self.running = False
        self.paused = False
        self.stopped = False
        self.summary = None

    def _emit(self, event: dict):
        if callable(self.on_event):
            self.on_event(event)

    def start(self) -> bool:
        if self.running:
            return False
        self.running = True
        intel.add_live(self.campaign_id, [{
            "kind": "province", "subject": "LiveRecon Springfield", "attribute": "morale",
            "value": "63%", "numeric": 63, "confidence": 0.9,
            "screen": "province_admin",
        }], session=self.session, source="synthetic-live-frame", method="ocr",
            path=self.kwargs.get("db_path"))
        self._emit({"kind": "started", "session": self.session})
        self._emit({"kind": "observation", "screen": "province_admin",
                    "status": "stored", "text": "Province Administration: 1 new record",
                    "seconds": 0.2, "added": 1, "matched": 0, "conflicts": 0})
        return True

    def pause(self) -> bool:
        if not self.running or self.paused:
            return False
        self.paused = True
        self._emit({"kind": "paused"})
        return True

    def resume(self) -> bool:
        if not self.running or not self.paused:
            return False
        self.paused = False
        self._emit({"kind": "resumed"})
        return True

    def stop(self, timeout: float = 6.0) -> dict:
        self.running = False
        self.stopped = True
        self.summary = {"session": self.session, "frames_seen": 3, "analyzed": 2,
                        "provisional_records_created": 1, "errors": 0}
        self._emit({"kind": "stopped", "summary": self.summary})
        return dict(self.summary)

    def snapshot(self) -> dict:
        return {
            "state": "paused" if self.paused else ("observing" if self.running else "off"),
            "running": self.running, "session": self.session,
            "screen": "strategic_map", "screen_label": "Strategic Map",
            "last_observation": "Strategic Map: 1 new",
            "last_success": "Strategic Map: 1 provisional record(s)",
            "last_success_at": "2026-12-19T12:00:00+00:00",
            "provisional": 1, "conflicts": 0, "review_count": 0,
            "last_read_seconds": 0.2, "vision_active": False, "queue_depth": 0,
            "dropped": 0, "frames_seen": 3, "analyzed": 2, "errors": 0,
            "updates": [], "review_items": [], "elapsed": 1.5,
        }


def make_state(db_path: Path, **overrides) -> api.ApiState:
    settings = Settings()
    settings.workspace_auto_start_live = overrides.pop("workspace_auto_start_live", True)
    options = dict(db_path=db_path, settings=settings, watch_windows=False,
                   analysis_delay=0.05, analysis_max_wait=0.3, auto_start_live=True)
    options.update(overrides)
    return api.ApiState(**options)


# ----------------------------------------------------------------- migration

def test_schema_v10_migration_keeps_rows():
    db_path = new_db_path("migrate")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE campaign (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, game TEXT NOT NULL, nation TEXT, doctrine TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, notes TEXT
        );
        CREATE TABLE recommendation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL,
            created_at TEXT NOT NULL, category TEXT NOT NULL, priority TEXT NOT NULL,
            title TEXT NOT NULL, evidence TEXT NOT NULL, action TEXT NOT NULL,
            benefit TEXT, risk TEXT, confidence TEXT NOT NULL, stats TEXT,
            outcome TEXT, outcome_at TEXT
        );
        INSERT INTO meta(key, value) VALUES('schema_version', '9');
        INSERT INTO meta(key, value) VALUES('created_at', '2026-12-17T10:00:00+00:00');
        INSERT INTO campaign(name, game, nation, doctrine, created_at, updated_at, notes)
            VALUES('Old Round', 'call_of_war', 'Oldland', 'Allies',
                   '2026-12-17T10:00:00+00:00', '2026-12-17T10:05:00+00:00', 'keep me');
        INSERT INTO recommendation(campaign_id, created_at, category, priority, title,
                 evidence, action, benefit, risk, confidence, stats, outcome, outcome_at)
            VALUES(1, '2026-12-17T10:02:00+00:00', 'Military', 'High', 'Old advice',
                   'seen on the map', 'hold the line', 'steady province', 'thin garrison',
                   'Moderate', '{}', NULL, NULL);
        """
    )
    conn.commit()
    conn.close()

    db.init_db(path=db_path)
    with sqlite3.connect(db_path) as verify:
        version = verify.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
        campaign_row = verify.execute(
            "SELECT name, notes, campaign_uid FROM campaign WHERE id = 1").fetchone()
        recommendation_row = verify.execute(
            "SELECT title, evidence, status, order_uid FROM recommendation WHERE id = 1").fetchone()
    check("migration records schema version 11", version == "11", str(version))
    with sqlite3.connect(db_path) as columns_check:
        campaign_columns = {row[1] for row in columns_check.execute(
            "PRAGMA table_info(campaign)")}
        tables = {row[0] for row in columns_check.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    check("migration adds the continuous campaign clock columns",
          {"game_day", "game_speed", "observed_from"} <= campaign_columns,
          str(campaign_columns))
    check("migration adds the operation report table", "operation_report" in tables,
          str(tables))
    check("old campaign row is kept", campaign_row is not None
          and campaign_row[0] == "Old Round" and campaign_row[1] == "keep me",
          str(campaign_row))
    check("old campaign gains a stable uid",
          bool(campaign_row and campaign_row[2]), str(campaign_row))
    check("old recommendation row is kept",
          recommendation_row is not None and recommendation_row[0] == "Old advice"
          and recommendation_row[1] == "seen on the map", str(recommendation_row))
    check("old recommendation gains order uid and Pending status",
          bool(recommendation_row and recommendation_row[3])
          and recommendation_row[2] == "Pending", str(recommendation_row))
    backups = sorted((db_path.parent / "backups").glob("cabinet-*.db"))
    check("a verified backup is written before the migration", len(backups) >= 1,
          str(backups))
    check("rulesets are seeded during the migration",
          db.active_ruleset("call_of_war", path=db_path) is not None)
    first_uid = db.ensure_campaign_uid(1, path=db_path)
    db.init_db(path=db_path)
    second_uid = db.ensure_campaign_uid(1, path=db_path)
    check("campaign uid stays stable across init", first_uid and first_uid == second_uid,
          f"{first_uid} vs {second_uid}")
    orders = db.orders(1, path=db_path)
    check("the migrated recommendation is readable as an order",
          len(orders) == 1 and orders[0]["order_uid"] and orders[0]["status"] == "Pending",
          str(orders[:1]))


# -------------------------------------------------------------- auth & health

def test_api_auth_health_and_cors():
    db_path = new_db_path("auth")
    state = make_state(db_path)
    server = api.ApiServer(state, port=0)
    client = Client(server.base_url, server.token)
    try:
        server.start_background()
        status, _headers, payload = client.request("GET", "/health", token=False)
        check("health without a token is refused with 403", status == 403, str(payload))
        status, _headers, payload = client.request("GET", "/health", token=False,
                                                   headers={"X-LWC-Token": "wrong"})
        check("health with a wrong token is refused with 403", status == 403, str(payload))
        status, headers, payload = client.request("GET", "/health")
        check("health with the token answers 200", status == 200, str(payload)[:200])
        check("health reports ok, version, schema and ruleset",
              isinstance(payload, dict) and payload.get("ok") is True
              and payload.get("schema") == 11
              and payload.get("ruleset") is not None
              and payload["ruleset"].get("id") == "cow-2.0-2026.12"
              and payload.get("appRuleset") == "cow-1.0"
              and bool(payload.get("dataFolder")), str(payload))
        check("health reports the Python version", bool(payload.get("version")), str(payload))
        check("health reports the packaged backend and API compatibility versions",
              payload.get("version") == "0.2.1" and payload.get("apiVersion") == "0.1.0",
              str(payload))
        check("the API binds loopback only", server.host == "127.0.0.1")
        check("the per-launch token is long enough", len(server.token) >= 24)

        status, headers, _payload = client.request(
            "OPTIONS", "/v1/campaigns", token=False,
            headers={"Origin": "https://warcabinet.local",
                     "Access-Control-Request-Method": "GET",
                     "Access-Control-Request-Headers": "X-LWC-Token"})
        check("preflight for the WebView2 origin answers 204", status == 204, str(status))
        check("preflight allows the WebView2 origin",
              headers.get("access-control-allow-origin") == "https://warcabinet.local",
              str(headers))
        check("preflight allows the token header",
              "X-LWC-Token" in str(headers.get("access-control-allow-headers", "")),
              str(headers))
        status, headers, payload = client.request(
            "GET", "/health", headers={"Origin": "https://warcabinet.local"})
        check("responses carry the allowed origin",
              status == 200 and headers.get("access-control-allow-origin")
              == "https://warcabinet.local", str(headers))
        status, headers, payload = client.request(
            "GET", "/health", headers={"Origin": "https://example.invalid"})
        check("other origins are not allowed",
              "access-control-allow-origin" not in headers, str(headers))
        status, _headers, payload = client.request("GET", "/v1/nope")
        check("unknown routes answer a plain JSON 404",
              status == 404 and isinstance(payload, dict) and payload.get("error"),
              str(payload))
        check("the event hub runs while the API serves", state.hub.running is True)
    finally:
        server.stop()
    check("stopping the server stops the event hub", state.hub.running is False)


# --------------------------------------------------- campaigns, intel, orders

def test_api_campaign_intel_orders_events():
    db_path = new_db_path("flow")
    state = make_state(db_path)
    server = api.ApiServer(state, port=0)
    client = Client(server.base_url, server.token)
    try:
        server.start_background()
        status, _headers, payload = client.request("POST", "/v1/campaigns", {"name": "  "})
        check("a campaign needs a name", status == 400, str(payload))
        status, _headers, payload = client.request(
            "POST", "/v1/campaigns",
            {"name": "Europe 22", "nation": "Testland", "doctrine": "Axis"})
        check("a campaign is created through the API", status == 201, str(payload))
        uid = payload["campaign"]["uid"]
        campaign_id = db.campaign_by_uid(uid, path=db_path)["id"]
        status, _headers, payload = client.request("GET", "/v1/campaigns")
        check("the campaign list includes the new round",
              status == 200 and any(item["uid"] == uid for item in payload["campaigns"]),
              str(payload)[:300])
        status, _headers, snapshot = client.request("GET", f"/v1/campaigns/{uid}/snapshot")
        check("the snapshot is an interchange document",
              status == 200 and snapshot.get("schemaVersion") == 1
              and snapshot["campaign"]["id"] == uid
              and snapshot["campaign"]["nation"]["doctrine"] == "Axis"
              and snapshot["campaign"]["provinces"] == []
              and snapshot["orders"] == [], str(snapshot)[:300])
        check("snapshot timestamps are ISO in UTC",
              str(snapshot.get("exportedAt", "")).endswith("Z")
              and str(snapshot["campaign"].get("updatedAt", "")).endswith("Z"),
              str(snapshot.get("exportedAt")))

        status, _headers, result = client.request(
            "POST", f"/v1/campaigns/{uid}/intel/text",
            {"text": PROVINCE_TEXT, "panel": "Province Administration",
             "source": "test paste"})
        check("recognised pasted text is stored as provisional intelligence",
              status == 200 and result.get("status") == "stored"
              and result.get("added", 0) >= 4 and result.get("screen") == "province_admin"
              and result.get("provisional", 0) >= 1, str(result)[:400])
        check("the intel text response lists the records read",
              any(item.get("subject") == "Springfield" for item in result.get("records", [])),
              str(result.get("records"))[:300])

        status, _headers, listing = client.request("GET", f"/v1/campaigns/{uid}/intel")
        records = listing.get("records") or []
        springfield = next((item for item in records
                            if item.get("subject") == "Springfield"
                            and item.get("attribute") == "morale"), None)
        check("the provisional record is listed with its value and provenance",
              status == 200 and springfield is not None
              and springfield.get("value") == "63%"
              and springfield.get("status") == "provisional"
              and springfield.get("provenance", {}).get("method") == "pasted text",
              str(springfield))
        check("provisional and conflict counts are reported",
              listing["counts"]["provisional"] >= 1
              and "conflicts" in listing["counts"], str(listing.get("counts")))

        status, _headers, snapshot = client.request("GET", f"/v1/campaigns/{uid}/snapshot")
        provinces = {item["name"].lower(): item for item in snapshot["campaign"]["provinces"]}
        check("the snapshot serves the observed provinces from Python memory",
              "springfield" in provinces and provinces["springfield"].get("morale") == 63
              and provinces["springfield"].get("provenance") == "observed",
              str(provinces.get("springfield")))

        status, _headers, dossier = client.request(
            "GET", f"/v1/campaigns/{uid}/records/province/Springfield")
        check("the province dossier is computed from stored records",
              status == 200 and dossier.get("kind") == "province"
              and dossier["facts"].get("morale") == 63
              and "openOrders" in dossier and "findings" in dossier,
              str(dossier)[:300])

        # Confirmed records are protected: a different reading opens a conflict.
        intel.manual_add(campaign_id, "province", "Springfield", "morale", "70%",
                         path=db_path)
        status, _headers, result = client.request(
            "POST", f"/v1/campaigns/{uid}/intel/text",
            {"text": PROVINCE_TEXT, "panel": "Province Administration"})
        check("a different reading against a confirmed row opens a conflict",
              status == 200 and result.get("conflicts", 0) >= 1,
              str(result)[:300])
        status, _headers, listing = client.request("GET", f"/v1/campaigns/{uid}/intel")
        conflict = next((item for item in listing.get("conflicts") or []
                         if item.get("subject") == "Springfield"
                         and item.get("attribute") == "morale"), None)
        check("the conflict keeps both values", conflict is not None
              and conflict.get("confirmed_value") == "70%"
              and conflict.get("new_value") == "63%", str(conflict))
        status, _headers, resolved = client.request(
            "POST", f"/v1/campaigns/{uid}/conflicts/{conflict['id']}/resolve",
            {"accept_new": False})
        check("a conflict is resolved by keeping the confirmed value",
              status == 200 and resolved["resolution"] == "kept_confirmed",
              str(resolved))
        confirmed = next((item for item in client.request(
            "GET", f"/v1/campaigns/{uid}/intel")[2].get("records") or []
            if item.get("subject") == "Springfield" and item.get("attribute") == "morale"
            and item.get("confirmed")), None)
        check("the confirmed record still holds the player's value",
              confirmed is not None and confirmed.get("value") == "70%", str(confirmed))

        # Confirm, correct and retire through the review endpoints.
        status, _headers, second = client.request(
            "POST", f"/v1/campaigns/{uid}/intel/text",
            {"text": SECOND_TEXT, "panel": "Province Administration"})
        listing = client.request("GET", f"/v1/campaigns/{uid}/intel")[2]
        denver = next((item for item in listing.get("records") or []
                       if item.get("subject") == "Denver"
                       and item.get("attribute") == "morale"), None)
        check("the second reading is stored", status == 200 and denver is not None
              and denver.get("value") == "40%", str(denver))
        if denver is not None:
            status, _headers, reviewed = client.request(
                "POST", f"/v1/campaigns/{uid}/intel/{denver['id']}/confirm",
                {"confirmed": True})
            check("a reading is confirmed by the player",
                  status == 200 and reviewed["record"].get("confirmed") == 1
                  and reviewed["record"].get("status") == "confirmed",
                  str(reviewed)[:300])
            status, _headers, reviewed = client.request(
                "POST", f"/v1/campaigns/{uid}/intel/{denver['id']}/correct",
                {"value": "41%"})
            check("a reading is corrected by hand",
                  status == 200 and reviewed["record"].get("value") == "41%"
                  and reviewed["record"].get("status") == "confirmed",
                  str(reviewed)[:300])
            status, _headers, reviewed = client.request(
                "POST", f"/v1/campaigns/{uid}/intel/{denver['id']}/retire",
                {"reason": "wrong panel"})
            check("a reading is retired from the active picture",
                  status == 200 and reviewed["record"].get("status") == "retired"
                  and reviewed["record"].get("stale") == 1,
                  str(reviewed)[:300])
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/intel/999999/confirm", {"confirmed": True})
        check("reviewing an unknown record answers 404", status == 404, str(payload))

        # Orders: create, list, decide, record outcome.
        app_order = {
            "id": "11111111-1111-4111-8111-111111111111",
            "title": "Fortify Springfield",
            "department": "Army Command",
            "objective": "Hold Springfield and raise its morale",
            "affectedTargets": ["Springfield"],
            "requiredResources": {"food": 100},
            "estimatedMinutes": 30,
            "expectedBenefit": "Springfield stops losing morale",
            "risk": "Pulls food from the front",
            "confidence": 0.8,
            "reasoning": "Morale is below the watch line",
            "evidence": [],
            "status": "Pending",
            "createdAt": "2026-12-19T10:00:00Z",
            "expiresAt": None,
            "guidedSteps": [{"id": "step-1", "instruction": "Open Springfield",
                             "location": "Province panel",
                             "expectedResult": "The morale bar is shown"}],
            "outcome": None,
        }
        status, _headers, created = client.request(
            "POST", f"/v1/campaigns/{uid}/orders", app_order)
        order = created.get("order") if isinstance(created, dict) else {}
        check("an order is created through the API",
              status == 201 and order.get("status") == "Pending"
              and order.get("department") == "Army Command"
              and order.get("id") == app_order["id"]
              and len(order.get("guidedSteps") or []) == 1
              and order.get("requiredResources", {}).get("food") == 100,
              str(created)[:400])
        status, _headers, listing = client.request("GET", f"/v1/campaigns/{uid}/orders")
        check("the order list returns the stored order",
              status == 200 and any(item["id"] == app_order["id"]
                                    for item in listing.get("orders", [])),
              str(listing)[:300])
        status, _headers, decided = client.request(
            "POST", f"/v1/campaigns/{uid}/orders/{app_order['id']}/decision",
            {"decision": "approve", "note": "Proceed"})
        check("an order is approved with the commander's note",
              status == 200 and decided["order"]["status"] == "Approved"
              and decided["order"]["decidedAt"] is not None
              and decided["order"]["commanderNote"] == "Proceed",
              str(decided)[:300])
        status, _headers, decided = client.request(
            "POST", f"/v1/campaigns/{uid}/orders/{app_order['id']}/decision",
            {"decision": "complete", "outcome": "Achieved"})
        check("an order is completed and its outcome recorded",
              status == 200 and decided["order"]["status"] == "Completed"
              and decided["order"]["outcome"] == "Achieved"
              and decided["order"]["completedAt"] is not None,
              str(decided)[:300])
        stored = db.get_order(app_order["id"], path=db_path)
        check("the decision lives in the Python database",
              stored["status"] == "Completed" and stored["outcome"] == "Achieved"
              and stored["department"] == "Army Command", str(stored)[:300])
        status, _headers, only_outcome = client.request(
            "POST", f"/v1/campaigns/{uid}/orders/{app_order['id']}/decision",
            {"outcome": "Not Achieved"})
        check("an outcome alone is recorded without changing the decision",
              status == 200 and only_outcome["order"]["outcome"] == "Not Achieved"
              and only_outcome["order"]["status"] == "Completed"
              and only_outcome["order"]["decidedAt"] is not None,
              str(only_outcome)[:300])
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/orders/{app_order['id']}/decision",
            {"decision": "explode"})
        check("an unknown decision is refused with 400",
              status == 400, str(payload))
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/orders/does-not-exist/decision",
            {"decision": "approve"})
        check("deciding an unknown order answers 404", status == 404, str(payload))

        # A second open order is named in the province dossier.
        status, _headers, created = client.request(
            "POST", f"/v1/campaigns/{uid}/orders",
            {"title": "Defend Springfield", "department": "Army Command",
             "objective": "Move the garrison to Springfield",
             "affectedTargets": ["Springfield"], "status": "Pending"})
        check("a second pending order is created", status == 201, str(created)[:200])
        status, _headers, dossier = client.request(
            "GET", f"/v1/campaigns/{uid}/records/province/Springfield")
        check("the dossier lists the open order naming the province",
              status == 200 and any(item["title"] == "Defend Springfield"
                                    for item in dossier.get("openOrders", [])),
              str(dossier.get("openOrders"))[:300])

        # Briefing and chat come from the Python engine.
        status, _headers, briefing = client.request(
            "GET", f"/v1/campaigns/{uid}/briefing?level=short")
        check("the briefing has the app's briefing shape",
              status == 200 and briefing.get("campaignID") == uid
              and isinstance(briefing.get("findings"), list)
              and isinstance(briefing.get("priorities"), list)
              and briefing.get("nationalStatus") in ("sound", "caution", "critical", "unknown")
              and briefing["evidenceQuality"]["total"] >= 1
              and bool(briefing.get("text")), str(briefing)[:300])
        status, _headers, reply = client.request(
            "POST", f"/v1/campaigns/{uid}/advisor/chat",
            {"question": "What is the morale of Springfield?", "useModel": False})
        check("the advisor chat answers from the stored records",
              status == 200 and isinstance(reply.get("reply"), str)
              and len(reply["reply"].strip()) > 10
              and reply.get("model_used") is False
              and reply.get("advisoryOnly") is True, str(reply)[:300])
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/advisor/chat", {"question": ""})
        check("an empty question is refused with 400", status == 400, str(payload))

        status, _headers, dossier = client.request(
            "GET", f"/v1/campaigns/{uid}/records/player")
        check("the player dossier bundles objectives, orders and permissions",
              status == 200 and dossier.get("kind") == "player"
              and dossier["permissions"]["orderExecution"] == "advisory"
              and isinstance(dossier.get("orders"), list),
              str(dossier)[:300])

        # Events: the change log and the coalesced automatic briefing.
        check("an analysis is scheduled after the writes", wait_until(
            lambda: (state.hub.analysis(campaign_id) or {}).get("data") is not None, 4.0),
            str(state.hub.analysis(campaign_id)))
        status, _headers, changes = client.request(
            "GET", f"/v1/events?since=0&campaign={uid}&wait=2")
        check("the events endpoint returns the campaign's change log",
              status == 200 and changes["revision"] >= 1
              and any(item["kind"] == "intel_text" for item in changes.get("events", [])),
              str(changes.get("events"))[:400])
        check("the events endpoint delivers the automatic briefing",
              isinstance(changes.get("briefing"), dict)
              and changes["briefing"].get("campaignID") == uid
              and changes["briefing"].get("source") == "python",
              str(changes.get("briefing"))[:200])
        check("the events endpoint delivers the continuous cycle report",
              isinstance(changes.get("cycle"), dict)
              and changes["cycle"].get("reportVersion") == 1
              and changes["cycle"]["chief"].get("advisoryOnly") is True,
              str(changes.get("cycle"))[:200])
        status, _headers, clock = client.request("GET", f"/v1/campaigns/{uid}/clock")
        check("the campaign clock reports the last observation",
              status == 200 and clock.get("lastObservationAt") is not None
              and clock.get("fresh") is True, str(clock)[:200])
        status, _headers, clock = client.request(
            "POST", f"/v1/campaigns/{uid}/clock", {"gameDay": 14, "gameSpeed": 2})
        check("the observed game day and speed are recorded",
              status == 200 and clock.get("gameDay") == 14
              and clock.get("gameSpeed") == 2.0 and bool(clock.get("observedFrom")),
              str(clock)[:200])
        status, _headers, cycle_result = client.request(
            "GET", f"/v1/campaigns/{uid}/cycle")
        cycle_now = cycle_result.get("cycle") if isinstance(cycle_result, dict) else None
        check("the continuous cycle report is served for the campaign",
              status == 200 and isinstance(cycle_now, dict)
              and cycle_now.get("reportVersion") == 1
              and cycle_now.get("advisoryOnly") is True,
              str(cycle_result)[:300])
        check("the cycle report carries ministry and Inspector General results",
              isinstance(cycle_now, dict)
              and any(item.get("department") == "Industry"
                      for item in cycle_now.get("ministries", []))
              and (cycle_now.get("verification") or {}).get("verdict") in
              ("verified", "qualified", "unsupported"),
              str(cycle_now)[:300])

        status, _headers, _result = client.request(
            "POST", f"/v1/campaigns/{uid}/intel/text",
            {"text": "Day 128\nSpeed: 2x\n" + PROVINCE_TEXT,
             "panel": "Province Administration", "source": "test paste"})
        check("recognised text with the game clock is accepted",
              status == 200, str(status))
        status, _headers, clock = client.request("GET", f"/v1/campaigns/{uid}/clock")
        check("the game day and speed are read from recognised text",
              clock.get("gameDay") == 128 and clock.get("gameSpeed") == 2.0,
              str(clock)[:200])

        military.record_army_observation(campaign_id, {
            "name": "1st Army", "owner": "Testland", "side": "friendly",
            "unit_types": [{"type": "Infantry", "count": 10, "level": 2}],
            "location": "Springfield", "terrain": "plains",
        }, source="test", screen="army_info", path=db_path)
        status, _headers, snapshot = client.request("GET", f"/v1/campaigns/{uid}/snapshot")
        observed_army = next((item for item in snapshot["campaign"]["armies"]
                              if item["name"] == "1st Army"), None)
        check("an observed army appears in the snapshot that feeds the Army Dossier",
              status == 200 and observed_army is not None
              and observed_army["units"][0]["count"] == 10,
              str(observed_army)[:200])
        status, _headers, dossier_army = client.request(
            "GET", f"/v1/campaigns/{uid}/records/army/1st%20Army")
        check("the army dossier is computed from the observed army",
              status == 200 and dossier_army["facts"]["totalUnits"] == 10
              and dossier_army["units"][0]["count"] == 10, str(dossier_army)[:200])
        military.record_army_observation(campaign_id, {
            "name": "1st Army", "owner": "Testland", "side": "friendly",
            "unit_types": [{"type": "Infantry", "count": 20, "level": 2}],
            "location": "Springfield", "terrain": "plains",
        }, source="test", screen="army_info", path=db_path)
        status, _headers, dossier_army = client.request(
            "GET", f"/v1/campaigns/{uid}/records/army/1st%20Army")
        check("the army dossier updates automatically after a new observation",
              status == 200 and dossier_army["facts"]["totalUnits"] == 20
              and dossier_army["units"][0]["count"] == 20, str(dossier_army)[:200])

        status, _headers, diag = client.request("GET", f"/v1/campaigns/{uid}/diagnostics")
        check("diagnostics report the game window, capture and monitoring state",
              status == 200 and diag.get("campaign", {}).get("uid") == uid
              and diag["capture"]["method"] == "client area"
              and "workspace" in diag and "live" in diag
              and "lastSuccessAt" in diag["capture"], str(diag)[:300])
        check("diagnostics report recognition results and saved intelligence",
              any(item.get("screen") == "province_admin"
                  for item in diag["recognition"].get("screens", []))
              and diag["counts"].get("armies", 0) >= 1
              and diag["counts"].get("provinces", 0) >= 2
              and diag["counts"].get("intel", 0) >= 1
              and diag["counts"].get("screensLogged", 0) >= 1,
              str(diag["counts"]))
        check("diagnostics report ministry activity, the database and dependencies",
              isinstance(diag.get("cycle"), dict) and diag["cycle"].get("chiefSummary")
              and diag["database"].get("schema") == 11
              and diag["database"].get("backups", 0) >= 0
              and diag["dependencies"].get("pillow") is True
              and diag["dependencies"].get("pytesseract") is True
              and diag["dependencies"].get("python")
              and isinstance(diag.get("errors"), list), str(diag)[:300])
        status, _headers, payload = client.request(
            "GET", f"/v1/events?since=0&campaign=missing-uid")
        check("events for an unknown campaign answer 404", status == 404, str(payload))
        subscriber = events.active()
        check("writes publish records_changed to the attached event hub",
              subscriber is state.hub)

        # A second campaign sees none of the first campaign's records.
        status, _headers, second = client.request(
            "POST", "/v1/campaigns", {"name": "Pacific 22"})
        second_uid = second["campaign"]["uid"]
        status, _headers, second_snapshot = client.request(
            "GET", f"/v1/campaigns/{second_uid}/snapshot")
        check("campaigns are isolated in the snapshot",
              status == 200 and second_snapshot["campaign"]["provinces"] == []
              and second_snapshot["orders"] == [], str(second_snapshot)[:200])
        status, _headers, listing = client.request(
            "GET", f"/v1/campaigns/{second_uid}/orders")
        check("campaigns are isolated in the order list",
              status == 200 and listing["orders"] == [], str(listing)[:200])
    finally:
        server.stop()


# ------------------------------------------------- workspace and LiveRecon API

def test_api_workspace_auto_detection_and_liverecon():
    db_path = new_db_path("workspace")
    windows = [
        FakeWindow(101, "Call of War - Google Chrome", "chrome.exe"),
        FakeWindow(102, "Inbox - Google Chrome", "chrome.exe"),
        FakeWindow(103, "Notes", "notepad.exe"),
    ]
    launched = []

    def lister():
        return list(windows)

    def launcher(name):
        launched.append(name)
        windows.append(FakeWindow(200, "Call of War - Microsoft Edge", "msedge.exe"))
        return object()

    moved = []
    engines = []

    def factory(campaign_id, window, **kwargs):
        engine = FakeEngine(campaign_id, window, **kwargs)
        engines.append(engine)
        return engine

    state = make_state(
        db_path, window_lister=lister, window_launcher=launcher, live_factory=factory,
        work_area_fn=lambda: (0, 0, 1920, 1080),
        move_window_fn=lambda handle, rect: moved.append((handle, rect)) or True)
    db.init_db(path=db_path)
    campaign_id = db.create_campaign("Observed Round", "call_of_war", "Testland", "Allies",
                                     path=db_path)
    uid = db.ensure_campaign_uid(campaign_id, path=db_path)
    server = api.ApiServer(state, port=0)
    client = Client(server.base_url, server.token)
    try:
        server.start_background()
        status, _headers, listing = client.request("GET", "/v1/windows")
        check("the window list is served with the best game candidate first",
              status == 200 and len(listing["windows"]) == 3
              and listing["windows"][0]["handle"] == 101
              and listing["windows"][0]["game"] is True
              and next(item for item in listing["windows"]
                       if item["handle"] == 103)["game"] is False,
              str(listing["windows"])[:400])

        status, _headers, detected = client.request("POST", "/v1/workspace/detect", {})
        check("automatic detection selects the Call of War window",
              status == 200 and detected.get("detected") is True
              and detected["window"]["handle"] == 101
              and detected["workspace"]["state"] == "attached",
              str(detected)[:400])
        check("selecting the window starts continuous passive LiveRecon",
              wait_until(lambda: client.request(
                  "GET", "/v1/liverecon/status")[2]["live"].get("running") is True, 3.0),
              str(client.request("GET", "/v1/liverecon/status")[2])[:300])
        status, _headers, live_status = client.request("GET", "/v1/liverecon/status")
        live_now = live_status["live"]
        check("LiveRecon status names the campaign, window and counters",
              live_now.get("running") is True and live_now.get("campaign") == uid
              and "Call of War" in str(live_now.get("window"))
              and live_now.get("frames_seen") == 3 and live_now.get("analyzed") == 2,
              str(live_now)[:400])
        status, _headers, workspace_status = client.request("GET", "/v1/workspace/status")
        check("workspace status reports client-area capture and live monitoring",
              status == 200 and workspace_status.get("capture") == "client area"
              and workspace_status["window"]["handle"] == 101
              and workspace_status["live"].get("running") is True,
              str(workspace_status)[:300])
        status, _headers, live_intel = client.request("GET", f"/v1/campaigns/{uid}/intel")
        check("LiveRecon observations are stored in the campaign intelligence automatically",
              status == 200 and any(record.get("subject") == "LiveRecon Springfield"
                                    and record.get("value") == "63%"
                                    for record in live_intel.get("records", [])),
              str(live_intel)[:400])
        check("LiveRecon intelligence automatically triggers a persisted Cabinet cycle",
              wait_until(lambda: (db.last_operation_report(campaign_id, path=db_path) or {}).get(
                  "payload", {}).get("kinds") and "liverecon_observation" in
                  (db.last_operation_report(campaign_id, path=db_path) or {}).get(
                      "payload", {}).get("kinds", []), 4.0),
              str(db.last_operation_report(campaign_id, path=db_path))[:400])

        status, _headers, paused = client.request("POST", "/v1/liverecon/pause", {})
        check("LiveRecon pauses", status == 200 and paused["live"].get("changed") is True
              and paused["live"].get("state") == "paused", str(paused)[:300])
        status, _headers, resumed = client.request("POST", "/v1/liverecon/resume", {})
        check("LiveRecon resumes", status == 200 and resumed["live"].get("changed") is True
              and resumed["live"].get("state") == "observing", str(resumed)[:300])
        status, _headers, stopped = client.request("POST", "/v1/liverecon/stop", {})
        check("LiveRecon stops and returns the session summary",
              status == 200 and stopped["live"].get("changed") is True
              and stopped["live"].get("running") is False
              and stopped["live"]["summary"]["frames_seen"] == 3,
              str(stopped)[:400])
        check("LiveRecon events reach the change log",
              any(event["kind"] == "liverecon_observation"
                  for event in state.hub.changes_since(0)["events"]),
              str(state.hub.changes_since(0)["events"])[:300])

        status, _headers, started = client.request(
            "POST", "/v1/liverecon/start", {"campaign": uid})
        first_id = started["live"].get("startedAt")
        check("LiveRecon starts again for a campaign with the selected window",
              status == 200 and started["live"].get("running") is True
              and started["live"].get("campaign") == uid, str(started)[:300])
        status, _headers, again = client.request(
            "POST", "/v1/liverecon/start", {"campaign": uid})
        check("starting the same campaign twice reports already running",
              status == 200 and again["live"].get("alreadyRunning") is True
              and again["live"].get("startedAt") == first_id, str(again)[:300])

        status, _headers, selected = client.request(
            "POST", "/v1/workspace/select", {"handle": 102})
        check("a window is selected by handle",
              status == 200 and selected["selected"] is True
              and selected["window"]["handle"] == 102, str(selected)[:300])
        status, _headers, payload = client.request(
            "POST", "/v1/workspace/select", {"handle": 999})
        check("selecting a missing handle answers 404", status == 404, str(payload))
        status, _headers, payload = client.request("POST", "/v1/workspace/select", {})
        check("selecting without a handle answers 400", status == 400, str(payload))
        client.request("POST", "/v1/liverecon/stop", {})

        status, _headers, layout = client.request(
            "POST", "/v1/workspace/layout", {"sidebarWidth": 460, "apply": True})
        check("the dock layout puts the game left and the sidebar right",
              status == 200 and layout.get("available") is True
              and layout.get("game") == [0, 0, 1460, 1080]
              and layout.get("sidebar") == [1460, 0, 1920, 1080],
              str(layout)[:300])
        check("applying the layout moves only the game window",
              layout.get("applied") is True and moved == [(102, (0, 0, 1460, 1080))],
              str(moved))

        status, _headers, launched_result = client.request(
            "POST", "/v1/workspace/launch", {"browser": "edge"})
        check("the selected browser is launched at Call of War",
              status == 200 and launched_result.get("launched") is True
              and launched == ["edge"], str(launched_result)[:300])
        check("the launched game window is detected and selected automatically",
              wait_until(lambda: (state.workspace.window is not None
                                  and state.workspace.window.handle == 200), 5.0),
              str(state.workspace.status())[:300])
        check("LiveRecon starts automatically for the newly detected window",
              wait_until(lambda: client.request(
                  "GET", "/v1/liverecon/status")[2]["live"].get("running") is True
                  and client.request("GET", "/v1/liverecon/status")[2]["live"].get(
                      "campaign") == uid, 4.0),
              str(client.request("GET", "/v1/liverecon/status")[2])[:300])
        status, _headers, payload = client.request(
            "POST", "/v1/workspace/launch", {"browser": "netscape"})
        check("an unknown browser is refused with 400", status == 400, str(payload))
        last_engine = engines[-1]
        check("the LiveRecon engine used client-area capture settings",
              last_engine.campaign_id == campaign_id
              and last_engine.kwargs.get("map_recognition") is True
              and last_engine.kwargs.get("db_path") == db_path,
              str(last_engine.kwargs)[:300])
    finally:
        client.request("POST", "/v1/liverecon/stop", {})
        server.stop()


# ------------------------------------------- collection and deep Cabinet analysis

def test_api_collection_and_cabinet_analysis():
    db_path = new_db_path("collection_api")
    state = make_state(db_path)
    server = api.ApiServer(state, port=0)
    client = Client(server.base_url, server.token)
    try:
        server.start_background()
        status, _headers, created = client.request(
            "POST", "/v1/campaigns", {"name": "Collection API Round", "nation": "Testland"})
        uid = created["campaign"]["uid"]
        campaign_id = db.campaign_by_uid(uid, path=db_path)["id"]

        status, _headers, listing = client.request("GET", f"/v1/campaigns/{uid}/collection")
        check("the collection checklist is served for the campaign",
              status == 200 and len(listing.get("requirements") or []) == 15
              and listing.get("state") == "idle"
              and listing.get("progress", {}).get("total") == 15
              and listing.get("passiveOnly") is True, str(listing)[:300])

        status, _headers, started = client.request(
            "POST", f"/v1/campaigns/{uid}/collection/start", {"mode": "full"})
        check("Collect All Intelligence starts a persisted full collection",
              status == 200 and started.get("state") == "collecting"
              and bool(started.get("session")) and len(started.get("targets") or []) == 15
              and started.get("current") is not None
              and started.get("estimatedSeconds", 0) > 0, str(started)[:400])
        stored_session = collection.load_session(campaign_id, path=db_path)
        check("the collection session survives a fresh database read",
              stored_session.get("state") == "collecting"
              and stored_session.get("id") == started.get("session"), str(stored_session))
        db.set_campaign_clock(campaign_id, game_day=14, game_speed=2, path=db_path)
        status, _headers, advanced = client.request("GET", f"/v1/campaigns/{uid}/collection")
        clock_requirement = next((item for item in advanced.get("requirements", [])
                                  if item.get("key") == "clock"), {})
        check("the collection checklist advances when supported campaign evidence is stored",
              status == 200 and clock_requirement.get("complete") is True
              and advanced.get("progress", {}).get("completed", 0) >= 1,
              str(advanced.get("progress")))
        status, _headers, paused = client.request(
            "POST", f"/v1/campaigns/{uid}/collection/pause", {})
        check("the collection API pauses the session",
              status == 200 and paused.get("state") == "paused", str(paused)[:200])
        status, _headers, resumed = client.request(
            "POST", f"/v1/campaigns/{uid}/collection/resume", {})
        check("the collection API resumes the session",
              status == 200 and resumed.get("state") == "collecting", str(resumed)[:200])
        status, _headers, stopped = client.request(
            "POST", f"/v1/campaigns/{uid}/collection/cancel", {})
        check("the collection API cancels without deleting campaign memory",
              status == 200 and stopped.get("state") == "cancelled", str(stopped)[:200])

        status, _headers, started_quick = client.request(
            "POST", f"/v1/campaigns/{uid}/collection/start", {"mode": "quick"})
        check("Quick Update excludes groups already refreshed by campaign evidence",
              status == 200 and started_quick.get("mode") == "quick"
              and "clock" not in (started_quick.get("targets") or [])
              and len(started_quick.get("targets") or []) < 15,
              str(started_quick)[:300])
        client.request("POST", f"/v1/campaigns/{uid}/collection/cancel", {})
        db.set_campaign_clock(campaign_id, game_day=14, game_speed=2, path=db_path)
        intel.add_live(campaign_id, [
            {"kind": "province", "subject": "Springfield", "attribute": "morale",
             "value": "63%", "numeric": 63, "confidence": 0.8, "screen": "province_admin"},
            {"kind": "resource", "subject": "food", "attribute": "stockpile",
             "value": "9,000", "numeric": 9000, "confidence": 0.9,
             "screen": "resource_overview"},
        ], source="test", path=db_path)

        status, _headers, accepted = client.request(
            "POST", f"/v1/campaigns/{uid}/cabinet/analyze", {})
        check("Deep Cabinet Analysis is accepted by the bounded worker",
              status == 202 and accepted.get("accepted") is True
              and accepted.get("analysis", {}).get("state") in ("queued", "running"),
              str(accepted)[:300])
        check("the deep Cabinet analysis finishes in the background", wait_until(
            lambda: client.request("GET", f"/v1/campaigns/{uid}/cabinet/analysis")[2]
            .get("analysis", {}).get("state") in ("done", "error"), 8.0),
            str(client.request("GET", f"/v1/campaigns/{uid}/cabinet/analysis")[2])[:300])
        status, _headers, finished = client.request(
            "GET", f"/v1/campaigns/{uid}/cabinet/analysis")
        analysis = finished.get("analysis", {}) if isinstance(finished, dict) else {}
        check("the deep Cabinet analysis returns a comprehensive briefing",
              analysis.get("state") == "done" and analysis.get("findings", 0) >= 1
              and analysis.get("priorities", 0) >= 1 and analysis.get("durationMs", 0) >= 0,
              str(analysis)[:300])
        cached = state.hub.analysis(campaign_id)
        check("the deep analysis updates the automatic analysis result",
              isinstance(cached, dict) and isinstance(cached.get("data"), dict)
              and cached["data"].get("deep") is True
              and isinstance(cached["data"].get("briefing"), dict),
              str(cached)[:300])

        status, _headers, diag = client.request(
            "GET", f"/v1/campaigns/{uid}/diagnostics")
        capture = diag.get("capture", {}) if isinstance(diag, dict) else {}
        check("diagnostics separate capture attempts from changed frames and failures",
              status == 200 and "captures" in capture and "duplicates" in capture
              and "captureErrors" in capture and "unreadable" in capture
              and "queueReplaced" in capture and "changedFrames" in capture,
              str(capture)[:300])
        timings = diag.get("timings", {}) if isinstance(diag, dict) else {}
        check("diagnostics report OCR, queue, ministry, API and database timings",
              isinstance(timings.get("ocr"), dict)
              and isinstance(timings.get("ministry"), dict)
              and timings.get("ministry", {}).get("lastMs") is not None
              and isinstance(timings.get("api"), dict)
              and timings.get("api", {}).get("requests", 0) >= 1
              and isinstance(timings.get("database"), dict)
              and "operations" in timings.get("database", {}),
              str(timings)[:400])
    finally:
        server.stop()


# ------------------------------------------------------------- import endpoint

def test_api_import_endpoint():
    db_path = new_db_path("import")
    state = make_state(db_path)
    server = api.ApiServer(state, port=0)
    client = Client(server.base_url, server.token)
    uid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    document = {
        "schemaVersion": 1, "exportedAt": "2026-12-19T10:00:00Z",
        "campaign": {
            "id": uid, "name": "Imported Round",
            "nation": {"name": "Testland", "doctrine": "Allies", "dayOfGame": 4,
                       "victoryPoints": 0, "provinceCount": 1, "isPremium": False},
            "createdAt": "2026-12-19T10:00:00Z", "updatedAt": "2026-12-19T10:00:00Z",
            "provinces": [{
                "id": "p1", "name": "Topeka", "isCapital": False, "isUrban": True,
                "morale": 55, "produces": "metal", "terrain": "plains",
                "buildings": [], "isOwned": True, "provenance": "observed",
                "observedAt": "2026-12-19T10:00:00Z",
            }],
            "armies": [], "intel": [], "economy": None, "production": [],
            "research": [], "diplomacy": [], "market": [], "objectives": [],
            "lastCollection": None,
        },
        "orders": [{
            "id": "imp-1", "title": "Imported order", "department": "Production",
            "objective": "Start tank production", "status": "Pending",
            "createdAt": "2026-12-19T10:00:00Z", "guidedSteps": [],
            "affectedTargets": [], "requiredResources": {}, "confidence": 0.6,
        }],
    }
    try:
        server.start_background()
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/import", document)
        check("an interchange file creates a round that is new to Python",
              status == 200 and payload["imported"]["campaigns_created"] == 1
              and payload["imported"]["orders"] == 1
              and payload["campaign"]["uid"] == uid, str(payload)[:400])
        status, _headers, snapshot = client.request(
            "GET", f"/v1/campaigns/{uid}/snapshot")
        check("the imported round is served back through the snapshot",
              status == 200 and snapshot["campaign"]["provinces"][0]["name"] == "Topeka"
              and snapshot["campaign"]["provinces"][0]["morale"] == 55,
              str(snapshot["campaign"]["provinces"])[:300])
        check("the imported order is served back through the snapshot",
              status == 200 and len(snapshot["orders"]) == 1
              and snapshot["orders"][0]["id"] == "imp-1", str(snapshot["orders"])[:300])
        other = {**document, "campaign": {**document["campaign"],
                                          "id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"}}
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/import", other)
        check("a file for another round is refused with 400",
              status == 400 and "different campaign" in payload.get("error", ""),
              str(payload)[:200])
        newer = {**document, "schemaVersion": 2}
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{uid}/import", newer)
        check("a newer interchange schema is refused with a plain message",
              status == 400 and "newer version" in payload.get("error", ""),
              str(payload)[:200])
        web_uid = "ffffffff-ffff-4fff-8fff-ffffffffffff"
        store = {
            "schema": 1,
            "campaigns": [{**document["campaign"], "id": web_uid, "name": "Web Import"}],
            "orders": {web_uid: [{**document["orders"][0], "id": "web-imp-1"}]},
        }
        status, _headers, payload = client.request(
            "POST", f"/v1/campaigns/{web_uid}/import", store)
        check("a web store export is imported through the endpoint",
              status == 200 and payload["imported"]["campaigns_created"] == 1
              and payload["imported"]["orders"] == 1, str(payload)[:300])
        status, _headers, listing = client.request(
            "GET", f"/v1/campaigns/{web_uid}/orders")
        check("the imported web order is listed",
              status == 200 and any(item["id"] == "web-imp-1"
                                    for item in listing["orders"]),
              str(listing)[:300])
    finally:
        server.stop()


# ------------------------------------------------------------ module entrypoint

def test_module_entrypoint_announces_once():
    folder = Path(tempfile.mkdtemp(prefix="lwc_api_proc_"))
    environment = dict(os.environ)
    environment["LWC_DATA_DIR"] = str(folder)
    process = subprocess.Popen(
        [sys.executable, "-m", "lwc.api", "--port", "0", "--no-watch-windows",
         "--no-model", "--data-dir", str(folder)],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=environment)
    line_holder = []
    read_event = threading.Event()

    def read_line():
        try:
            line_holder.append(process.stdout.readline())
        except Exception:                              # noqa: BLE001
            line_holder.append("")
        read_event.set()

    reader = threading.Thread(target=read_line, daemon=True)
    reader.start()
    try:
        finished = read_event.wait(25.0)
        check("the API module starts and announces itself", finished, "no output in 25 s")
        announcement = {}
        if finished and line_holder and line_holder[0].strip():
            try:
                announcement = json.loads(line_holder[0])
            except json.JSONDecodeError:
                announcement = {}
        check("the announcement is one JSON line with port, token and pid",
              announcement.get("port", 0) > 0 and len(str(announcement.get("token", ""))) >= 24
              and announcement.get("host") == "127.0.0.1"
              and announcement.get("pid") == process.pid, str(announcement)[:200])
        if announcement.get("port"):
            client = Client(f"http://127.0.0.1:{announcement['port']}",
                            str(announcement["token"]))
            status, _headers, payload = client.request("GET", "/health")
            check("the announced loopback API answers health with its token",
                  status == 200 and payload.get("ok") is True
                  and payload.get("schema") == 11, str(payload)[:200])
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        remainder = process.stdout.read() if process.stdout is not None else ""
        check("nothing else is printed to stdout after the announcement",
              remainder.strip() == "", remainder[:120])
    finally:
        if process.poll() is None:
            process.kill()
        if process.stderr is not None:
            process.stderr.close()
        if process.stdout is not None:
            process.stdout.close()


def main() -> int:
    for test in (test_schema_v10_migration_keeps_rows,
                 test_api_auth_health_and_cors,
                 test_api_campaign_intel_orders_events,
                 test_api_workspace_auto_detection_and_liverecon,
                 test_api_collection_and_cabinet_analysis,
                 test_api_import_endpoint,
                 test_module_entrypoint_announces_once):
        try:
            test()
        except Exception as exc:                          # noqa: BLE001 - report, keep going
            import traceback
            traceback.print_exc()
            CHECKS["failed"] += 1
            CHECKS["messages"].append(f"{test.__name__} raised {type(exc).__name__}: {exc}")
    if CHECKS["messages"]:
        print("\n".join(CHECKS["messages"][:30]))
    print(f"{CHECKS['passed']}/{CHECKS['passed'] + CHECKS['failed']} checks passed")
    return 0 if CHECKS["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
