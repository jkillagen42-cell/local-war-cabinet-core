# Real gameplay evidence audit

Audited: 2026-12-17T06:13:28+00:00 | Manifest verified: 2026-12-17

## Summary

- Real gameplay images found: **13**
- Validated on real gameplay: **5 systems**
- Partially validated on real gameplay: **1 system**
- Not validated on real gameplay: **6 systems**
- Interface preview screenshots (not gameplay proof): **16**
- Individual Army Information panel real screenshots: **0** — No individual Army Information panel screenshots in tests/fixtures/real_army_detail/. Synthetic parser checks are not real gameplay proof.

## Validation status by system

### Strategic map top-bar stockpiles and capacity — `validated_real`

- Measured: 32/32 visible top-bar values correct (100%); fixed identity layout food/goods/metal/oil/rare/manpower/gold.
- Evidence files found: 4
- Evaluation script: scripts/eval_economy.py
- Limit: Map top bar only; the separate resource overview panel has not been captured.

### Province Administration table rows — `validated_real`

- Measured: 10 province rows accepted; resource identities behind numeric production stay unidentified and are not guessed.
- Evidence files found: 1
- Evaluation script: scripts/eval_economy.py
- Limit: Only one real frame; province ownership, victory points and fortification values need a province panel capture.

### Stock Market All Offers — `validated_real`

- Measured: 3/3 expected buy offers correct, 3 sell offers read, 5 ambiguous rows rejected.
- Evidence files found: 1
- Evaluation script: scripts/eval_economy.py
- Limit: One capture and one market state.

### Stock Market My Trades — `validated_real`

- Measured: 7 transaction rows and 4/4 spending totals read; traded resource is not guessed.
- Evidence files found: 1
- Evaluation script: scripts/eval_economy.py
- Limit: One capture.

### ARMIES list summaries — `validated_real`

- Measured: Rows parsed 5/5, 11/11, 11/11 with no extras; 201/210 field comparisons correct (95.7%); health 25/27; speed 20/27 with 7 ambiguous values left blank and 0 wrong guesses; IDs, names, locations, statuses and unit fractions 27/27.
- Evidence files found: 3
- Evaluation script: scripts/eval_military_accuracy.py
- Limit: The ARMIES list has no unit type, level or owner columns, so composition requires an individual Army Information panel.

### Strategic map labels, counters and relative positions — `partial_real`

- Measured: Two real map views (zoomed-out and zoomed-in near HOLTON/OLATHE) read 9 and 2 labels and 16 and 7 counters in about 4.6 s per full read; counter-to-province associations above 0.65 were 1/16 and 0/7; duplicates stayed zero on repeat.
- Evidence files found: 2
- Evaluation script: scripts/eval_geography.py
- Limit: Only two real views and two zoom levels. Pan/zoom stability was checked on synthetic views, not real captures. More regions and zoom levels are needed.

### Individual Army Information panel — `not_validated_real`

- Measured: 0 real individual Army Information panels in available real screenshots. Synthetic text layout only (14 fields, 2 unit rows); this is a parser check, not real gameplay proof.
- Evidence files found: 0
- Evaluation script: scripts/eval_military_accuracy.py; scripts/eval_geography.py
- Limit: Real detail-panel accuracy is unverified until real panels are captured and imported.

### Construction, research and military production queues — `not_validated_real`

- Measured: 0 real construction, research or military production queue screenshots.
- Evidence files found: 0
- Evaluation script: scripts/eval_economy.py
- Limit: Queue parser is tested on synthetic text only, not on real gameplay.

### Diplomacy and coalition relations — `not_validated_real`

- Measured: 0 real Diplomacy or Coalition panel screenshots.
- Evidence files found: 0
- Evaluation script: not available
- Limit: Relations and coalition members must be confirmed manually from the panel.

### Resource overview panel (production and consumption) — `not_validated_real`

- Measured: 0 real resource overview panel screenshots. Top-bar stockpiles on the strategic map are validated separately.
- Evidence files found: 0
- Evaluation script: scripts/eval_economy.py
- Limit: Hourly production and consumption factors are not validated on real gameplay.

### Espionage reports — `not_validated_real`

- Measured: One real frame (frame-0002.jpg) was classified as unsupported espionage and stored no records.
- Evidence files found: 0
- Evaluation script: tests/test_live.py replay
- Limit: No espionage parsing accuracy claimed.

### Battle reports and combat outcomes — `not_validated_real`

- Measured: 0 real battle report screenshots; combat estimates are synthetic simulations on the local ruleset.
- Evidence files found: 0
- Evaluation script: scripts/eval_military_accuracy.py
- Limit: Combat outcome accuracy is not validated on real battles.

