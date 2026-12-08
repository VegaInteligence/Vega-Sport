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
- **Lot 4 (live SQL/worker wiring)**: Wired `facteur_rivaux` + `max_rivals_reference`, `stakes_weighted_share`, `rank_secured` (zero fictitious December trophies), `back_to_back_bonus` + multi-year `prev_won_digest` invalidation (`due()`), asymmetric `league_translation` + GK Fisher `KEEPER_V0` in `level.py`, `elo_own_pre`/`elo_opp_pre`/`engine_version` in `power.write_match_grades()`, and `level`/`score`/`role`/`engine_version`/`cutoff_at` in `rounds.publish()` / `complete_races()`.

## Next Action
Push Lot 4 to PR #481, verify full PostgreSQL 18 CI green, and author/compile the academic Research Paper PDF (`Vega-Paper-Modeles-Unifies.pdf`) on PR #480.
