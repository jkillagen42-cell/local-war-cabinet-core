# Development notes — Local War Cabinet

## 2026-12-17: Why the Training Academy did not show measurable improvement

Root cause found by reading the code, not by adding tests:

1. `autonomous._choose_strategy()` compared five **fixed, hard-coded policies**
   (`balanced`, `economy_first`, `defense_first`, `aggressive`, `diplomatic`) in
   private copies of the state. No parameter was updated from experience.
2. `supervisor_assess._run_fresh()` evaluated the same fixed heuristic on every
   unseen seed. Because the heuristic never changes, unseen-seed scores stay near
   the balanced baseline; the supervisor correctly returned `not_yet`.
3. `learning.extract_lessons()` only produced text lessons and `experience_replay()`
   only listed old decisions. Neither influenced the next action.
4. The continuous-learning benchmark therefore showed 1 genuine-improvement verdict
   out of 10 assessments. The cycle was doing exercises, not learning a policy.

## What changed: learned policy from experience (`lwc/policy.py`)

* **Action-value policy:** a linear Q-function over 42 state-action features
  (action kind, scenario focus, affordability, resource pressure, infrastructure
  and fort slots, army balance, attack strength margin, research gap, readiness,
  victory-point protection, diplomacy and coalition availability, turn progress).
* **Experience:** epsilon-greedy self-play episodes in the offline simulator.
  Transitions are stored in `policy_experience` in `academy.db` (capped at 600
  rows per owner/scenario) and replayed for Q-learning updates (`alpha = 0.12`,
  `gamma = 0.92`). `policy_model` keeps versioned weights with one active model
  per owner/scenario; `policy_training_run` records each training session.
* **Learning from experience across sessions:** training warm-starts from the
  active weights, adds new training-seed episodes, replays stored experience and
  only promotes a new version when the fixed held-out validation seed set improves
  by more than 0.05 points.
* **Disjoint seeds:** training `500000+`, validation `600000+`, held-out test
  `800000+`; supervisor baseline stays `700000+` with the fixed balanced policy;
  supervisor unseen evaluation seeds stay `1000000000+`.
* **Supervisor safeguards preserved:** the independent supervisor still uses its
  own balanced baseline, requires two distinct unseen seeds, keeps all blockers
  and challenge checks, and now accepts `strategy="learned"` with the active
  model version recorded in the evaluation details. Practice-only and OCR
  knowledge guards are unchanged.
* **Cycle integration:** `autonomous.run_iteration()` now trains/refines the
  policy for the exercised scenario after assessment, and `_choose_strategy()`
  includes the learned policy as a candidate once an active model exists.
  Config keys: `train_policy`, `policy_generations`, `policy_episodes`,
  `policy_replay_updates`, `policy_validation_episodes`, `policy_turns`.
* **Linux compatibility fix:** Windows-only `ctypes.WinDLL`/`windll` imports in
  `lwc/ui/dropfiles.py` and `lwc/ui/workspace.py` are now guarded; the UI refresh
  handles the no-capture Linux path. Windows behavior is unchanged.

## Measured result (`scripts/learning_benchmark.py`)

13 scenarios, difficulty normal, 12 turns, 4 experience rounds x 3 generations,
5 held-out test seeds per scenario. JSON: `docs/learning_benchmark.json`.

| Metric | Value |
| --- | --- |
| Learned average score | **84.45** |
| Balanced baseline average score | 76.33 |
| Best fixed policy (oracle per scenario) average | 77.83 |
| Scenarios where learned beat balanced | 10 / 13 |
| Scenarios where learned matched or beat the best fixed policy | 10 / 13 |
| Scenarios whose held-out score rose between experience rounds | 8 / 13 |
| Independent supervisor verdicts | 9 `genuinely_improving`, 4 `not_yet`, 0 `declining` |
| Benchmark wall time / local-only | 49 s, temporary data folder, no network |

Example learning curves on held-out seeds (round 1 -> round 4):
resource_management 41.9 -> 53.7, offensive_planning 24.5 -> 57.6,
combat_simulation 79.5 -> 91.4, diplomacy 61.2 -> 65.3,
long_term_strategic_planning 92.4 -> 94.2.

Limitations kept honest: three scenarios stay within ~1 point of the balanced
baseline (research, offensive planning, combat) and resource/offensive/combat
still return `not_yet` under the supervisor's fresh-seed baseline. Training
always uses the offline simulator; learned weights are practice knowledge, not
real-game facts.

## Resume pointers

* Run the benchmark: `python scripts/learning_benchmark.py --output docs/learning_benchmark.json`
* Focused checks: `python tests/test_autonomous.py` (added 7 policy checks)
* Full regression: `python run_tests.py` (run once at milestone end)
* Full-suite result on Linux (2026-12-17): 1628/1661. Every changed module passes
  (`test_training` 232, `test_autonomous` 106, `test_worker` 110, `test_strategy`
  103). The 33 failures are platform checks that need Windows capture/work-area
  APIs or exact Windows Tesseract OCR output; none touch the learning changes.
* Production training worker on Wimblton, Windows sync, campaign isolation,
  checkpoints and recovery were not changed.
