"""JSON extraction checks, including the truncated-reply bug found on 2026-12-13."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lwc.ollama import extract_json, parse_json  # noqa: E402
from lwc.vision import normalise  # noqa: E402

FULL = """Here is the analysis:
{"game": "call_of_war", "day": 24, "armies": [{"owner": "Germany", "relation": "self",
 "province": "Normandy", "units": [{"type": "Infantry", "count": 20, "level": 3,
 "hp_percent": 100}], "confidence": 0.9, "evidence_class": "observed"}], "provinces": []}
"""

TRUNCATED = """{"game": "call_of_war", "day": 24,
 "resources": {"food": 12450, "money": 22300},
 "armies": [{"owner": "Germany", "relation": "self", "province": "Normandy",
   "units": [{"type": "Infantry", "count": 20, "level": 3, "hp_percent": 100},
             {"type": "Medium Tank", "count": 6, "level": 4, "hp_percent": 85}],
   "confidence": 1.0, "evidence_class": "observed"},
  {"owner": "France", "relation": "enemy", "province": "Normandy",
   "units": [{"type": "Light Tank", "count": 3, "level": 2, "hp_percent": 95}],
   "confidence": 0.9, "evidence_class": "observed"}],
 "provinces": [{"name": "Normandy", "owner": "France", "relation": "enemy", "morale": 47,
   "terrain": "plains", "confidence": 1.0, "evidence_class": "observed"},
   {"name": "Paris", "owner": null, "relation": "neutral", "morale": null, "terra"""


def test_full_json_parsed_without_warning():
    data, truncated = parse_json(FULL)
    assert not truncated
    assert data["day"] == 24


def test_truncated_json_keeps_outer_object():
    data, truncated = parse_json(TRUNCATED)
    assert truncated, "a cut-off reply must be flagged"
    assert data.get("day") == 24
    assert len(data.get("armies", [])) == 2
    assert data["resources"]["food"] == 12450, "must not fall back to a nested fragment only"


def test_truncated_result_normalises():
    data, _ = parse_json(TRUNCATED)
    result = normalise(data)
    assert len(result["armies"]) == 2
    assert result["armies"][0]["units"][0]["type"] == "Infantry"
    assert result["armies"][0]["confidence"] == 1.0


def test_bad_text_returns_empty():
    assert extract_json("no json here") == {}
    assert extract_json("") == {}


def test_normalise_rejects_invented_values():
    result = normalise({
        "game": "chess",
        "armies": [{"owner": "X", "relation": "maybe", "units": [{"type": "", "count": -5}],
                    "confidence": 42, "evidence_class": "guess"}],
        "provinces": [{"relation": "enemy"}],
        "diplomacy": [{"nation": "Italy", "relation": "friendship"}],
    })
    assert result["game"] == "unknown"
    assert result["armies"] == []
    assert result["provinces"] == []
    assert result["diplomacy"][0]["relation"] == "unknown"


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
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
