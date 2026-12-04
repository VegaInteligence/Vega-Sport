# Failure Modes & Expected Outcomes — Outfield Keeper Pollution & UEFA Qualifying Isolation (GH #379 / VI-199)

Date: 2026-12-04
Scope: `backend/api/src/match-families.mjs`, `backend/api/src/routes/match-details.mjs`, `backend/vega/panna/ingest.py`, `backend/vega/panna/reconcile.py`, `backend/vega/panna/repair_outfield_and_uefa.py`, `backend/vega/level.py`, `backend/vega/power.py`, `backend/vega/forecast.py`.

## Problem 1 — Outfield Players Misclassified as Goalkeepers (Missing 4th Card `Le plus dangereux` on Finished Matches)

### Observed Production Evidence (`2026-12-04` RDS Probe)
- `core.player_match_stats` holds `1,635,617` outfield / non-GK rows polluted with `goals_conceded` (`1,124,035` rows) and/or `xgot_faced = 0.0` & `goals_prevented = 0.0` (`1,176,083` rows), including `297,814` rows with `position_id IS NULL`.
- Example: Pedri on `m_0fuQ35` (`FC Barcelona 2–1 Atlético`, `2026-12-02`) has `position_id = 65` (`lp.position_id = 66`), `xg = 0.06`, `xa = 0.24`, `total_shots = 2`, plus polluted `goals_conceded = 1, xgot_faced = 0.0, goals_prevented = 0.0`.
- Because `match-families.mjs:isKeeper(r)` triggers `PLAYER_LAYOUTS.keeper` whenever any non-`saves` keeper column (`goals_conceded`, `xgot_faced`, `goals_prevented`) is non-NULL, every polluted outfield player is serialized in the goalkeeper layout (omitting `Expected goals (xG)`, `Expected assists (xA)`, `xG + xA`, `Total shots`, `Dribbles`, `Attack`, `Defense`, `Duels`). The frontend `MatchLeaders` strip (`MatchPlayersBoard.jsx`) cannot find any player with `xG + xA`, dropping the 2nd card (`Le plus dangereux`) so only 3 cards appear instead of 4.

### Failure Modes & Edge Cases
1. **FM-1A (API `isKeeper` false positives & `lineup_players.position_id` blind spot)**:
   - Outfield player with known outfield `position_id` (`NOT IN (0, 11)`) carrying polluted `goals_conceded = 1`, `xgot_faced = 0`, `goals_prevented = 0`, `saves = null` -> **MUST** render `outfield` layout (`top_stats`, `attack`, `defense`, `duels`) with `Expected goals (xG)`, `Expected assists (xA)`, `xG + xA`.
   - Outfield substitute with `s.position_id = null` and `lp.position_id = 2` (or `null`) carrying polluted `goals_conceded = 1`, `xgot_faced = 0`, `goals_prevented = 0`, `saves = null` -> **MUST** render `outfield` layout.
   - Starting goalkeeper (`position_id = 11`, from `s.position_id` or `lp.position_id` fallback) with `0` saves and `0` shots faced -> **MUST** render `keeper` layout.
   - Substitute goalkeeper (`position_id = 0`, PitchAPI GK sub code, from `s.position_id` or `lp.position_id` fallback) with `0` saves -> **MUST** render `keeper` layout.
   - Emergency outfield player who went in goal (`position_id = 115`, `saves = 1` or `xgot_faced = 0.42` or `goals_prevented = -0.3`) -> **MUST** render `keeper` layout.
   - Quiet PitchAPI goalkeeper with `position_id = null` who has genuine keeper-only stats (`saves = 0`, `diving_saves = 0`, `high_claims = 0`) -> **MUST** render `keeper` layout.
2. **FM-1B (`load_player_stats` Opta `goalsConceded` leak)**:
   - Opta sends `goalsConceded` (team goals conceded while player was on the pitch) for every outfield player. `load_player_stats` currently writes it verbatim to `core.player_match_stats.goals_conceded`, overwriting NULLs even on PitchAPI matches via `COALESCE`.
   - **Expected**: Non-GK rows (`not is_gk`) MUST write `None` for every column in `OPTA_GK_ZERO_COLS` (`saves`, `saves_inside_box`, `diving_saves`, `high_claims`, `punches`, `sweeper_actions`, `goals_conceded`, `penalties_saved`).
   - **Edge cases**:
     - `position = "Substitute"` with `sub_position = "Goalkeeper"` -> treated as GK (`pos_id = 11`, `is_gk = True`).
     - `position = "Substitute"` with `sub_position = None` where `lp.position_id IN (0, 11)` or `core.players.position_id IN (0, 11)` -> `is_gk = True`.
     - Outfield player with positive keeper action (`saves > 0`, `divingSave > 0`, `totalHighClaim > 0`, `punches > 0`, `savedIbox > 0`, `accurateKeeperSweeper > 0`, `penaltySave > 0`) -> `is_gk = True` (emergency keeper).
