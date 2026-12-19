"""Quality checks for failure paths: OCR errors, bad model output, restarts, backups.

These tests do not need a game window and do not call the language model.
Run: python tests/test_app_quality.py
"""
from __future__ import annotations

import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from lwc import analysis, combat, db, ocr, vision  # noqa: E402
from lwc.config import Settings  # noqa: E402
from lwc.ollama import Ollama, OllamaError  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import make_fixture  # noqa: E402


def _temp_db():
    folder = tempfile.mkdtemp(prefix="lwc-test-")
    return Path(folder) / "test.db"


def test_realistic_layout_is_read():
    image = make_fixture.build()
    assert image.width == 1280
    result = ocr.read(image, "tesseract")
    assert result.ok, f"OCR must run on a normal panel layout: {result.error}"
    text = result.text.lower()
    for expected in ("normandy", "infantry", "artillery", "diplomacy"):
        assert expected in text, f"OCR missed '{expected}' in a realistic layout"
    assert any(abs(value - 47) < 1 for value in result.percentages), "province morale must be read"


def test_ocr_failure_is_reported_not_raised():
    result = ocr.read(make_fixture.build(), "C:/definitely/not/tesseract.exe")
    assert result.ok is False
    assert result.error, "a missing OCR engine must give a reason, not a crash"
    assert result.text == ""


def test_unknown_unit_is_flagged_not_invented():
    units = [{"generic_name": "Infantry", "unit_name": "Infantry Type 1932", "level": 1,
              "armor_class": "Unarmored", "hitpoints": 15.0,
              "combat": {"unarmored": {"attack": 3, "defense": 4.5}},
              "terrain": {}, "costs": {}}]
    state = {
        "armies": [
            {"owner": "Me", "relation": "self", "province": "A", "confidence": 0.9,
             "observed_at": db.now_iso(),
             "units": [{"type": "Infantry", "count": 5, "level": 1, "hp_percent": 100}]},
            {"owner": "Enemy", "relation": "enemy", "province": "B", "confidence": 0.9,
             "observed_at": db.now_iso(),
             "units": [{"type": "Flying Saucer", "count": 3, "level": 1, "hp_percent": 100}]},
        ],
        "provinces": [], "resources": {}, "diplomacy": [],
    }
    stacks, missing = analysis.army_stacks(state["armies"][1], units, "Allies", {})
    assert stacks == [], "an unknown unit must not become a stack"
    assert missing == ["Flying Saucer"]
    state["unresolved_units"] = missing
    recipes = analysis.analyser(state, units, "Allies", {})
    assert any("matched" in r["title"] for r in recipes), "the user must be told about the unmatched name"


def test_missing_information_gives_no_fake_answers():
    state = {"armies": [], "provinces": [], "resources": {}, "diplomacy": [],
             "unresolved_units": [], "partial_region": False}
    recipes = analysis.analyser(state, [], "Allies", {})
    assert recipes == [], "with no observations the engine must stay silent"
    answer = analysis.resolve_answer("Where is my weakest border?", state, recipes)
    assert "Analyse" in answer or "No own provinces" in answer


def test_model_unreachable_is_a_clean_error():
    client = Ollama("http://127.0.0.1:9", timeout=3)
    assert client.available() is False
    result, raw, error = vision.analyse(client, "any-model", "missing.png", "call_of_war")
    assert result == {}
    assert error, "a failure must always carry a readable reason"
    assert any(phrase in error for phrase in ("Cannot reach", "did not answer", "missing")), error


def test_unload_without_model_does_not_raise():
    client = Ollama("http://127.0.0.1:9", timeout=2)
    client.unload()                      # must not raise
    assert client.loaded_models() == []


