# WORKLOG — Lot 6: Live Production Wiring of Immediate Proven Model Gains (`feat/wire-immediate-model-gains`)

## Goal
Wire the three immediate, RDS-validated quantitative upgrades live by default in production (`level.py`, `award.py`, `elo_v2.py`, `power.py`), verify all 19 GitHub Actions PG 18 CI jobs green, merge to `main`, and deploy live to AWS.

## Constraints
- Isolated worktree `/home/romai/Perso/Vega/.claude/worktrees/model-gains-v1` (main checkout untouched).
- Preserve all backwards-compatibility invariants (fixed `SCORE_ANCHOR=0.0` invariance to weak-league additions, strict men-only reference isolation in Award v3, single-league synthetic DB anchor in `test_models.py`).
- Zero AWS infra/cost changes in this PR (infra/RDS/WAF left untouched per 2–3 day billing observation window).

## Key Decisions & Evidence
- **Global Davidson `nu = 0.68` (`elo_v2.DAVIDSON_DEFAULT_NU` + `fit_davidson_nu`)**: calibrated via read-only RDS walk-forward MLE on 121,324 club matches 2021–2026 (warmup 2021–2022 MLE = `0.6947`, OOS 2023–2026 optimal = `0.6682`, `n_oos = 86,616`): improves OOS Log-Loss `-0.00308` (`1.02284 -> 1.01976`), RPS `-0.00045` (`0.21564 -> 0.21519`), Brier `-0.00204` (`0.61328 -> 0.61124`), and draw calibration (`24.20%` pred vs `23.84%` obs; European Top-5 Log-Loss `-0.00744`).
- **Live inter-block covariance normalization (`level.py`)**: estimates Ledoit-Wolf shrunk 5×5 role correlation matrices `R_r` in `measure()` -> persisted in `refs["block_corr"]` (`pack`/`unpack`) -> applied in `levels()` via `unified_engine.covariance_normalized_blend(z, p_r, R_r) * ||p_r||_2` before position centering and GK spread matching. Eliminates measured `+16.3%` WM / `+12.7%` AM variance inflation while preserving pure weak-league invariance in `levels()`.
- **Award v3 defaults (`award.py` + `power.py`)**:
  - `individual()` defaults to `mode="stationary_v3"` (wired in `power.py:2313`), returning both `"level"` and `"individual"` with men-only reference denominators and GK shot-volume dampening.
  - `combine()` uses `asymmetric_fair_play_score()` (clean upside capped `<= 0.58`, full sigmoid penalty on cards, neutral `0.50` when uncovered).
  - `honours_of()` uses `probabilistic_title_factor()` with per-league cached Davidson simulations (`nu=0.68`) across multi-league runs while preserving single-league synthetic DB anchoring.
- Updated `level.SETTINGS` (`covariance_normalization: True`) and `award.settings()` (`individual_mode`, `fair_play_mode`, `league_factor_mode`, `davidson_nu`) so `stale()` automatically refreshes published seasons on the next `DailyTask` pass.

## Progress
- Red-first tests written (`backend/tests/test_lot6_immediate_model_gains.py`), verified RED, then implemented and verified GREEN (217 local model/ranking tests passing).

## Next Action
Commit, push, open PR, validate all 19 CI jobs GREEN (including PG 18 DB shards), merge to `main`, and deploy to AWS via `deploy.yml`.