3. **FM-1C (`load_xmetrics` `gsaa = 0.0` / `xgot_faced = 0.0` leak)**:
   - Opta `opta_xmetrics_bymatch.parquet` outputs `gsaa = 0.0` and `xgot_faced = 0.0` for all outfield players. `load_xmetrics` currently copies them onto all rows of `core.player_match_stats`.
   - **Expected**: `load_xmetrics` MUST write `goals_prevented` and `xgot_faced` ONLY when the player-match is a goalkeeper (`coalesce(t.position_id, lp.position_id) IN (0, 11)`, OR unknown match position with `core.players.position_id IN (0, 11)` / positive saves, OR `xgot_faced > 0`, OR `goals_prevented <> 0`). On Opta-owned rows where the player is not a GK, stale `0.0` values are self-healed to `NULL`. Outfield `xg`, `npxg`, `xgot`, `xa` continue updating normally.
4. **FM-1D (`level.py` & `power.py` zero-sentinel GK misclassification)**:
   - `level.judge` (line 291) and `power.assign_roles` (line 1485) check `r.get("goals_prevented") is not None`, which misclassifies or drops outfield rows carrying `goals_prevented = 0.0`.
   - **Expected**: Treat `goals_prevented` as GK evidence only when non-zero (`!= 0.0`), or when positive keeper actions (`saves`, `high_claims`, `punches`, `sweeper_actions`) are present.
5. **FM-1E (Chunked Idempotent Production RDS Cleanup)**:
   - Updating 1.6M rows in a single transaction risks WAL spikes, lock contention, and deadlocks on `db.t4g.medium`.
   - **Expected**: `repair_outfield_keeper_pollution` chunks updates by `(season_id, match_id)` batch in ascending PK order, supports `--dry-run`, is strictly idempotent (2nd run updates 0 rows), and NEVER clears real goalkeepers (`position_id IN (0, 11)`, `core.players.position_id IN (0, 11)` with NULL match position, positive keeper actions, non-zero `goals_prevented`/`xgot_faced`, or `core.shots.keeper_id` matches).

## Problem 2 — UEFA Champions League / Europa League / Conference League Qualifying Rounds Polluting Standings & Projections

### Observed Production Evidence (`2026-12-04` RDS Probe)
- `l_0bfbkO` (UCL), `l_38d9HA` (UEL), and `l_2WZ2tt` (UECL) editions `2024`, `2025`, `2026` contain 34–256 Opta-only summer qualifying matches (`July–August`, `match_date < September 1`) stored with `round_id = NULL`.
- Because `core.table_results`, `calculator.STANDINGS_SQL`, `sportscore.py`, and `forecast.py` default `round_id IS NULL` to `stage = 'regular'`:
  - `agg.standings` absorbs 48–152 qualifying clubs into the 36-club table.
  - `api.standings` disqualifies SportScore's valid 36-club official table (`core.standings_official`, `as_of = 2026-11-29`) and falls back to `source = "Vega"`, which `CompetitionStandings.jsx` rejects (`plainLeagueTable` = false -> "Le classement n'est pas encore disponible").
  - `agg.season_projections` simulates 76–165 clubs instead of 36, distorting rankings and match counts (e.g. Fenerbahçe #1, Ferencváros 13 matches).

### Failure Modes & Edge Cases
1. **FM-2A (`reconcile_matches` inserting/updating Opta UEFA qualifying matches with `round_id = NULL`)**:
   - **Expected**: For UEFA club competitions (`UCL` / `l_0bfbkO`, `UEL` / `l_38d9HA`, `Conference_League` / `l_2WZ2tt`), any Opta-only match (`not in pitch_mids`) whose `match_date` falls before September 1 of its `season_id` (`date(season_id, 6, 1) <= match_date < date(season_id, 9, 1)`) MUST be assigned to a `core.rounds` row `(competition_season_id, name='Qualifying', seq=0, stage='qualifying')`.
   - **Edge cases**:
     - September+ matches in UCL/UEL/UECL (league phase / group stage) MUST NOT be tagged `qualifying`.
     - PitchAPI-linked matches MUST NEVER have their `round_id` overwritten to `Qualifying`.
     - Domestic league August matches (e.g. Premier League / Ligue 1 in August) MUST NEVER be tagged `qualifying`.
     - Re-running `reconcile_matches` on an existing unlinked qualifying match with `round_id IS NULL` heals its `round_id` to `Qualifying`.
2. **FM-2B (`forecast.py` qualifying isolation & Conference League 6-match cap)**:
   - `KNOCKOUT` SQL filters `r.stage IS DISTINCT FROM 'regular'` instead of `r.stage NOT IN ('regular', 'qualifying')`.
   - `LEAGUE_PHASE_MATCHES` uses `8` for all UEFA league-phase cups, whereas Conference League (`l_2WZ2tt`) plays `6` league-phase matches per club.
   - **Expected**: `KNOCKOUT` explicitly excludes `stage = 'qualifying'`; `league_state` / `refresh` respect per-cup league-phase match counts (`l_0bfbkO: 8`, `l_38d9HA: 8`, `l_2WZ2tt: 6`), preserving backward compatibility when `phases` is passed as a `set` in unit tests; and `SEASON` excludes `stage = 'qualifying'` so only the 36 league-phase clubs enter `agg.season_projections`.
3. **FM-2C (Idempotent Production RDS UEFA Qualifying Repair)**:
   - **Expected**: `repair_uefa_qualifying_rounds` supports `--dry-run` and `--apply`, assigns Opta-only pre-September matches in UCL/UEL/UECL editions (`2021+`) with `round_id IS NULL` to `core.rounds(name='Qualifying', stage='qualifying')`, recomputes `agg.standings` for affected editions (re-qualifying SportScore's 36-club official table in `api.standings`!), and is idempotent on re-run.