def test_restart_keeps_campaign_data():
    path = _temp_db()
    db.init_db(path)
    campaign = db.create_campaign("Persist me", "call_of_war", path=path)
    db.add_observation(campaign, "test", {"screen": "x"}, {"armies": []}, path=path)
    db.add_recommendation(campaign, {"category": "Military", "priority": "High", "title": "Hold",
                                     "evidence": "seen", "action": "do it"}, path=path)
    first = db.observations(campaign, path=path)
    # Simulate a full restart: a new connection pool, same file.
    db.init_db(path)
    second = db.observations(campaign, path=path)
    assert len(first) == len(second) == 1
    assert db.campaigns(path)[0]["name"] == "Persist me"
    assert len(db.recommendations(campaign, path=path)) == 1


def test_database_integrity_and_backup():
    path = _temp_db()
    db.init_db(path)
    db.create_campaign("Backup me", "call_of_war", path=path)
    ok, detail = db.integrity_check(path)
    assert ok, detail
    backup = db.backup_database(keep=3, path=path)
    assert backup is not None and backup.exists()
    assert backup.stat().st_size > 0
    assert "ok" in db.integrity_check(backup)[1]


def test_backups_are_pruned():
    path = _temp_db()
    db.init_db(path)
    folder = path.parent / "backups"
    for index in range(6):
        old = folder / f"cabinet-2020010{index}-000000.db"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(b"x")
    db.backup_database(keep=2, path=path)
    assert len(list(folder.glob("cabinet-*.db"))) <= 3, "old backups must be pruned"


def test_combat_is_repeatable_and_framed_as_a_range():
    unit = {"generic_name": "Infantry", "unit_name": "Infantry Type 1932", "level": 1,
            "armor_class": "Unarmored", "hitpoints": 15.0,
            "combat": {"unarmored": {"attack": 3, "defense": 4.5}},
            "terrain": {"plains": {"strength_modifier": None}}, "costs": {}}
    attacker = [combat.render_stack(unit, 1, 8, 100.0)]
    defender = [combat.render_stack(unit, 1, 4, 100.0)]
    first = combat.simulate_battle(attacker, defender, rng=random.Random(11))
    second = combat.simulate_battle(attacker, defender, rng=random.Random(11))
    assert first["rounds"] == second["rounds"]
    assert first["attacker_hp_remaining_pct"] == second["attacker_hp_remaining_pct"]
    sim = combat.monte_carlo(attacker, defender, runs=40, seed=5)
    again = combat.monte_carlo(attacker, defender, runs=40, seed=5)
    assert sim == again, "a seeded simulation must repeat exactly"
    assert sim["attacker_hp_pct_p10"] <= sim["attacker_hp_pct_p90"]
    assert "win_rate_pct" in sim


def test_settings_round_trip():
    folder = tempfile.mkdtemp(prefix="lwc-settings-")
    path = Path(folder) / "settings.json"
    settings = Settings()
    settings.monitor_interval_s = 31
    settings.overlay_alpha = 0.7
    settings.analyse_only_changes = False
    settings.save(path)
    loaded = Settings.load(path)
    assert loaded.monitor_interval_s == 31
    assert abs(loaded.overlay_alpha - 0.7) < 1e-9
    assert loaded.analyse_only_changes is False


def test_vision_merge_keeps_old_and_new_items():
    base = {
        "game": "call_of_war", "screen": "full screen", "day": 10,
        "resources": {"food": 100, "metal": 50},
        "armies": [{"owner": "Enemy", "relation": "enemy", "province": "Lyon",
                    "units": [{"type": "Infantry", "count": 5, "level": 1, "hp_percent": 100}],
                    "confidence": 0.8, "evidence_class": "observed"}],
        "provinces": [{"name": "Lyon", "relation": "enemy", "morale": 50, "terrain": "plains",
                       "confidence": 0.8, "evidence_class": "observed"}],
        "diplomacy": [],
    }
    fresh = {
        "game": "call_of_war", "screen": "crop", "day": None,
        "resources": {"metal": 80},
        "armies": [{"owner": "Enemy", "relation": "enemy", "province": "Lyon",
                    "units": [{"type": "Infantry", "count": 9, "level": 1, "hp_percent": 100}],
                    "confidence": 0.9, "evidence_class": "observed"}],
        "provinces": [], "diplomacy": [],
    }
    merged = vision.merge(base, fresh)
    assert merged["resources"]["food"] == 100, "a crop cannot erase a resource it did not see"
    assert merged["resources"]["metal"] == 80, "a fresh reading must win"
    assert len(merged["armies"]) == 1 and merged["armies"][0]["units"][0]["count"] == 9
    assert merged["provinces"][0]["name"] == "Lyon", "old provinces must survive a crop"
    assert merged["partial_region"] is True


