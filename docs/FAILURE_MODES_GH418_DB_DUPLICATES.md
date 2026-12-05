# Failure Modes — GH #418 / VI-218 (Cross-Provider Duplicate Matches & Same-Provider Mid-Season Team-Key Splits)

- **Issue**: `GH #418` / `VI-218`
- **Branch**: `fix/gh418-db-duplicates-and-team-rotation`
- **Scope**: `backend/vega/panna/identity_cli.py`, `backend/vega/panna/__main__.py`, `backend/vega/panna/reconcile.py`, `backend/vega/store.py`, `docs/IDENTITY_CLI.md`.

## PN-109: Cross-provider exact same-day match duplicates (`m_*` vs `m_v*`)

### Root Cause
In production (`2026-12-05` RDS audit), `6` exact same-day cross-provider duplicate match pairs persisted across `3` editions:
- **MLS (`ed 6`, `2026-12-06`)**: `806003` (`m_v0806003`, Opta) vs `804730` (`m_4K7s6d`, PitchAPI); `806004` (`m_v0806004`) vs `804733` (`m_2BgRDV`); `806005` (`m_v0806005`) vs `804732` (`m_26ndY9`).
- **Liga MX (`ed 40`)**: `804754` (`m_v0804754`, Opta, HT `2–0`) vs `38846` (`m_2gA7Qk`, PitchAPI, alias `m_1krs8S`); `804753` (`m_v0804753`, Opta) vs `38848` (`m_2a3LJr`, PitchAPI, alias `m_3Wcc24`).
- **Liga Profesional (`ed 45`, `2026-12-07`)**: `804736` (`m_v0804736`, Opta) vs `804734` (`m_1AuTUI`, PitchAPI).

Why they happened and stayed invisible:
1. When an Opta fixture was ingested before PitchAPI's row converged to the same date/teams (e.g. playoff scheduling updates or date convergence), `reconcile_matches()` created an Opta-only match row and bound the Opta key. On subsequent syncs, `opta_mid in linked` skipped Pass 1/2/5 completely — even once both providers converged to the exact same `(competition_season_id, home_team_id, away_team_id, match_date)`!
2. Similarly, when PitchAPI's `Store.save_matches()` updated an already-bound PitchAPI-only match whose `match_date` or teams converged onto an existing Opta-only match in the same edition, it wrote the updated match without checking or queuing an `ops.identity_review` collision.
3. Operators had no surgical, allowlisted CLI mode to dry-run and merge ONLY specific audited `<dup_mid>:<canon_mid>` pairs without running a global heuristic sweep across the entire database (`--mode repair-entities`).

### Failure Modes & Edge Cases
1. **Inverted pair order (`<pitchapi>:<opta>`)**: Unless `--allow-same-provider` is passed, `dup_mid` MUST be Opta-only (current `opta` key, no current `pitchapi` key) and `canon_mid` MUST be PitchAPI-only (current `pitchapi` key, no current `opta` key). Passing them backwards MUST fail closed before any write.
2. **Duplicate / cyclic / self pairs**: `dup_mid == canon_mid`, repeated `dup_mid`, or a `dup_mid` also listed as a `canon_mid` MUST fail closed.
3. **Cross-edition, mismatched teams, or score-phase conflicts**: Mismatched `season_id`, mismatched `competition_season_id`, mismatched canonical `(home_team_id, away_team_id)` (after following `merged_into`), conflicting FT/HT/90/ET/penalty scores, or dates beyond proximity bounds (`> 2d` unless identical non-NULL scores `<= 14d` or both unplayed `<= 21d`) MUST fail closed.
4. **Protected matches & FK fact conflicts**: Matches in `core.team_side_corrections`, `core.archive_match_attestations`, `core.match_score_selections`, `open_matchday_restore.IDS`, or carrying conflicting FK table payloads (`_find_fk_table_conflict`) or `agg.round_teams` / `agg.player_match_grades.first_z` conflicts MUST fail closed and surface explicitly in `--dry-run`.
5. **Retained forecasts (`agg.match_forecast_log` / `agg.match_lineup_forecasts`) & cross-session lock safety**:
   - By default (`allow_loser_forecasts=False`), any loser with rows in `agg.match_forecast_log` or `agg.match_lineup_forecasts` MUST fail closed and report exact counts/IDs in `--dry-run`.
   - With explicit `--allow-loser-forecasts`, `calc_conn` MUST transfer loser forecast rows to `canon_mid` (when `canon_mid` has none) or delete redundant duplicate loser forecast rows (when `canon_mid` already has one) **BEFORE** `conn` acquires `FOR UPDATE` on `core.matches` (avoiding cross-session `FOR KEY SHARE` deadlock between `vega_collect` and `vega_calc`!).
