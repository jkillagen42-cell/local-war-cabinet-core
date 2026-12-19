# Guided real-gameplay validation session

Manual navigation only. The app never clicks, scrolls or sends keys.
Synthetic parser checks prove code paths only and are not real gameplay proof.

## Session outline

## 1. Individual Army Information panels [High / required]

- Status: **missing**
- Panel/area: Army Information panel — One friendly army, one confirmed hostile army, and one neutral or unknown army
- Why it matters: Composition, unit levels and health drive combat estimates, threat capability and production decisions. The ARMIES list does not show unit types or levels.
- Existing evidence: 0 real individual Army Information panels; synthetic parser check only.
- Manual steps:
  - Play normally and select an army on the map or in the ARMIES list.
  - Keep the Army Information panel open so the unit table, owner, health, speed, terrain and stats are visible.
  - Capture with Win+Shift+S (or PrtSc) and save the screenshot locally.
  - Import it in Military Intelligence -> Guided Collection -> 'Import Army Information panel(s)'.
  - Check Armies & Memory and correct any ambiguous field by hand.
- Fields to capture: Army name/ID, owning nation and coalition, unit types, quantities and levels, army health and movement speed, terrain and any modifier, combat status and visible stats, destination and arrival time when moving
- Acceptance: All target relation types show collected/partial with fields reviewed by hand; 0 wrong guesses preferred over guessed values.

## 2. Diplomacy and coalition relations [High / required]

- Status: **missing**
- Panel/area: Diplomacy / Coalition panel — All nations visible in the diplomacy list and your coalition members
- Why it matters: Official relations confirm who is protected or hostile, prevent advice against agreement partners, and support threat classification by intent rather than capability.
- Existing evidence: 0 real Diplomacy or Coalition panel screenshots.
- Manual steps:
  - Open the Diplomacy / Coalition panel manually.
  - Show the relation status for each visible nation (war, peace, alliance, right of way, neutral).
  - Open the coalition member list if you are in a coalition and capture it too.
  - Compare with your Campaign Command Center agreements; correct statuses by hand in Command Center -> Corrections.
- Fields to capture: nation or coalition names, official relation status, coalition members, any expiry or pacts shown, right-of-way or shared-map permissions
- Acceptance: Every visible relation and coalition member matches the panel; suspect changes are corrected manually, not assumed.

## 3. Construction, research and military production queues [High / required]

- Status: **missing**
- Panel/area: Construction queue, Research queue, Military production queue — One province with an active build and an active research project
- Why it matters: Queue commitments show what is already being paid for, how long until completion, and whether a new plan competes for the same resources or production time.
- Existing evidence: 0 real construction, research or military production queue screenshots.
- Manual steps:
  - Open a city and its build menu so current construction or unit production is visible with remaining time.
  - Open the Research panel and show the project in progress with its research tree.
  - Capture one screenshot per queue while the text is steady; include timers and progress.
  - Analyse or upload them in Intelligence Center; confirm parsed values in Economic Intelligence -> Missing Info & Corrections.
- Fields to capture: building or unit/project name, level, remaining time, progress percentage, queue order if shown, research project and category
- Acceptance: Construction, research and military production screenshots are read with no guessed rows; timers and names match the screen.

## 4. Strategic map at far, medium and near zoom [Medium / required]

- Status: **partial**
- Panel/area: Strategic map — Your home theater, contested borders, and one pan across a neighbouring region
- Why it matters: Geographic memory needs labels seen together, stable province matching across zoom levels and counters tied to provinces. Only two real views exist today.
- Existing evidence: Two real map views (zoomed-out and zoomed-in near HOLTON/OLATHE) read 9 and 2 labels and 16 and 7 counters in about 4.6 s per full read; counter-to-province associations above 0.65 were 1/16 and 0/7; duplicates stayed zero on repeat. Frames present: 6.
- Manual steps:
  - Open the strategic map and capture the zoomed-out view with the resource top bar visible.
  - Zoom to a medium level where province labels are readable; capture the same region.
  - Zoom in near one contested border and capture a second region; pan once sideways and capture the overlapping labels.
  - Upload the captures to Strategic Map / Intelligence Center and check gaps and uncovered areas.