## Audit text

```text
REAL GAMEPLAY EVIDENCE AUDIT
Audited: 2026-12-17T06:13:28+00:00 | Manifest verified: 2026-12-17
Real images found: 13 | Interface screenshots (not gameplay proof): 16

REAL SESSIONS
- 20261216-105929: 11/11 frames present; recording captures=162, kept=11, duplicates=151
- real_gameplay_20261216: 2/2 frames present; recording captures=2

RECOGNITION VALIDATION STATUS
[validated_real] Strategic map top-bar stockpiles and capacity: 32/32 visible top-bar values correct (100%); fixed identity layout food/goods/metal/oil/rare/manpower/gold.
    Evidence files: 4/4; script: scripts/eval_economy.py
    Limit: Map top bar only; the separate resource overview panel has not been captured.
[validated_real] Province Administration table rows: 10 province rows accepted; resource identities behind numeric production stay unidentified and are not guessed.
    Evidence files: 1/1; script: scripts/eval_economy.py
    Limit: Only one real frame; province ownership, victory points and fortification values need a province panel capture.
[validated_real] Stock Market All Offers: 3/3 expected buy offers correct, 3 sell offers read, 5 ambiguous rows rejected.
    Evidence files: 1/1; script: scripts/eval_economy.py
    Limit: One capture and one market state.
[validated_real] Stock Market My Trades: 7 transaction rows and 4/4 spending totals read; traded resource is not guessed.
    Evidence files: 1/1; script: scripts/eval_economy.py
    Limit: One capture.
[validated_real] ARMIES list summaries: Rows parsed 5/5, 11/11, 11/11 with no extras; 201/210 field comparisons correct (95.7%); health 25/27; speed 20/27 with 7 ambiguous values left blank and 0 wrong guesses; IDs, names, locations, statuses and unit fractions 27/27.
    Evidence files: 3/3; script: scripts/eval_military_accuracy.py
    Limit: The ARMIES list has no unit type, level or owner columns, so composition requires an individual Army Information panel.
[partial_real] Strategic map labels, counters and relative positions: Two real map views (zoomed-out and zoomed-in near HOLTON/OLATHE) read 9 and 2 labels and 16 and 7 counters in about 4.6 s per full read; counter-to-province associations above 0.65 were 1/16 and 0/7; duplicates stayed zero on repeat.
    Evidence files: 2/2; script: scripts/eval_geography.py
    Limit: Only two real views and two zoom levels. Pan/zoom stability was checked on synthetic views, not real captures. More regions and zoom levels are needed.
[not_validated_real] Individual Army Information panel: 0 real individual Army Information panels in available real screenshots. Synthetic text layout only (14 fields, 2 unit rows); this is a parser check, not real gameplay proof.
    Evidence files: 0/0; script: scripts/eval_military_accuracy.py; scripts/eval_geography.py
    Limit: Real detail-panel accuracy is unverified until real panels are captured and imported.
[not_validated_real] Construction, research and military production queues: 0 real construction, research or military production queue screenshots.
    Evidence files: 0/0; script: scripts/eval_economy.py
    Limit: Queue parser is tested on synthetic text only, not on real gameplay.
[not_validated_real] Diplomacy and coalition relations: 0 real Diplomacy or Coalition panel screenshots.
    Evidence files: 0/0; script: not available
    Limit: Relations and coalition members must be confirmed manually from the panel.
[not_validated_real] Resource overview panel (production and consumption): 0 real resource overview panel screenshots. Top-bar stockpiles on the strategic map are validated separately.
    Evidence files: 0/0; script: scripts/eval_economy.py
    Limit: Hourly production and consumption factors are not validated on real gameplay.
[not_validated_real] Espionage reports: One real frame (frame-0002.jpg) was classified as unsupported espionage and stored no records.
    Evidence files: 0/0; script: tests/test_live.py replay
    Limit: No espionage parsing accuracy claimed.
[not_validated_real] Battle reports and combat outcomes: 0 real battle report screenshots; combat estimates are synthetic simulations on the local ruleset.
    Evidence files: 0/0; script: scripts/eval_military_accuracy.py
    Limit: Combat outcome accuracy is not validated on real battles.

Individual Army Information panels: 0 real screenshot(s). No individual Army Information panel screenshots in tests/fixtures/real_army_detail/. Synthetic parser checks are not real gameplay proof.
docs/ interface preview screenshots are application images, not real gameplay evidence. They never count as recognition proof.
Synthetic parser and synthetic pan/zoom checks verify code paths only. They are not evidence of real gameplay accuracy.
Real evidence audit. Status is based on existing local files and the dated manifest; no missing evidence is claimed as validated.
```