def test_recommendations_are_prioritised_and_explained():
    units = [{"generic_name": "Infantry", "unit_name": "Infantry Type 1932", "level": 1,
              "armor_class": "Unarmored", "hitpoints": 15.0,
              "combat": {"unarmored": {"attack": 3, "defense": 4.5}},
              "terrain": {}, "costs": {"food": 1100, "manpower": 950}}]
    state = {
        "armies": [
            {"owner": "Me", "relation": "self", "province": "Paris", "confidence": 0.9,
             "observed_at": db.now_iso(),
             "units": [{"type": "Infantry", "count": 2, "level": 1, "hp_percent": 100}]},
            {"owner": "Enemy", "relation": "enemy", "province": "Paris", "confidence": 0.9,
             "observed_at": db.now_iso(),
             "units": [{"type": "Infantry", "count": 20, "level": 1, "hp_percent": 100}]},
        ],
        "provinces": [{"name": "Paris", "relation": "self", "morale": 18, "terrain": "urban",
                       "confidence": 0.9}],
        "resources": {"food": 0},
        "diplomacy": [{"nation": "Spain", "relation": "peace", "confidence": 0.5},
                      {"nation": "Italy", "relation": "alliance", "confidence": 0.5}],
        "unresolved_units": [],
    }
    recipes = analysis.analyser(state, units, "Allies", {}, changes=["New army seen: Enemy in Paris"])
    assert recipes, "a hopeless defence must produce advice"
    priorities = [r["priority"] for r in recipes]
    assert priorities[0] in ("Critical", "High")
    for recipe in recipes:
        for field in ("category", "priority", "title", "evidence", "action", "risk", "confidence", "stats"):
            assert field in recipe, f"{field} missing from a recommendation"
    assert any("change" in r["title"].lower() for r in recipes), "a change in enemy activity must be reported"


def test_overlay_stays_responsive():
    # The overlay must redraw fast, even with a long briefing and while busy.
    import tkinter as tk

    from lwc.ui import widgets
    from lwc.ui.overlay import Overlay

    class FakeApp:
        def __init__(self):
            self.settings = Settings()
            self.monitoring = False
            self.overlay = None

        def overlay_analyze(self):
            pass

        def toggle_monitor(self):
            pass

        def show_dashboard(self):
            pass

    root = tk.Tk()
    root.withdraw()
    try:
        app = FakeApp()
        overlay = Overlay(root, app)
        overlay.withdraw()
        recipes = [
            {"priority": "Critical", "category": "Military", "title": "Long title " * 8,
             "evidence": "Evidence " * 40, "action": "Do this. " * 30, "risk": "Risk " * 20,
             "confidence": "High", "stats": {}}
            for _ in range(6)
        ]
        started = time.time()
        for _ in range(40):
            overlay.update_recommendation(recipes, extra="changes")
            overlay.set_busy(True, "working 5s - vision model")
            overlay.update()
        overlay.set_busy(False)
        overlay.toggle_compact()
        overlay.update()
        per_update = (time.time() - started) / 40
        assert per_update < 0.05, f"overlay update took {per_update * 1000:.0f} ms, too slow"
        assert app.settings.overlay_compact is True, "compact mode must be remembered"
        overlay.close()
    finally:
        root.destroy()


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        started = time.time()
        try:
            test()
            print(f"PASS {test.__name__} ({time.time() - started:.2f}s)")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
        except Exception as exc:                              # noqa: BLE001
            failures += 1
            print(f"ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