- Fields to capture: province names (including partial labels), resource top bar, map counters and counts, visible ownership colours/borders, same province labels across zoom and pan
- Acceptance: Same provinces match across far/medium/near views without duplicate rows; positions stay relative; counters keep unknown side until confirmed.

## 5. Province Administration and province panel details [Medium / required]

- Status: **partial**
- Panel/area: Province Administration, Province panel — One owned production city and one border province with fortifications
- Why it matters: Province production, morale and fortifications feed economic sustainability, forecasts and geographic vulnerability planning. Numeric rows without resource labels stay unidentified.
- Existing evidence: 10 province rows accepted; resource identities behind numeric production stay unidentified and are not guessed.
- Manual steps:
  - Open Province Administration and keep the province rows visible.
  - Open one production city's province panel to show production resource names/icons, buildings, fortifications and victory points.
  - Capture both screens separately; keep icons visible beside numbers so resource identities are clear.
  - Upload in Intelligence Center and confirm resource identities and fortifications by hand if needed.
- Fields to capture: province name, owner and morale, production per resource with its label/icon, industrial buildings and levels, infrastructure level, fortification or bunker level, victory points if shown
- Acceptance: Province rows and panel fields match the screen; each production number has a verified resource identity; fortification levels are recorded.

## 6. Resource overview panel (production and consumption) [Medium / required]

- Status: **missing**
- Panel/area: Resource overview / economy overview — All main resources and money/manpower rows
- Why it matters: Hourly production and consumption factors drive shortage forecasts, affordability checks and economic sustainability. The map top bar validates stockpiles only.
- Existing evidence: 0 real resource overview panel screenshots. Top-bar stockpiles on the strategic map are validated separately.
- Manual steps:
  - Open the resource overview or economy details panel manually.
  - Show stockpile, capacity, hourly production and hourly consumption for each resource if listed.
  - Capture one screen with all rows visible; ingest via Intelligence Center / Economic Intelligence.
- Fields to capture: resource name and icon, stockpile, capacity, production per hour, consumption per hour, manpower stockpile/capacity, money or war bonds if shown
- Acceptance: Stockpile, production and consumption rows match the screen with correct resource identities; missing fields stay blank.

## 7. Stock Market All Offers and My Trades [Medium / optional]

- Status: **validated**
- Panel/area: Stock Market — All Offers, Stock Market — My Trades — Current market offers and recent executed trades
- Why it matters: Observed prices and spending show whether a resource shortage can be covered by trade and how much cash has already been spent.
- Existing evidence: 3/3 expected buy offers correct, 3 sell offers read, 5 ambiguous rows rejected. 7 transaction rows and 4/4 spending totals read; traded resource is not guessed.
- Manual steps:
  - Open Stock Market and capture All Offers with resource names and prices visible.
  - Open My Trades and capture executed orders and spending totals.
  - Upload to verify the current layout; check prices and totals in Economic Intelligence -> Corrections if needed.
- Fields to capture: resource name and offer side, price per unit, quantity, sold/bought totals, money spent, fee if shown
- Acceptance: Buy/sell offers and transaction/spending totals match the screen; unknown traded resources stay unidentified.

## 8. Battle report or combat outcome (optional) [Low / optional]

- Status: **missing**
- Panel/area: Newspaper / Battle reports — One battle you fought where you can read the outcome and losses
- Why it matters: Optional: compares combat simulations with real outcomes. Combat estimates are currently validated on the local ruleset only, not on real battles.
- Existing evidence: 0 real battle report screenshots; combat estimates are synthetic simulations on the local ruleset.
- Manual steps:
  - Open the battle report or newspaper entry for one finished battle.
  - Capture the outcome, rounds and losses if shown.
  - Keep your earlier combat estimate and compare it with the real result by hand.