6. **Preservation of HT scores, historical aliases, and redirects**: Merging `804754 -> 38846` MUST preserve Opta's `home_score_ht=2, away_score_ht=0`, keep PitchAPI's current key `m_2gA7Qk` AND historical alias `m_1krs8S` (`is_current=false`), rebind Opta's current key onto `38846`, write `core.match_redirects(804754 -> 38846)`, queue dirty scopes, and bump resource versions.
7. **`--dry-run` zero-write & zero-`calc_conn` contract**: `--dry-run` MUST write zero rows, take zero write locks, and never open `_LazyCalcConn` when `calc_conn` is omitted (while still inspecting `agg.*` forecast tables when readable).
8. **Role separation**: MUST work under `vega_collect` (`conn`) + `vega_calc` (`calc_conn`), failing before any core mutation if `calc_conn` lacks `DELETE`/`UPDATE` privilege on `agg.player_match_grades` when `dry_run=False`.
9. **Prevention without spam**: Collision detection on already-bound Opta matches (`reconcile.py`) and updated PitchAPI matches (`store.py`) MUST deduplicate via `record_review` (`ON CONFLICT` on `(entity_type, provider, provider_key)`), NEVER auto-delete rows during live ingest, and only queue unambiguous same-edition `(home, away, ±2d, compatible scores)` collisions.

### Expected Outcomes
- `repair_match_pairs(conn, *, pairs, allow_same_provider=False, allow_loser_forecasts=False, adopt_opta_date=True, calc_conn=None, dry_run=False)` in `identity_cli.py`, exposed via `python -m vega.panna --mode repair-match-pairs --pair <dup>:<canon> [--pair ...] [--allow-same-provider] [--allow-loser-forecasts] [--dry-run]`.
- Prevention hooks in `reconcile.py` (`CROSS_PROVIDER_DUPLICATE_MATCH`) and `store.py` (`CROSS_PROVIDER_DUPLICATE_MATCH`).

---

## PN-110: Same-provider mid-season team-key split (`LR Vicenza` 813 vs `Vicenza` 13539)

### Root Cause
In Serie B Italia (`l_0jy5yE`, 2026/2027), PitchAPI rotated `LR Vicenza`'s club key mid-season on `2026-11-18` from `t_3ve04n` (`team 813`, `LR Vicenza`, carrying `transfermarkt:2655`, `open_matchday:name:Vicenza`, and rounds 1–11 played fixtures) to `t_0oRsTk` (`team 13539`, `Vicenza`, carrying `vega:archive:italie:vicenza calcio` and rounds 12–38 fixtures with R12–15 played). This left `21` teams and `407` matches (`380 + 27` overlapping 1-to-1 fixtures, where rounds 12–14 stayed `postponed` and round 15 `not_started` under `813` while played `finished` under `13539`).

Existing repair tools could not fix this safely:
- `repair_duplicate_entities` refuses to auto-merge two teams holding active `pitchapi` keys.
- `unhijack_team` fails closed whenever `dup_id` holds an active `pitchapi` key and assumes Opta amateur hijacking rather than a same-provider mid-season key rotation with overlapping fixtures.

