# WORKLOG — Unified Vega Models (`feat/vega-models-v11-unified`)

## Goal
Implement the 6 unified Vega scoring & Elo models specified in PR #480 (`docs/calculs/08-modeles-vega/01..06` + `Vega-Modeles-Mathematiques.pdf`) across 4 atomic lots (Lot 0 → Lot 3), verify all DB guardrails, unit suites, and live PostgreSQL E2E tests, push the branch, and open a clean PR targeting `main`.

## Constraints
- Isolated worktree `/home/romai/Perso/Vega/.claude/worktrees/vega-models-impl` (main checkout `/home/romai/Perso/Vega` untouched).
- Strict red-first TDD (`docs/FAILURE_MODES_LOT*.md` -> failing tests -> implementation -> green) and E2E evidence artifact (`docs/audits/2026-12-08/preuves/vega-models-v11/EVIDENCE.md`).
- Strictly obey `backend/AGENTS.md` DB guardrails (`python3 backend/ci/db_guardrails.py`, offline migration `225`, `REVIEWED_SCHEMAS`, `test_deploy_migrations.py`).
- No Linear MCP calls (`linear_linear` points to `Inception_technology1`, not `Vega Inteligence`).
- Do NOT merge PR or deploy to AWS without CI green, Codex review, and explicit user sign-off.

## Progress
- **PR #480 (`docs/fix-modeles-vega-specs`)**: Complete (3rd pass of all 6 specs + 14-page LaTeX math PDF `Vega-Modeles-Mathematiques.pdf` pushed at `178cedbefe`).
- **Lot 0 (`0a84b78efc`)**: Additive migration `225_vega_models_v11_schema.sql` + `League Levels v4.1` hotfix in `power.py` (`is_non_league_competition`, `current_league_means`, `league_seasons_opening`, `is_measured_league`, `is_women`/`gender`). Verified live on PG16.
- **Lot 1 (`0990bb2982`)**: `backend/vega/elo_v2.py` (5 Elo v2 candidates, locked Club↔Nation bridge, League Levels v5 Kalman + `move_evidence_v11`).
- **Lot 2 (`ac82e3225c`)**: `backend/vega/unified_engine.py` + `level.py` (`score-vega-v11`) + `arrival_grades.py` (`match-grade-v2`) + migration registry updates.
- **Lot 3 (`0da1655e99` + PG 18 CI fixes `1eb023d93d` / `39a4aee491`)**: `award.py` (`vega-award-v3`), `rounds.py` (`SLOT_ROLES` 9 roles + `season_race_v11`), `api.award_race.run_settings`, `core.match_ties` sidecar, Read API dynamic `run_settings`, 19/19 checks PG 18 CI green on PR #481.
- **Lot 4 (`0fc14bd873` + PG 18 fixes `85a719d71d`, `ccc5b0e899`)**: Wired `facteur_rivaux` + `max_rivals_reference`, `stakes_weighted_share` (with provider-aware 90/120 min ET duration inference), `rank_secured`, `back_to_back_bonus` + multi-year `prev_won_digest` invalidation (`due()`), asymmetric `league_translation` + GK Fisher `KEEPER_V0` in `level.py`, `elo_own_pre`/`elo_opp_pre`/`engine_version` in `power.write_match_grades()`, and `level`/`score`/`role`/`engine_version`/`cutoff_at` in `rounds.publish()` / `complete_races()`. PG 18 CI run `48023731207`: **19/19 GREEN**.
- **Lot 5 (Quant v12 Upgrades + Complete Live Wiring + Real-Data OOS Study)**:
  - `unified_engine.py`: PAdj defence (`possession_adjusted_defence`), inter-block covariance normalization (`covariance_normalized_blend`), Empirical Bayes GK prior estimator (`estimate_gk_eb_v0`), transfer fixed-effects estimator (`estimate_transfer_psi_tau`).
  - `elo_v2.py`: explicit ternary Davidson match model (`davidson_outcome_probs`), true ternary RPS/log-loss evaluator (`evaluate_elo_predictions_ternary`), Glicko-2 uncertainty update (`elo_glicko_update`).
  - `award.py`: pre-season probabilistic title difficulty (`preseason_title_probabilities`, `probabilistic_title_factor`), `asymmetric_fair_play_score()`, live `mode="stationary_v3"` wiring of `stationary_individual_index()` in `individual()`.
  - `level.py` & `rounds.py`: full 4-block GK evaluation (`60/20/10/10`) in `_value()`, `mix_continuous_matches()` (24m continuous + national-cup guard), live `edition_meta` (`c_E` + KO padding) in `season_race_enriched()`.
  - `backend/tools/evaluate_unified_models.py`: strictly causal OOS empirical evaluation on 1.89M real European appearances (`45,901` OOS matches, `3,277` real transfers, `sha256: 22c1f475fe8839cd`) + read-only RDS CLI mode.

## Next Action
Push Lot 5 to PR #481, verify PG 18 CI 19/19 GREEN, and enrich the monochrome Inception-style Research Paper PDF (`Vega-Paper-Modeles-Unifies.pdf`) on PR #480 with the real-data empirical OOS study, v12 mathematical upgrades, and Eq. (2) bridge fix.
