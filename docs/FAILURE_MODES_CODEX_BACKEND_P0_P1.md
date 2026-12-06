# Failure Modes — Codex Review Fixes (Lot B: PRs #405, #406, #412, #413)

This document records the 22 verified failure modes raised by automated Codex review across PRs #405, #406, #412, and #413 before writing tests and fixes.

## PR #405 (P0 Provider Contract)

- **CB-405-1 (`backend/vega/award.py`, `backend/sql/208_codex_p0_phase1_fixes.sql`)**: `panna/catalog.py` ingests CAF Champions League under Opta provider key `"CAF_CL"`, while `OPTA_PRESTIGE` and migration `205` only seeded `"CAF_Champions_League"`. Opta-only CAF CL editions therefore received no canonical prestige weight.
- **CB-405-2 (`backend/vega/panna/ingest.py`)**: `preserve_cols={"position_id", "passes_into_final_third"}` protected PitchAPI rows but also froze stale/zero `passes_into_final_third` values forever on re-ingested Opta-only matches. Must refresh `passes_into_final_third` when the match has no current PitchAPI provider link.
- **CB-405-3 (`backend/sql/208_codex_p0_phase1_fixes.sql`)**: Migration `203` replaced `api.performance_values` (fixing `agg.match_zeros` coverage semantics) without refreshing persisted historical histograms in `agg.performance_distribution`. Migration `208` must rebuild existing editions via `agg.refresh_performance_distribution(ed)`.

## PR #406 (P0 Match Engine & SQL)

- **CB-406-1 (`backend/vega/forecast.py`)**: `league_state()` returns 3-tuples `(home, away, is_neutral)` for neutral fixtures, and `refresh()` checked `all(team in strengths for game in games for team in game)`. In Python `True == 1`, so a neutral flag checked whether club ID `1` was in `strengths`, silently dropping league projections.
- **CB-406-2 & CB-406-4 (`backend/vega/probable.py`)**: `_opta_fallback_spot()` inverted canonical left/right IDs from `panna/catalog.py` (`32` is left-back, `38` is right-back; `51` is left wing-back, `59` is right wing-back) and evaluated `pos in (32, 51)` before `position_side`, stacking Opta defenders (all ingested as coarse `pos=32`) on the right (`y=0.88`). Must align IDs with `panna/catalog.py` and prioritize `opta_side` before falling back to canonical IDs.
- **CB-406-3 (`backend/sql/208_codex_p0_phase1_fixes.sql`)**: `api.club_squad` historical market value subquery did not exclude quarantined Transfermarkt player links (`ops.provider_links.quarantined_at IS NOT NULL`) or non-Transfermarkt/negative valuations as required by migration `160`.
- **CB-406-5 (`backend/vega/calculator.py`)**: `GAME_STATE_GOALS_SQL` set `has_et` when `home_penalty_score IS NOT NULL`, treating direct regulation-to-penalties matches (e.g. Community Shield, EFL Cup, Copa América) as 120-minute extra-time matches. Must test `(m.home_score_et IS NOT NULL OR m.away_score_et IS NOT NULL)`.

## PR #412 (Phase 1.1: Score Vega v10 & Award v2)