- Fields to capture: attacker and defender, unit types and levels, round count, losses or survivors, winner
- Acceptance: Real outcome recorded by hand beside the earlier estimate; no random combat roll treated as certain.

## Full validation text

```text
GUIDED REAL-GAMEPLAY VALIDATION SESSION (manual navigation only)
Generated: 2026-12-17T06:13:28+00:00 | Required steps outstanding: 6/6 | Completed: 1
Real evidence: 13 image(s); validated real systems 5, partial 1, not validated real 6.

WHAT IS VALIDATED ON REAL GAMEPLAY
[REAL] Strategic map top-bar stockpiles and capacity: 32/32 visible top-bar values correct (100%); fixed identity layout food/goods/metal/oil/rare/manpower/gold.
    Limit: Map top bar only; the separate resource overview panel has not been captured.
[REAL] Province Administration table rows: 10 province rows accepted; resource identities behind numeric production stay unidentified and are not guessed.
    Limit: Only one real frame; province ownership, victory points and fortification values need a province panel capture.
[REAL] Stock Market All Offers: 3/3 expected buy offers correct, 3 sell offers read, 5 ambiguous rows rejected.
    Limit: One capture and one market state.
[REAL] Stock Market My Trades: 7 transaction rows and 4/4 spending totals read; traded resource is not guessed.
    Limit: One capture.
[REAL] ARMIES list summaries: Rows parsed 5/5, 11/11, 11/11 with no extras; 201/210 field comparisons correct (95.7%); health 25/27; speed 20/27 with 7 ambiguous values left blank and 0 wrong guesses; IDs, names, locations, statuses and unit fractions 27/27.
    Limit: The ARMIES list has no unit type, level or owner columns, so composition requires an individual Army Information panel.
[PARTIAL] Strategic map labels, counters and relative positions: Two real map views (zoomed-out and zoomed-in near HOLTON/OLATHE) read 9 and 2 labels and 16 and 7 counters in about 4.6 s per full read; counter-to-province associations above 0.65 were 1/16 and 0/7; duplicates stayed zero on repeat.
    Limit: Only two real views and two zoom levels. Pan/zoom stability was checked on synthetic views, not real captures. More regions and zoom levels are needed.
[NOT VALIDATED] Individual Army Information panel: 0 real individual Army Information panels in available real screenshots. Synthetic text layout only (14 fields, 2 unit rows); this is a parser check, not real gameplay proof.
    Limit: Real detail-panel accuracy is unverified until real panels are captured and imported.
[NOT VALIDATED] Construction, research and military production queues: 0 real construction, research or military production queue screenshots.
    Limit: Queue parser is tested on synthetic text only, not on real gameplay.
[NOT VALIDATED] Diplomacy and coalition relations: 0 real Diplomacy or Coalition panel screenshots.
    Limit: Relations and coalition members must be confirmed manually from the panel.
[NOT VALIDATED] Resource overview panel (production and consumption): 0 real resource overview panel screenshots. Top-bar stockpiles on the strategic map are validated separately.
    Limit: Hourly production and consumption factors are not validated on real gameplay.
[NOT VALIDATED] Espionage reports: One real frame (frame-0002.jpg) was classified as unsupported espionage and stored no records.
    Limit: No espionage parsing accuracy claimed.
[NOT VALIDATED] Battle reports and combat outcomes: 0 real battle report screenshots; combat estimates are synthetic simulations on the local ruleset.
    Limit: Combat outcome accuracy is not validated on real battles.

GUIDED SESSION — DO THESE MANUALLY
1. [High/required] Individual Army Information panels — status: MISSING
   Panel/area: Army Information panel | Area: One friendly army, one confirmed hostile army, and one neutral or unknown army
   Why: Composition, unit levels and health drive combat estimates, threat capability and production decisions. The ARMIES list does not show unit types or levels.
   - Play normally and select an army on the map or in the ARMIES list.
   - Keep the Army Information panel open so the unit table, owner, health, speed, terrain and stats are visible.
   - Capture with Win+Shift+S (or PrtSc) and save the screenshot locally.
   - Import it in Military Intelligence -> Guided Collection -> 'Import Army Information panel(s)'.
   - Check Armies & Memory and correct any ambiguous field by hand.
   Fields to capture: Army name/ID, owning nation and coalition, unit types, quantities and levels, army health and movement speed, terrain and any modifier, combat status and visible stats, destination and arrival time when moving
   Acceptance: All target relation types show collected/partial with fields reviewed by hand; 0 wrong guesses preferred over guessed values.
   Existing evidence: 0 real individual Army Information panels; synthetic parser check only.
2. [High/required] Diplomacy and coalition relations — status: MISSING
   Panel/area: Diplomacy / Coalition panel | Area: All nations visible in the diplomacy list and your coalition members
   Why: Official relations confirm who is protected or hostile, prevent advice against agreement partners, and support threat classification by intent rather than capability.
   - Open the Diplomacy / Coalition panel manually.
   - Show the relation status for each visible nation (war, peace, alliance, right of way, neutral).
   - Open the coalition member list if you are in a coalition and capture it too.
   - Compare with your Campaign Command Center agreements; correct statuses by hand in Command Center -> Corrections.
   Fields to capture: nation or coalition names, official relation status, coalition members, any expiry or pacts shown, right-of-way or shared-map permissions
   Acceptance: Every visible relation and coalition member matches the panel; suspect changes are corrected manually, not assumed.
   Existing evidence: 0 real Diplomacy or Coalition panel screenshots.
3. [High/required] Construction, research and military production queues — status: MISSING
   Panel/area: Construction queue, Research queue, Military production queue | Area: One province with an active build and an active research project
   Why: Queue commitments show what is already being paid for, how long until completion, and whether a new plan competes for the same resources or production time.
   - Open a city and its build menu so current construction or unit production is visible with remaining time.
   - Open the Research panel and show the project in progress with its research tree.
   - Capture one screenshot per queue while the text is steady; include timers and progress.
   - Analyse or upload them in Intelligence Center; confirm parsed values in Economic Intelligence -> Missing Info & Corrections.
   Fields to capture: building or unit/project name, level, remaining time, progress percentage, queue order if shown, research project and category
   Acceptance: Construction, research and military production screenshots are read with no guessed rows; timers and names match the screen.
   Existing evidence: 0 real construction, research or military production queue screenshots.
4. [Medium/required] Strategic map at far, medium and near zoom — status: PARTIAL
   Panel/area: Strategic map | Area: Your home theater, contested borders, and one pan across a neighbouring region
   Why: Geographic memory needs labels seen together, stable province matching across zoom levels and counters tied to provinces. Only two real views exist today.
   - Open the strategic map and capture the zoomed-out view with the resource top bar visible.
   - Zoom to a medium level where province labels are readable; capture the same region.
   - Zoom in near one contested border and capture a second region; pan once sideways and capture the overlapping labels.
   - Upload the captures to Strategic Map / Intelligence Center and check gaps and uncovered areas.
   Fields to capture: province names (including partial labels), resource top bar, map counters and counts, visible ownership colours/borders, same province labels across zoom and pan
   Acceptance: Same provinces match across far/medium/near views without duplicate rows; positions stay relative; counters keep unknown side until confirmed.
   Existing evidence: Two real map views (zoomed-out and zoomed-in near HOLTON/OLATHE) read 9 and 2 labels and 16 and 7 counters in about 4.6 s per full read; counter-to-province associations above 0.65 were 1/16 and 0/7; duplicates stayed zero on repeat. Frames present: 6.
5. [Medium/required] Province Administration and province panel details — status: PARTIAL
   Panel/area: Province Administration, Province panel | Area: One owned production city and one border province with fortifications
   Why: Province production, morale and fortifications feed economic sustainability, forecasts and geographic vulnerability planning. Numeric rows without resource labels stay unidentified.
   - Open Province Administration and keep the province rows visible.
   - Open one production city's province panel to show production resource names/icons, buildings, fortifications and victory points.
   - Capture both screens separately; keep icons visible beside numbers so resource identities are clear.
   - Upload in Intelligence Center and confirm resource identities and fortifications by hand if needed.
   Fields to capture: province name, owner and morale, production per resource with its label/icon, industrial buildings and levels, infrastructure level, fortification or bunker level, victory points if shown
   Acceptance: Province rows and panel fields match the screen; each production number has a verified resource identity; fortification levels are recorded.
   Existing evidence: 10 province rows accepted; resource identities behind numeric production stay unidentified and are not guessed.
6. [Medium/required] Resource overview panel (production and consumption) — status: MISSING
   Panel/area: Resource overview / economy overview | Area: All main resources and money/manpower rows
   Why: Hourly production and consumption factors drive shortage forecasts, affordability checks and economic sustainability. The map top bar validates stockpiles only.
   - Open the resource overview or economy details panel manually.
   - Show stockpile, capacity, hourly production and hourly consumption for each resource if listed.
   - Capture one screen with all rows visible; ingest via Intelligence Center / Economic Intelligence.
   Fields to capture: resource name and icon, stockpile, capacity, production per hour, consumption per hour, manpower stockpile/capacity, money or war bonds if shown
   Acceptance: Stockpile, production and consumption rows match the screen with correct resource identities; missing fields stay blank.
   Existing evidence: 0 real resource overview panel screenshots. Top-bar stockpiles on the strategic map are validated separately.
7. [Medium/optional] Stock Market All Offers and My Trades — status: VALIDATED
   Panel/area: Stock Market — All Offers, Stock Market — My Trades | Area: Current market offers and recent executed trades
   Why: Observed prices and spending show whether a resource shortage can be covered by trade and how much cash has already been spent.
   - Open Stock Market and capture All Offers with resource names and prices visible.
   - Open My Trades and capture executed orders and spending totals.
   - Upload to verify the current layout; check prices and totals in Economic Intelligence -> Corrections if needed.
   Fields to capture: resource name and offer side, price per unit, quantity, sold/bought totals, money spent, fee if shown
   Acceptance: Buy/sell offers and transaction/spending totals match the screen; unknown traded resources stay unidentified.
   Existing evidence: 3/3 expected buy offers correct, 3 sell offers read, 5 ambiguous rows rejected. 7 transaction rows and 4/4 spending totals read; traded resource is not guessed.
8. [Low/optional] Battle report or combat outcome (optional) — status: MISSING
   Panel/area: Newspaper / Battle reports | Area: One battle you fought where you can read the outcome and losses
   Why: Optional: compares combat simulations with real outcomes. Combat estimates are currently validated on the local ruleset only, not on real battles.
   - Open the battle report or newspaper entry for one finished battle.
   - Capture the outcome, rounds and losses if shown.
   - Keep your earlier combat estimate and compare it with the real result by hand.
   Fields to capture: attacker and defender, unit types and levels, round count, losses or survivors, winner
   Acceptance: Real outcome recorded by hand beside the earlier estimate; no random combat roll treated as certain.
   Existing evidence: 0 real battle report screenshots; combat estimates are synthetic simulations on the local ruleset.

HOW TO IMPORT CAPTURES
- Open each game panel manually. The app never navigates or clicks the game.
- Capture with Win+Shift+S or PrtSc and save the PNG/JPG locally.
- For individual Army Information panels use Military Intelligence -> Guided Collection -> 'Import Army Information panel(s)'.
- For economy, map, province and market screens use Intelligence Center -> Analyse / Upload screenshot, then review provisional rows.
- Correct any wrong value by hand in the matching correction screen; evidence is preserved.

Synthetic parser and synthetic pan/zoom checks verify code paths only. They are not evidence of real gameplay accuracy.
Real evidence audit. Status is based on existing local files and the dated manifest; no missing evidence is claimed as validated.
```
