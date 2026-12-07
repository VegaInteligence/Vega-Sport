# Verification Evidence — Power Ranking Next (`power-ranking-v9`, `score-vega-v12`, `vega-award-v4`)

Date: 2026-12-07
Branch: `feat/power-ranking-v9-v12` (branched from `feat/score-vega-v11@d8691049b7`)
Failure Modes Specification: `docs/FAILURE_MODES_POWER_RANKING_V9_V12_V4.md`

---

## 1. Setup & Reproducible Rerun Commands

```bash
# Python virtualenv with backend/requirements.txt (psycopg[binary], numpy, pyarrow, boto3)
PYTHONPATH=backend python -m unittest -v backend/tests/test_power_v9_level_v12_award_v4.py

# Full non-DB ranking, level, award, and forecast regression suite
PYTHONPATH=backend python -m unittest \
  backend/tests/test_power.py \
  backend/tests/test_power_v9_level_v12_award_v4.py \
  backend/tests/test_level.py \
  backend/tests/test_award.py \
  backend/tests/test_award_v22_trophy_weighting.py \
  backend/tests/test_phase1_v10_and_award_v2.py \
  backend/tests/test_ranking_calibration.py \
  backend/tests/test_score_v11_and_award_v3.py \
  backend/tests/test_forecast.py \
  backend/tests/test_models.py \
  backend/tests/test_award_year_2020_order.py

# Syntax compilation check
python -m py_compile backend/vega/power.py backend/vega/level.py backend/vega/award.py backend/tests/test_power_v9_level_v12_award_v4.py

# Frontend cutover compatibility check
node --test tests/frontend-v10-cutover.test.mjs
```

---

## 2. Strict TDD Red-Before-Code Capture

Executed BEFORE modifying `power.py`, `level.py`, or `award.py`:

```text
Ran 9 tests in 0.008s
FAILED (failures=8, errors=1)
- test_pr9_1_hybrid_result_margin_xg_is_symmetric_zero_sum_and_discriminates_luck: FAIL ('power-ranking-v8' != 'power-ranking-v9')
- test_pr9_2_inter_season_regression_prevents_stale_multi_year_inflation: ERROR (AttributeError: SEASON_REGRESSION)
- test_pr9_3_club_attack_defence_form_and_30d_trend: FAIL (missing club_attack_defence_form)
- test_pr9_4_domestic_cups_never_leak_into_league_rankings: FAIL (missing is_non_league_competition)
- test_v12_1_regularized_team_xg_impact_lifts_elite_positional_defenders: FAIL ('score-vega-v11' != 'score-vega-v12')
- test_v12_2_match_quality_weighting_and_current_season_availability_confidence: FAIL (missing match_quality_weight)
- test_v12_3_creation_block_decorrelates_assists_via_assist_execution: FAIL ('assists' unexpectedly found)
- test_aw4_1_in_progress_league_honours_use_monte_carlo_projections: FAIL ('vega-award-v3' != 'vega-award-v4')
- test_aw4_2_asymmetric_bounded_fair_play_prevents_clean_card_leapfrogging: FAIL (0.697 not < 0.56)
```

---

## 3. Post-Implementation Verification Results (GREEN)

1. **`test_power_v9_level_v12_award_v4.py`**: **9 / 9 PASS** (`0.048s`).
2. **Full Python ranking & forecast suite** (`test_power`, `test_power_v9_level_v12_award_v4`, `test_level`, `test_award`, `test_award_v22_trophy_weighting`, `test_phase1_v10_and_award_v2`, `test_ranking_calibration`, `test_score_v11_and_award_v3`, `test_forecast`, `test_models`, `test_award_year_2020_order`):
   - **202 / 202 executed tests PASS** (`288` discovered, `86` skipped because no local PostgreSQL 18 DSN is mounted in this workspace — those 86 PG18 integration tests execute automatically in GitHub Actions `Suites (python-1..3)` and `Suites (api-1..2)`).
   - **0 failures, 0 errors**.
3. **`py_compile`**: **PASS** (exit 0).
4. **`node --test tests/frontend-v10-cutover.test.mjs`**: **5 / 5 PASS** (`185.75ms`).

---

## 4. Quantitative Synthetic Backtest Deltas

1. **Club Power Ranking (`v8` pure W/D/L vs `v9` Hybrid Result + Margin + xG + Inter-Season Regression)** — 12-club 3-season synthetic league with summer mean-reverting strength shocks and Poisson-xG scoring:
   - Out-of-sample 2025 Brier score: `0.15645` (`v8`) -> **`0.15579` (`v9`)** (`-0.00065`, `+0.42%` improvement).
   - Correlation with latent true club strength (`2025`): `r = 0.8764` (`v8`) -> **`r = 0.9304` (`v9`)** (**`+0.0541`**).
   - Strictly zero-sum per match (`delta_home + delta_away == 0.0`) and discrete `agg.team_elo.result` preserved (`wins + draws + losses == matches`).
2. **Score Vega v12 (`score-vega-v12`)**:
   - Regularized Elo-adjusted `team_xg_impact` lifts elite positional centre-backs (`+0.35`+ SD in defence talent over neutral peers with identical raw tackles/clearances), while heavily shrinking 180-minute cameos (`prior = 1800 min`).
   - Availability-gated prior carryover (`availability_prev_weight(667) = 0.278` vs `availability_prev_weight(1800) = 0.500`) ensures durable `1,800`-min regulars strictly outrank `667`-min injured players at identical per-90 rates.
   - Creation block replaces double-counted `assists` with orthogonal `assist_execution = assists - xa` (`EXECUTION_ALPHA_XA = 6.0`).
   - `evaluate_level.py` deterministic walk-forward harness: passes with identical schema & deterministic SHA-256.
3. **Ballon d'Or v4 (`vega-award-v4`)**:
   - In-progress December (`progress = 0.40`) collective honours driven by `agg.season_projection_places`: true title favorite (`65%` title odds) earns `0.239` vs temporary 2nd-place outsider (`2%` title / `10%` 4th odds) dropping from `0.080` (`v3`) -> **`0.021` (`v4`)** (`-74%` false early-season credit).
   - Fair Play asymmetric bounds: clean `+1.5 SD` drops from `0.697` (`v3`) -> **`0.551` (`v4`)** (subtle tie-breaker, max `0.58`), while red-card indiscipline `-3.0 SD` drops to **`0.193` (`v4`)** (real disciplinary accountability).

---

## 5. Honest Disclosure of Unexecuted Local Checks

- **PostgreSQL 18 integration tests** (`86` skipped tests in `test_models.py`, `test_award_year_2020_order.py`, `test_ranking_calibration.py`, and `backend/api/test/rankings.test.mjs`) require a local PG18 instance not present in this sandbox; they will be verified directly on the GitHub Actions CI run of the opened PR.
- **Linear MCP coordination**: the configured Linear MCP server token belongs to another workspace (`Inception_technology1`), not `Vega Inteligence (VI)`; coordination on `repo:vega-sport` could not be performed automatically and is explicitly disclosed.