- **CB-412-1 (`backend/vega/level.py`, `backend/vega/power.py`)**: `conjugate_volume_score`, `conjugate_conditional_score`, `conjugate_execution_score`, and `COMPONENT_PRIOR_MINUTES` were never wired into the production two-season scoring path (`read_inputs` → `season` → `levels` → `_talents`). Production scoring must pool two-season component sufficient statistics (`agg.player_level_cells.components`) and apply exposure-dependent conjugate shrinkage per component when component stats are present, while remaining backward-compatible when cells are passed without components.
- **CB-412-2 (`backend/tools/evaluate_xg.py`)**: `DB_SHOTS_SQL` queried `s.id`, which does not exist on `core.shots` (PK is `(season_id, match_id, shot_no)`). Must select and order by `s.shot_no`.
- **CB-412-3 (`backend/vega/level.py`)**: `start_shares()` iterated over `started[team]` instead of all players with minutes at each qualifying club (`listed[team] >= 5`), silently excluding 0-start substitute stints from the minutes-weighted average.
- **CB-412-4 (`backend/tools/evaluate_level.py`)**: `_score_models()` split train/test by row midpoint `len(players) // 2` instead of strictly by `season_id`, leaking next-season outcomes from the same transition year into `beta_scale`. Must carry `season_id` through `DB_PANEL_SQL` / `from_db()` / `synthetic()` and evaluate strictly on seasons later than training seasons.
- **CB-412-5 (`backend/vega/level.py`)**: Club cup matches fell back to `comp_elo = own_elo` (`dominance = 0`), distorting `league_c`, `dom_c`, `prematch_ctx`, `league_level`, and `dominance`. Must resolve each club's domestic league Elo from domestic league rows before falling back to `own_elo`.

## PR #413 (Phase 1.2: Consumers v10 & Substitutions)

- **CB-413-1 (`backend/api/src/routes/rankings.mjs`)**: `swap()` fed `v10_own` (Elo-point scale) into `replacePlayer()` multiplied by `model.elo_per_unit`, which `lineup.py` fits on `ownRate(total, minutes)` (v8 contribution-per-90 scale), creating both a scale mismatch and mixed scales when only one player had `v10_own`. Must use `ownRate(total, minutes)` consistently for both players until `lineup.py` itself is refit on `v10_own`.
- **CB-413-2 (`backend/vega/lineup.py`)**: `MATCH_STARTERS` enabled measured goalkeepers at inference while `read()` / `deviations()` / `refresh_usuals()` omitted `measured_gks`, causing training and usual-XI baselines to exclude measured GKs that inference includes. `read()` must load `measured_gks` from `agg.player_level` and pass it to `deviations()`.
- **CB-413-3 (`backend/api/src/routes/profiles.mjs`)**: `/api/players/:id/return` queried `api.return_curves WHERE bucket=$1` without filtering `role_group`, returning duplicate curve points per `match_no` when both `outfield` and `goalkeeper` curves exist.
- **CB-413-4 (`backend/api/src/routes/player-form.mjs`)**: `injury_return` checked `EXISTS (SELECT 1 FROM api.player_returns pr WHERE pr.player_key = w.player_key)` without requiring `pr.absence_source = 'injury'`, flagging suspensions and unverified gaps as injury returns.
- **CB-413-5 (`backend/vega/breakout.py`)**: Legacy fallback in `_SOURCE_CTE` only excluded by `v10_roles(universe, role)`, not by `player_id`. A player whose v10 position (`attacking_midfielder`) differs from his legacy v8 role (`winger`) appears twice in `pool`, causing a unique PK violation `(season_id, player_id)` on `agg.player_breakouts`.
- **CB-413-6 (`backend/api/src/routes/rankings.mjs`)**: `swap()` enabled swaps between two measured goalkeepers without applying `GK_WEIGHT = 0.5`, overstating Elo and points gain by 2× relative to `lineup.py`.
- **CB-413-7 (`backend/vega/returns.py`)**: `ABSENCES` fell back to `absent_since` (provider disappearance date) when `start_date` is null, fabricating an injury onset date. Must require `start_date IS NOT NULL`.
- **CB-413-8 (`backend/vega/returns.py`)**: `current()` bounded `end_pos` and `_club_match_minutes()` at the player's last appearance `since[-1][0]` instead of `today`, freezing `matches_back` and ignoring trailing club matches missed (DNP) after return.
- **CB-413-9 (`backend/vega/team_fit.py`)**: `_POINTS` filtered cards to event-covered matches (`c.match_id IS NULL OR c.events = 'ok'`), but `players_of()` and `rows_of()` kept uncovered match minutes in player, team, and role denominators and the `DISCIPLINE_MINUTES` gate, biasing card rates downward.
