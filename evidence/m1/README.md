# M1 evidence

## Real recording 20261216-105929 (imported 2026-12-16)

The 11 frames of the first real Call of War recording are imported as 11 draft
M1 test cases under `cases/<screen>/`.

- Status: `draft`, `confirmed: false`.
- Every record has `verified: false`.
- Records are the reader output at import time (pre-Phase-0 baseline). They are
  NOT ground truth and scoring skips them.
- Screenshots are byte-identical copies of the original frames. Frame numbers
  and capture times are stored in each `expected.json`.
- Screen folders at import: `province_admin` (1), `strategic_map` (3),
  `unknown` (7); these are the classifier results before Phase 0.

To use these cases for accuracy scoring, a person must open each case, check
every value against the screenshot, correct it, and save it as confirmed ground
truth. Do not mark unverified reader output as confirmed.
