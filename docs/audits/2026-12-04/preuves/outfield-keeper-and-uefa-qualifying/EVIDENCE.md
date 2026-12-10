# E2E Evidence — Outfield Keeper-Column Pollution & UEFA Qualifying Isolation (GH #379 / VI-199)

Date: 2026-12-04
Branch: `fix/outfield-stats-and-uefa-qualifying`
Failure modes doc: [outfield-keeper-and-uefa-qualifying-failure-modes.md](../../outfield-keeper-and-uefa-qualifying-failure-modes.md)

## Setup & Inputs
- Disposable local PostgreSQL 18.3 databases on `127.0.0.1:55483`:
  - `vega_v2_panna_test` (migrated via `vega.store.migrate` through all SQL migrations including 200)
  - `vega_v2_api_node_test` (migrated & seeded via `backend/api/test/context.mjs` + `seed_match.py`)
- Production read-only audit conducted via ephemeral ECS Fargate task (`vega-v2-diagnose:510`, deregistered) confirming:
  - `1,635,617` polluted outfield rows in `core.player_match_stats` (`goals_conceded` / `0.0 xgot_faced` / `0.0 goals_prevented`), reproducing `m_0fuQ35` (FC Barcelona 2–1 Atlético) Pedri misclassification and missing `Le plus dangereux` 4th card.
  - Opta-only summer qualifying matches (`round_id IS NULL`) in `l_0bfbkO` (UCL `2024`: 34, `2025`: 92, `2026`: 80), `l_38d9HA` (UEL `2024`: 59, `2025`: 82, `2026`: 80), and `l_2WZ2tt` (UECL `2026`: 256) disqualifying SportScore's 36-club official tables (`core.standings_official`, `as_of = 2026-11-29`) and polluting `agg.season_projections`.

## Exact Rerun Commands
```bash
# 1. API unit + live-PG round-trip & layout tests
VEGA_V2_API_NODE_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_api_node_test" \
  node --test --test-concurrency=1 \
  backend/api/test/outfield-keeper-layout.test.mjs \
  backend/api/test/match-families.test.mjs \
  backend/api/test/wave2-api-batching.test.mjs \
  backend/api/test/cup-match-details.test.mjs

# 2. Backend E2E (PostgreSQL 18.3) + pure unit regression tests
PYTHONPATH=backend:backend/tests \
  VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_test" \
  python3 -m unittest backend/tests/test_panna_phase3_outfield_gk_and_uefa_qualifying.py -v

PYTHONPATH=backend python3 -m unittest \
  backend/tests/test_forecast.py \
  backend/tests/test_level.py \
  backend/tests/test_power.py -q

# 3. PannaData ownership regression check
VEGA_V2_PANNADATA_E2E_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_test" \
  PYTHONPATH=backend:backend/tests python3 -m unittest test_panna_tricky_closure_pn89_e2e -q
```

## Expected vs Actual Outcomes
| Suite | Expected | Actual |
| --- | --- | --- |
| Tests-first pre-implementation check | RED on FM-1A, FM-1B/1C, FM-1D, FM-1E, FM-2A/2B/2C | Confirmed RED (3 API failures + 5 Python failures/errors before fix) |
| `outfield-keeper-layout.test.mjs` | 6/6 PASS (polluted outfielder, null-pos outfielder, starter/sub GK, emergency GK, `lp.position_id` precedence, `pos=0` misfiled sub, `NaN`, `sweeper_actions`) | **6/6 PASS** |
| `match-families.test.mjs` + `wave2-api-batching.test.mjs` + `cup-match-details.test.mjs` | All pass including real PitchAPI `m_08LEIz` round-trip | **26/26 PASS** |
| `test_outfield_gk_and_uefa_qualifying.py` | 6/6 PASS (Opta ingest gating, sub line codes `0/1/2/3`, quiet Opta sub GK preservation, emergency GK preservation, self-heal, chunked repair + `agg.player_season_stats` + `models.mark_cohorts`, UEFA qualifying isolation, SportScore re-qualification, `autocommit=False` forecast persistence) | **6/6 PASS** |
| `test_forecast.py` + `test_level.py` + `test_power.py` | 125/125 PASS | **125/125 PASS** |
| `test_panna_tricky_closure_pn89_e2e` | 6/6 PASS | **6/6 PASS** |
| Independent Adversarial Audit (3 rounds) | 0 P0, 0 P1 | **0 P0, 0 P1, 0 P2 — APPROVED** |
