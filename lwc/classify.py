"""Name the kind of screen a screenshot shows, using its visible text.

Words the game always writes in its menus are a reliable sign. Panel titles
(Province Administration, Armies, Stock Market, Reports) win over words from
the map behind an open panel. When nothing matches, the result is "unknown"
and the user picks the screen by hand.
"""
from __future__ import annotations

import re

SCREENS = (
    ("province_admin", "Province Administration"),
    ("resource_overview", "Resource Overview"),
    ("strategic_map", "Strategic Map"),
    ("army_info", "Army Information"),
    ("military_production", "Military Production"),
    ("construction", "Construction Queues"),
    ("research", "Research"),
    ("diplomacy", "Diplomacy"),
    ("coalition", "Coalition Information"),
    ("espionage", "Espionage Reports"),
    ("newspaper", "Newspaper and World News"),
    ("combat_report", "Combat Reports"),
    ("victory_points", "Victory Points and Rankings"),
    ("stock_market", "Stock Market"),
)

LABELS = dict(SCREENS)

SIGNATURES: dict[str, tuple[tuple[str, int], ...]] = {
    "province_admin": (("province administration", 8), ("administration", 2), ("provinces", 3),
                       ("build queue", 4), ("morale", 2), ("daily production", 4),
                       ("construction", 1), ("province", 1)),
    "resource_overview": (("resource", 2), ("stockpile", 3), ("production per hour", 3),
                          ("food", 1), ("goods", 1), ("metal", 1)),
    "strategic_map": (("province", 2), ("army", 1), ("map", 2), ("day", 1)),
    "army_info": (("armies", 6), ("army information", 6), ("idle", 2), ("moving", 2),
                  ("under attack", 4), ("refueling", 3), ("division", 1), ("regiment", 1),
                  ("squadron", 1), ("armored", 1), ("anti air", 2), ("artillery", 1),
                  ("militia", 1), ("army", 2), ("unit", 2)),
    "military_production": (("military production", 6), ("production", 1), ("queue", 3),
                            ("barracks", 1), ("tank factory", 3)),
    "construction": (("construction", 5), ("building", 2), ("build", 2), ("upgrade", 2)),
    "research": (("research", 5), ("technology", 2), ("doctrine", 2), ("tree", 1)),
    "diplomacy": (("diplomacy", 5), ("right of way", 4), ("embargo", 3), ("declare war", 4),
                  ("peace", 2)),
    "coalition": (("coalition", 6), ("alliance", 3), ("member", 1)),
    "espionage": (("espionage", 6), ("espionage headquarters", 8), ("intelligence report", 5),
                  ("spy missions", 5), ("spies", 2), ("spy", 3), ("agent", 2),
                  ("show reports", 4), ("political relations", 3), ("reports", 1),
                  ("mission", 1)),
    "newspaper": (("newspaper", 6), ("world news", 5), ("headline", 2)),
    "combat_report": (("battle report", 6), ("combat report", 6), ("losses", 2),
                      ("casualties", 2)),
    "victory_points": (("victory points", 6), ("ranking", 3), ("rank", 1), ("points", 1)),
    "stock_market": (("stock market", 8), ("buy food", 3), ("sell food", 3), ("buy metal", 3),
                     ("sell metal", 3), ("buy oil", 3), ("sell oil", 3), ("my trades", 5),
                     ("all offers", 4), ("current orders", 4), ("executed orders", 4),
                     ("unit price", 3), ("new york stock exchange", 5)),
}

# Distinctive titles of an open panel. A match beats the map behind the panel.
PANEL_TITLES: dict[str, tuple[str, ...]] = {
    "province_admin": ("province administration", "build queue"),
    "army_info": ("army information", "armies"),
    "stock_market": ("stock market", "my trades", "all offers", "current orders",
                     "executed orders"),
    "espionage": ("espionage headquarters", "intelligence report", "spy missions",
                  "show reports"),
}


def score_text(text: str) -> dict[str, int]:
    lowered = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    scores: dict[str, int] = {}
    for screen, signatures in SIGNATURES.items():
        total = 0
        for phrase, weight in signatures:
            if phrase in lowered:
                total += weight
        if total:
            scores[screen] = total
    return scores


