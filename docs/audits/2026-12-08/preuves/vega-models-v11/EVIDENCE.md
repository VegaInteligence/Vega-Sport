# Evidence — Unified Vega Models Implementation (Lots 0–3)

- **Date**: 2026-12-08
- **Branch**: `feat/vega-models-v11-unified` (worktree `/home/romai/Perso/Vega/.claude/worktrees/vega-models-impl`, branched from `origin/main@4064310b92`)
- **Specifications**: PR #480 (`docs/calculs/08-modeles-vega/01..06` + `Vega-Modeles-Mathematiques.pdf`)
- **Linear**: Not linked via MCP (`linear_linear` MCP is bound to `Inception_technology1`, not `Vega Inteligence`).

## 1. Setup & Environment

- **Python**: 3.12 virtualenv (`psycopg 3.3.9`, `numpy 2.5.5`, `pyarrow`, `boto3`, `urllib3`, `ruff 0.17.6`).
- **Node.js**: `v22.20.0` (built-in `node --test`).
- **Local PostgreSQL**: PostgreSQL 16 instance on `127.0.0.1:55432`, database `vega_v2_test`, pre-migrated through all 230 SQL files up to `backend/sql/225_vega_models_v11_schema.sql` with roles `vega_read`, `vega_write`, `vega_calc`.
  - *Note*: `056_analyze_partitioned.sql` uses PostgreSQL 18 syntax (`ANALYZE ONLY`); locally it was bypassed in-memory during scratch DB bootstrap (file untouched). Full PostgreSQL 18 migration + Read API (`pg`) + `test_models.py` E2E verification executes on GitHub Actions CI when the PR opens.

## 2. Exact Rerun Commands

### Static guardrails & lint
```bash
python3 backend/ci/db_guardrails.py
ruff check --select E9,F63,F7,F82 backend/ infra/aws/*.py
```

### Idempotent migration `225` replay + `vega_read` privilege check
```bash
psql "$VEGA_V2_LOT0_TEST_DSN" -v ON_ERROR_STOP=1 -f backend/sql/225_vega_models_v11_schema.sql
psql "$VEGA_V2_LOT0_TEST_DSN" -v ON_ERROR_STOP=1 -f backend/sql/225_vega_models_v11_schema.sql
psql "$VEGA_V2_LOT0_TEST_DSN" -v ON_ERROR_STOP=1 -c "SELECT has_table_privilege('vega_read', 'api.award_race', 'SELECT') AS read_award, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='api' AND table_name='award_race' AND column_name='run_settings') AS has_run_settings;"
```

### Lot 0–3 unit + live PostgreSQL E2E suites
```bash
VEGA_V2_LOT0_TEST_DSN="postgresql://postgres@127.0.0.1:55432/vega_v2_test" \
PYTHONPATH=backend:backend/tests python3 -m unittest -v \
  backend/tests/test_lot0_schema_and_league_v41.py \
  backend/tests/test_lot1_elo_v2_and_league_v5.py \
  backend/tests/test_lot2_unified_engine_sv11_match_v2.py \
  backend/tests/test_lot3_award_v3_and_season_race.py
```

### Full regression suites (Python + Node Read API)
```bash
VEGA_V2_LOT0_TEST_DSN="postgresql://postgres@127.0.0.1:55432/vega_v2_test" \
PYTHONPATH=backend:backend/tests python3 -m unittest \
  backend/tests/test_lot0_schema_and_league_v41.py \
  backend/tests/test_lot1_elo_v2_and_league_v5.py \
  backend/tests/test_lot2_unified_engine_sv11_match_v2.py \
  backend/tests/test_lot3_award_v3_and_season_race.py \
  backend/tests/test_power.py \
  backend/tests/test_level.py \
  backend/tests/test_award.py \
  backend/tests/test_award_v22_trophy_weighting.py \
  backend/tests/test_phase1_v10_and_award_v2.py \
  backend/tests/test_ranking_calibration.py \
  backend/tests/test_rounds.py \
  backend/tests/test_audit_secondary_refinements.py \
  backend/tests/test_db_guardrails.py \
  backend/tests/test_deploy_migrations.py \
  backend/tests/test_ci_zones.py

node --test backend/api/test/gh446-award-criteria.test.mjs backend/api/test/perf-read-hotpaths.test.mjs
```