### Failure Modes & Edge Cases
1. **Invalid / already-merged / distinct-entity teams**: `canon_id == dup_id`, missing/merged teams, missing or identical `provider` keys, mismatched `is_national` or mismatched non-NULL `country_code`, or ANY head-to-head match between `canon_id` and `dup_id` MUST fail closed.
2. **Non-1-to-1 overlapping fixtures**: If the same `(competition_season_id, side, opponent_id)` appears `> 1` times on `canon_id` or `dup_id` in an overlapping edition (e.g. two-legged playoff or split league), fail closed (`AMBIGUOUS_OVERLAPPING_FIXTURES`) rather than guessing.
3. **Conflicting played overlapping fixtures**: If BOTH `m_canon` and `m_dup` in an overlapping `(edition, side, opponent)` slot are played (`finished`/`awarded` or have played facts in `_find_played_fact_mids`), fail closed if scores disagree OR dates differ by `> 2` days OR FK fact tables conflict!
4. **Choosing the surviving fixture in each overlapping slot**:
   - Played (`finished`/`in_play`/`awarded`/`suspended` or played facts) ALWAYS beats unplayed scoreless (`not_started`/`postponed`/`canceled`, no played facts).
   - When BOTH are unplayed scoreless, `promote_dup_key=True` (default) keeps `m_dup` (the live active match key going forward under the rotated team key!) and retires `m_canon` (the abandoned ghost under the old team key); `--keep-canon-key` reverses that preference.
   - Keeper's `core.matches` header (status, date, kickoff, score, round, venue) MUST be preserved when absorbing an unplayed ghost (`rule="team_rotation_ghost"`).
5. **All-or-nothing preflight BEFORE Beat 1**: Preflight EVERY overlapping pair for protected matches, FK conflicts, `agg.round_teams`, `agg.player_match_grades.first_z`, and (unless `allow_loser_forecasts=True`) `agg.match_forecast_log` / `agg.match_lineup_forecasts` **BEFORE Beat 1 commits the team merge** — never leave a half-merged team with unmerged duplicate fixtures!
6. **Provider key rotation preserving historical alias**:
   - Under `promote_dup_key=True`: demote `canon_id`'s current `provider` key (`t_3ve04n`) to `is_current = false` FIRST, then promote `dup_id`'s active `provider` key (`t_0oRsTk`, `is_current = true`) and all non-colliding keys (`vega:archive:...`) onto `canon_id` so `provider_ids_current (008)` holds at every statement boundary and old URLs (`t_3ve04n`) still resolve to `813`!
   - Under `--keep-canon-key`: keep `canon_id`'s current key `is_current = true` and demote `dup_id`'s key to `is_current = false`.
7. **Strict lock order & role separation**:
   - Acquire `vega_v2_panna_sync` session advisory lock across Beat 1 (team repoint + key rotation + `merged_into` + `ops.provider_links` -> `ops.reep_links` + dirty scopes/versions), Beat 2 (overlapping match merges via `_execute_match_merges` + Beat-2 `_drain_fixture_agg_pending`), and Beat 3 (`purge_merged_team_agg` + `agg.team_elo` delete on `calc_conn`).
   - Handle `allow_loser_forecasts=True` via `calc_conn` BEFORE Beat 2's `FOR UPDATE` lock to prevent cross-session deadlocks.
   - Verify `vega_collect` + `vega_calc` role separation end-to-end.
8. **Prevention review-queue guard (`store.py`)**: When `Store.save_matches()` detects that a PitchAPI team key has just been inserted into an edition where another active PitchAPI team already shares `>= 2` identical `(side, opponent_id)` fixture slots with overlapping unplayed/postponed ghosts (or exact core-name match within the same edition), queue a deduplicated `ops.identity_review` row (`reason='SAME_PROVIDER_TEAM_SPLIT'`) so mid-season provider team-key rotations are surfaced immediately for `--mode rotate-team-key`.

### Expected Outcomes
- `rotate_team_key(conn, *, canon_id, dup_id, provider="pitchapi", promote_dup_key=True, canon_name=None, allow_loser_forecasts=False, calc_conn=None, dry_run=False)` in `identity_cli.py`, exposed via `python -m vega.panna --mode rotate-team-key --canon-id <id> --dup-id <id> [--provider pitchapi] [--keep-canon-key] [--canon-name <name>] [--allow-loser-forecasts] [--dry-run]`.
- Serie B Italia post-repair: `20` teams, `380` matches, `38` matches on `813 LR Vicenza`, `t_0oRsTk` current + `t_3ve04n` historical alias on `813`, `13539.merged_into = 813`, zero orphan `agg.*` rows for `13539`.