def _phrase_in(phrase: str, lowered: str) -> bool:
    return re.search(r"(?<![a-z])" + re.escape(phrase) + r"(?![a-z])", lowered) is not None


def find_panel_title(text: str) -> str | None:
    """Return the screen whose distinctive panel title is in the text, or None."""
    lowered = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    for screen, phrases in PANEL_TITLES.items():
        if any(_phrase_in(phrase, lowered) for phrase in phrases):
            return screen
    return None


def _has_resource_hud(lowered: str) -> bool:
    """The map has no panel. Its top bar shows several 9.6k / 1.6k/36k values."""
    compact = len(re.findall(r"\b\d+(?:[.,]\d+)?k\b", lowered))
    return compact >= 3


def classify(text: str, filename: str = "") -> dict:
    """Return {"screen", "label", "confidence", "scores", "alternatives", "reason"}."""
    lowered = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    scores = score_text(text)
    name_hint = filename.lower()
    for screen, _ in SCREENS:
        if screen.replace("_", " ") in name_hint or screen in name_hint:
            # A clear file name is strong evidence: people rename screenshots on purpose.
            scores[screen] = scores.get(screen, 0) + 14
    panel_title = find_panel_title(text)
    if panel_title:
        scores[panel_title] = scores.get(panel_title, 0) + 12
    percent_lines = sum(1 for line in (text or "").splitlines() if "%" in line)
    menu_words = {"morale", "production", "province", "administration", "daily", "resources",
                  "resource", "world", "news", "army", "armies", "research", "diplomacy",
                  "espionage", "report", "reports", "construction", "building", "military",
                  "stockpile", "victory", "points", "ranking", "coalition", "alliance",
                  "governor", "active", "premium", "options", "settings", "confirm", "cancel",
                  "provinces", "build", "queue", "buildings", "idle", "moving", "division",
                  "regiment", "squadron", "stock", "market", "trades", "offers", "orders"}
    place_names = sum(1 for match in re.findall(r"\b[A-Z][A-Za-z]{3,}\b", text or "")
                      if match.lower() not in menu_words)
    if scores.get("province_admin"):
        strong = ("administration" in lowered or "province_admin" in name_hint
                  or percent_lines >= 3 or panel_title == "province_admin")
        if not strong:
            scores["province_admin"] = min(scores["province_admin"], 1)
    if not panel_title:
        # Many capitalised place names with no panel title: this is the map, even
        # when a province panel shows "daily production" for the selected province.
        if place_names >= 6 or (place_names >= 2 and percent_lines <= 2):
            scores["strategic_map"] = max(scores.get("strategic_map", 0), 8)
        elif "call of war" in lowered and _has_resource_hud(lowered):
            # Top resource bar and no panel or table text: the map view.
            scores["strategic_map"] = max(scores.get("strategic_map", 0), 6)
    if not scores:
        return {"screen": "unknown", "label": "Unknown screen", "confidence": 0.0,
                "scores": {}, "alternatives": [], "panel_title": panel_title,
                "reason": "No game menu words were readable. Choose the screen by hand."}
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best, best_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if best_score < 4 and "_" not in name_hint:
        return {"screen": "unknown", "label": "Unknown screen", "confidence": 0.2,
                "scores": dict(ranked[:4]), "alternatives": [], "panel_title": panel_title,
                "reason": "Only weak menu words were readable. Choose the screen by hand."}
    margin = (best_score - second) / best_score if best_score else 0
    confidence = min(0.95, 0.35 + 0.35 * margin + 0.03 * min(best_score, 8))
    if best_score < 3:
        confidence = min(confidence, 0.35)
    if panel_title == best:
        confidence = max(confidence, 0.85 if best_score >= 12 else 0.75)
    reason = (f"Panel title matched ({panel_title}); {best_score} points"
              if panel_title == best else
              f"Matched {best_score} points of menu text"
              + (f", next best {second}" if second else ""))
    return {
        "screen": best,
        "label": LABELS.get(best, best),
        "confidence": round(confidence, 2),
        "scores": dict(ranked[:4]),
        "alternatives": [LABELS.get(name, name) for name, _ in ranked[1:4]],
        "panel_title": panel_title,
        "reason": reason,
    }


def label_for(screen: str) -> str:
    return LABELS.get(screen, screen or "Unknown screen")
