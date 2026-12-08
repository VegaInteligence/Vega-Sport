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
- **Lot 3 (ready to commit)**: `award.py` (`vega-award-v3`: `UEL 0.36`, `ROUND_VALUE_NATIONAL_CUP`, `facteur_rivaux`, `back_to_back_bonus`, `prev_won_digest_stale`, `stakes_weighted_share`, `rank_secured`, `stationary_individual_index`), `rounds.py` (`SLOT_ROLES` 9 roles + `season_race_v11` + `edition_prior_scale` + `ko_missed_padding` + `split_role_prior` + `analytic_sd_scale_*` + `z_compat_from_level`), `api.award_race.run_settings` in `225`, Read API `rankings.mjs` dynamic `(c_I, s_I)` reading + tests, and `EVIDENCE.md`.

## Next Action
Run final targeted verification after fixing `test_audit_secondary_refinements.py`, commit Lot 3, push `feat/vega-models-v11-unified`, open PR targeting `main`, link from PR #480, and verify GitHub Actions CI status.
