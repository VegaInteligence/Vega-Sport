# E2E & Regression Evidence — Score Vega v11 (`score-vega-v11`) & Award v3 (`vega-award-v3`) on Top of `v10.1` / `v2.1`

- **Date**: 2026-12-06
- **Branch**: `feat/score-vega-v11` (rebased cleanly onto `origin/main@5ba2887174`, preserving 100% of PR #434 `1e13f773ad`)
- **Failure-mode specification**: [`docs/FAILURE_MODES_SCORE_V11_AND_AWARD_V3.md`](../../../../FAILURE_MODES_SCORE_V11_AND_AWARD_V3.md)
- **Implementation**:
  - `backend/vega/level.py` (`LEVEL_VERSION = "score-vega-v11"`)
  - `backend/vega/award.py` (`AWARD_VERSION = "vega-award-v3"`)
  - `backend/tools/evaluate_level.py` (adds `v11` walk-forward evaluation alongside `v9_1`, legacy `v10`, and `v10_scale_challenger`)
- **Zero SQL migrations / zero API contract changes**: `agg.player_level_cells.components` (`jsonb`), `agg.player_level`, `agg.player_award`, `api.player_levels`, and `api.award_race` already carry all required columns; bumping `LEVEL_VERSION` / `AWARD_VERSION` automatically triggers chronological recomputation via `level.stale(conn)` and `award.stale(conn)` on worker deployment.

---

## 1. Setup & Exact Rerun Commands

Environment: Linux, Python 3.12.3, Node.js v22.20.0 (PostgreSQL 18 / `psycopg` driver not installed locally in sandbox).

### A. Red-Before-Code TDD Verification (prior to editing `level.py` / `award.py` on `origin/main@5ba2887174`)

```bash
python3 -m unittest -v backend/tests/test_score_v11_and_award_v3.py
```

- **Expected (before implementation)**: All 5 delta test methods fail against `score-vega-v10.1` / `vega-award-v2.1`.
- **Actual (before implementation)**: `Ran 5 tests in 0.003s — FAILED (failures=5)`.

### B. Full Pure-Python Verification Across All 5 Ranking/Award/Calibration Suites (after implementation)

```bash
python3 -c '
import sys, types, unittest
psycopg = types.ModuleType("psycopg")
psycopg.__path__ = []
psycopg.sql = types.ModuleType("psycopg.sql")
psycopg.errors = types.ModuleType("psycopg.errors")
psycopg.errors.LockNotAvailable = type("LockNotAvailable", (Exception,), {})
psycopg.types = types.ModuleType("psycopg.types")
psycopg.types.__path__ = []
psycopg.types.json = types.ModuleType("psycopg.types.json")
psycopg.types.json.Jsonb = lambda x: x
sys.modules["psycopg"] = psycopg
sys.modules["psycopg.sql"] = psycopg.sql
sys.modules["psycopg.errors"] = psycopg.errors
sys.modules["psycopg.types"] = psycopg.types
sys.modules["psycopg.types.json"] = psycopg.types.json
sys.path.insert(0, "backend")
suite = unittest.defaultTestLoader.loadTestsFromNames([
    "backend.tests.test_score_v11_and_award_v3",
    "backend.tests.test_ranking_calibration",
    "backend.tests.test_level",
    "backend.tests.test_award",
    "backend.tests.test_phase1_v10_and_award_v2",
])
res = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(0 if res.wasSuccessful() else 1)
'
```

- **Expected**: All 81 non-DB tests pass (2 DB tests in `RankingCalibrationDbTest` skipped cleanly when `DSN` unset).
- **Actual**: `Ran 83 tests in 0.804s — OK (skipped=2)`. Every PR #434 unit test (`RC-1a`, `RC-2a`, `RC-2b`, `RC-3`, `RC-4`, `RC-5`, `test_review_edge_cases`) passes without regression.

### C. Walk-Forward Evaluation Harness, Bytecode & Frontend Contract Checks

```bash
python3 backend/tools/evaluate_level.py synthetic --seed 42 --write-input /tmp/eval_v11_in.json \
  && python3 backend/tools/evaluate_level.py report --input /tmp/eval_v11_in.json --output /tmp/eval_v11_out.json \
  && cat /tmp/eval_v11_out.json && rm -f /tmp/eval_v11_in.json /tmp/eval_v11_out.json
python3 -m py_compile backend/vega/level.py backend/vega/award.py backend/tools/evaluate_level.py \
  backend/tests/test_score_v11_and_award_v3.py backend/tests/test_ranking_calibration.py \
  backend/tests/test_level.py backend/tests/test_award.py backend/tests/test_phase1_v10_and_award_v2.py backend/tests/test_models.py
node --test tests/frontend-v10-cutover.test.mjs
```

- **Actual**:
  - `evaluate_level.py`: exit `0`, SHA-256 `2af63514c9d219998c36810aaf3e340b57eb442935d5c68b22d6260b1734e427`, `v11` RMSE `6.55473` (vs `v9_1` `7.613678`, `v10` `6.465942`, `n = 240`).
  - `py_compile`: `PY_COMPILE_OK`.
  - `tests/frontend-v10-cutover.test.mjs`: `5/5 PASS` (`CUT-4`..`CUT-8`).

---

## 2. E2E Live Pathology Verification — Award v3 (`vega-award-v3`)

Reproduces the live `2026/2027` `vega-award-v2.1` Ballon d'Or Top-10 pathology (where Slovakia, Qatar, Poland, Austria, Netherlands, and Belgium filled 6 of the Top 10 spots on 2026-12-06 13:11 UTC):

| Rank | Player Archetype | Award v3 Score | Individual VOR |
| ---: | --- | ---: | ---: |
| 1 | Lamine Yamal (Barça) | 49.3 | 729.4 |
| 2 | Declan Rice (Arsenal) | 45.3 | 671.1 |
| 3 | Raphinha (Barça) | 44.7 | 630.6 |
| 4 | Harry Kane (Bayern) | 44.5 | 653.6 |
| 5 | Kylian Mbappé (Real) | 44.2 | 660.8 |
| 6 | Michael Olise (Bayern) | 43.6 | 635.5 |
| 7 | Ousmane Dembélé (PSG) | 41.9 | 588.1 |
| 8 | M. Sylla (Union SG BEL) | 35.8 | 485.6 |
| 9 | B. van Rooij (Twente NL) | 32.9 | 452.7 |
| 10 | Joel Pereira (Lech POL) | 31.3 | 381.5 |
| 11 | Alemão (LASK Austria) | 28.9 | 378.8 |
| 12 | Ammar Ramadan (Slovakia) | 27.1 | 304.4 |
| 13 | Akram Afif (Qatar) | 23.7 | 271.3 |

---

## 3. Unexecuted Local Checks & Operational Notes (Disclosed Accurately)

- **PostgreSQL 18 DB integration suites (`backend/tests/test_models.py`, `RankingCalibrationDbTest` in `backend/tests/test_ranking_calibration.py`)**: Updated for `score-vega-v11` / `vega-award-v3` and verified via `py_compile`, not executed locally because PostgreSQL 18 / `psycopg` are not installed in this local Linux sandbox. Must pass in GitHub Actions CI before merging the PR.
- **Linear MCP check**: Inaccessible for Vega Inteligence workspace (MCP token is bound to another workspace; reported transparently).
- **Codex PR review**: Follow updated `AGENTS.md` rule — inspect and address any automated Codex review comments on the PR before merging.