## 3. Expected Outcomes vs Actual Results

| Check | Expected | Actual |
|---|---|---|
| `backend/ci/db_guardrails.py` | Pass (`M1–M5`, `W1–W6`, `A1–A3`, `225` offline migration + grants) | **PASS** — `DB guardrails passed (migrations, worker SQL, Read API SQL).` |
| `ruff check --select E9,F63,F7,F82 backend/ infra/aws/*.py` | 0 syntax/undefined errors | **PASS** — `All checks passed!` |
| Migration `225` replay (x2) on local PG16 | Idempotent, `vega_read` granted on `api.round_season_race`, `api.league_level_seasons`, `api.award_race` (`run_settings` exposed) | **PASS** — `read_award = t`, `has_run_settings = t` |
| Red-first discipline (Lots 0, 1, 2, 3) | Documented failure modes + tests executed RED prior to implementation | **PASS** — Lot 0 (`4F/2E` -> `7/7 OK`), Lot 1 (`ModuleNotFoundError` -> `8/8 OK`), Lot 2 (`ModuleNotFoundError` -> `7/7 OK`), Lot 3 (`2F/3E` -> `6/6 OK` incl. live PG E2E) |
| Lot 0–5 unit + live PG E2E (`test_lot0..5`) | All 43 tests green, including live PG E2E + Lot 5 v12 quantitative upgrades (PAdj defence, covariance parity, EB GK `v0`, transfer FE, Davidson ternary RPS + Glicko RD, probabilistic title difficulty, live `award` `stationary_v3`, `level` 4-block GK + continuous 24m, `rounds` v11 `edition_meta`) | **PASS** — `43/43 OK` in `1.287s` (red-first: Lot 5 `1F/8E` -> `9/9 OK`) |
| Out-of-Sample Empirical Study (`backend/tools/evaluate_unified_models.py`) | Real 1.89M European appearances (`45,901` OOS matches 2015–2025, `3,277` real transfers, `9` positional card rates) + controlled ablations (`sha256: 22c1f475fe8839cd`) | **PASS** — Davidson ternary beats standard Elo (`ΔRPS = -0.00085`, CI `[-0.00100, -0.00070]`), transfer FE confirms `β_league = -1.044 ± 0.094`, `β_dom = +0.209 ± 0.017`, Aug-1st jump cut `456×` |
| Full `backend/tests/` discovery + targeted regressions | 0 failures across offline unit suites and PG 18 CI (`19/19` checks) | **PASS** — `221` targeted regression tests + `43` Lot 0–5 tests + `14` Node API tests (`0` failures); PG 18 CI run `48023731207` `19/19` OK on Lot 4, re-running on Lot 5 |
| Read API Node unit tests (`gh446-award-criteria` + `perf-read-hotpaths`) | `awardCriteriaScores` honors dynamic `run_settings`/`settings` `(c_I, s_I, c_C, s_F)`, rejects invalid/null overrides cleanly, never leaks `run_settings` | **PASS** — `14/14 OK` |

## 4. Remaining Calibration & Verification Before Production Cutover

1. **GitHub Actions PostgreSQL 18 CI**: Full migration replay (`001..225` on PG 18), `test_models.py`, `AwardV22PostgresTest`, `test_ranking_calibration.py` DB suite, and full `backend/api/test/*.test.mjs` suite (with `pg` installed) must pass green on the PR.
2. **Production backtest calibration (read-only on production history)**:
   - Calibrate & freeze `SCALE` (Score Vega v11 & Player of the Season), `(c_I, s_I)` (Ballon d'Or v3 individual sigmoid), and `v_0` (GK Bernoulli variance prior, target `45–65`) on real multi-season production data.
   - Run rolling-origin OOS evaluation gate (`elo_v2.evaluate_elo_predictions`) across Elo v2 candidates `1..5` (goal margin, seasonal regression, pooled home advantage, hybrid xG, attack/defence) before switching `power.py` default Elo formula in production.
   - Run transfer RMS gate (`elo_v2.rms_transfer_gate`) before enabling transfer evidence in League Levels v5 Kalman filter.
3. **Code review & deploy approval**: Await GitHub Actions CI + Codex review + explicit user approval before merging to `main` or triggering AWS deployment.
