# PannaData Native Ingestion (`backend/vega/panna`) — Failure Modes & Test Contracts

Every behavior below is specified before its tests and implementation (GitHub #278 / Linear VI-177).
Architecture: native multi-provider ingestion directly into `core.*` and `ops.*`, streaming Parquet files from `peteowen1/pannadata` inside an ephemeral ECS Fargate task (`vega-v2-panna-sync`, scheduled every 24h via EventBridge). No Parquet files are persisted on S3 or RDS; no `json`/`jsonb` columns are introduced in `core`, `agg`, or `ops`.

---

## 1. Schema, Migrations & Privileges (`187`, `188`)

| ID | Failure mode / Edge case | Expected outcome |
| --- | --- | --- |
| PN-01 | Enum values `'fbref'` and `'understat'` used in the same transaction they are added | Separate migration `187_core_providers_fbref_understat.sql` (`-- vega:online`) commits `ALTER TYPE core.provider ADD VALUE IF NOT EXISTS` before `188_pannadata_native_tables.sql` (`-- vega:online`). |
| PN-02 | Migration takes a blocking lock on `core.matches`, `core.teams`, `core.players`, or `ops.family_state` during live collection | `187` and `188` perform zero DDL on existing tables; all new tables are additive (`-- vega:online`). |
| PN-03 | Raw JSON/JSONB columns introduced in `core`, `agg`, or `ops` | Zero columns of type `json` or `jsonb` across all new tables; strictly typed columns only (Opta native `qualifiers` text preserved as `text`). |
| PN-04 | Season partitions missing for new `core.*` partitioned tables (existing seasons or newly created seasons) | All new match-level tables (`core.match_actions`, `core.opta_player_match_extra`, `core.opta_player_xmetrics`, `core.opta_shot_aggregates`, `core.opta_lineup_details`, `core.fbref_player_match_stats`, `core.fbref_shots`, `core.understat_match_stats`, `core.understat_player_match_stats`, `core.understat_shots`) are `PARTITION BY LIST (season_id)`. Migration `188` creates partitions for existing seasons >= 2021 and `archive`; `core.ensure_season_partitions(season)` automatically creates partitions for any future season. |
| PN-05 | Role isolation broken (`vega_collect`, `vega_calc`, `vega_read`) | `vega_collect` can read/write all new `core.*` and `ops.*` tables; `vega_calc` can read all new `core.*` tables and cannot write them; `vega_read` cannot access any `core.*` or `ops.*` table directly. |

---

## 2. Provider Priority Guards (Opta > PitchAPI in `backend/vega/store.py`)

| ID | Failure mode / Edge case | Expected outcome |
| --- | --- | --- |
| PN-06 | PitchAPI `Store.save_matches` updates a match already governed by Opta (`ops.family_provenance(mid, 'summary') = 'opta'` or `core.matches.source = 'opta'`) | Opta-governed non-NULL cells (`status`, `match_date`, `kickoff_at`, `home_team_id`, `away_team_id`, `home_score`, `away_score`, `home_score_ht`, `away_score_ht`, `home_score_et`, `away_score_et`, `home_penalty_score`, `away_penalty_score`, `venue_id`, `referee_id`, `attendance`, `source`) are NOT overwritten by PitchAPI. NULL cells may still be filled by PitchAPI. |
| PN-07 | PitchAPI `Store.save_family` writes a family (`shots`, `events`, `lineups`, `team_stats`, `player_stats`, `advanced`, `advanced_players`) already owned by Opta in `ops.family_provenance` | PitchAPI does NOT delete or overwrite Opta's rows in `core.*`, still acknowledges its `ops.fetch_jobs` lease cleanly (preventing infinite retries), and returns `changed = False`. |
| PN-08 | PitchAPI `Store.save_family` writes a family Opta does NOT own (e.g. `momentum`, `heatmaps`, `network`, `h2h`, `player_halves`) on an Opta-governed match | PitchAPI writes the family normally, updates `core.match_coverage` and `ops.family_state`, and marks `ops.dirty_scopes`. |
| PN-09 | PitchAPI `Store.entity` updates a team or player that already has a current `'opta'` key in `core.provider_ids` | Opta's canonical `name` is preserved on `core.teams` / `core.players`; PitchAPI's differing name is recorded in `core.entity_names` with `kind = 'source_spelling'`, `source = 'pitchapi'`. Missing metadata (e.g. `crest_asset_id`, `photo_asset_id`, `country_code`) is still filled when NULL. |
| PN-10 | PitchAPI discovers a brand-new club that Opta already created earlier (Opta-only team with no PitchAPI key yet) | If a single unambiguous Opta-only team matches (normalized name + country + national flag, corroborated if multiple), PitchAPI links its `provider_key` to the existing Vega `team_id` instead of creating a duplicate row. |

---

## 3. Multi-Provider Entity Reconciliation (Competitions, Clubs, Matches, Players)

| ID | Failure mode / Edge case | Expected outcome |
| --- | --- | --- |
| PN-11 | Competition already exists from PitchAPI (e.g. `Ligue_1` ↔ Ligue 1, `EPL` ↔ Premier League, `UCL` ↔ Champions League) | Resolved deterministically via curated competition mapping + country/name match; `'opta'` key added in `core.provider_ids` pointing to the existing Vega `competition_id`. Unknown Opta competition is created cleanly in `core.competitions` with `kind`, `country_code`, `tier`, `calendar_year`. |
| PN-12 | Club exists in PitchAPI under a different spelling (e.g. `"Paris Saint-Germain"` vs `"PSG"`, `"Bayern Munich"` vs `"FC Bayern München"`) | Linked via structural schedule evidence (shared matches within ±1 day with matching scores & opponents) OR normalized name/alias + country + match/lineup corroboration. Single Vega `team_id`, `'opta'` key added, Opta canonical name promoted, former PitchAPI name preserved in `core.entity_names(kind='source_spelling')`. |
| PN-13 | Truly new Opta-only club (absent from PitchAPI) | Created automatically in `core.teams` with `provider = 'opta'`, usable immediately by `core.matches`, `core.team_seasons`, and `api.public_id('team', id)` (`t_v...`). |
| PN-14 | Ambiguous club (e.g. men's vs women's team, B team, or two same-name clubs in same country with no corroborating match/lineup proof) | Parked in `ops.identity_review(status='pending')` with `candidate_entity_ids` and `reason`; **zero duplicate created**, **zero wrong link written**. When later marked `status='linked'` with `resolved_entity_id` (or `'created'`), the next sync applies the decision automatically and clears the pending item. |
| PN-15 | Self-match corruption (home and away Opta keys resolving to the same Vega `team_id`) | Explicitly refused and quarantined into `ops.identity_review`; never written to `core.matches`. |
| PN-16 | Existing PitchAPI match covered by Opta (same resolved `(home_team_id, away_team_id)` within ±1 day, or swapped on neutral venue with identical scores) | Linked via `core.provider_ids('match', 'opta', opta_match_id, vega_match_id)`. Opta updates score / half-time score / status / venue / referee / attendance, sets `core.matches.source = 'opta'`, records `ops.family_provenance(mid, 'summary', 'opta')`, bumps `revision`, and queues `ops.dirty_scopes`. |
| PN-17 | Opta-only match (club or competition absent from PitchAPI) | Created in `core.matches` (`source = 'opta'`), `core.match_coverage`, `core.team_seasons`, and linked in `core.provider_ids`. |
| PN-18 | Existing PitchAPI player matched from Opta lineups/stats/bios | Matched deterministically on matched `(match_id, team_id)` via shirt number + normalized name (or starter/minutes + surname/initial), or globally via strict `(normalized_name, birth_date)` from `opta_players.parquet`. Single Vega `player_id`, Opta `birth_date`/`country_code`/`height_cm` enrich `core.players`. Ambiguous homonyms go to `ops.identity_review`, never mis-linked. |
| PN-19 | Truly new Opta-only player | Created in `core.players` with `name`, `birth_date`, `country_code`, `height_cm` from `opta_players.parquet`, linked in `core.provider_ids('player', 'opta', ...)`. |

---

## 4. Full A + B + C + D Ingestion, Windowing, Idempotency & Resumability

| ID | Failure mode / Edge case | Expected outcome |
| --- | --- | --- |
| PN-20 | Season window boundary (`< 2021/22` historical rows vs `>= 2021/22` eligible rows) | Rows strictly before Vega season `2021/2022` (`season_id < 2021`, or undated qualifiers/friendlies before `2021-01-01`) are skipped; `2021/2022` through current season are ingested completely. Calendar-year leagues (`2021` -> `2021/2022`) and tournament exceptions (`Euro 2020` in 2021 -> `2020/2021` excluded; `AFCON 2021` in 2022 -> `2021/2022` included) follow `vega.seasons.sporting_season`. |
| PN-21 | Opta fixture & detail completeness (A + B + C) | `opta_fixtures`, `opta_players`, `squads`, `opta_lineups`, `opta_events`, `opta_shot_events`, `opta_shots`, `opta_player_stats` (all 293 columns -> `core.player_match_stats` + `core.player_match_advanced` + `core.opta_player_match_extra` + aggregated `core.team_match_stats`), `opta_xmetrics_bymatch` (+ `xg`/`npxg`/`xgot`/`xa`/`goals_prevented`/`xgot_faced` pushed into `core.player_match_stats`), and `events_<competition>.parquet` (`core.match_actions` with all 17 columns & preserved order via `ordinal`) load cleanly without data loss. |
| PN-22 | Arrow integer columns stored as `double` (known upstream quirk in `events_EPL.parquet` and `events_Scottish_Premiership.parquet`, or `NaN` in float columns) | Exact integral floats (`12.0`) convert cleanly to `smallint`/`integer`/`bigint`; `NaN`/`±Inf` become SQL `NULL` (never stored as `NaN` in PostgreSQL); non-integral values in integer fields are rejected cleanly with a clear error code. |
| PN-23 | Frozen historical sources FBref & Understat (D, 2021 → April 2026) | Matched to existing Vega `(match_id, team_id, player_id)` via date + teams + player names; written into `core.fbref_*` and `core.understat_*` without overwriting Opta core facts; marked `status = 'ok'` in `ops.panna_sync_state` so daily runs skip them automatically. |
| PN-24 | Idempotent replay of the exact same release assets | Running sync twice against unchanged assets (`asset_updated_at` / `asset_sha256` unchanged) skips every completed asset (`0` rows written, `0` revision bumps); even forcing `--force` re-ingestion produces identical table state with zero duplicate rows. |
| PN-25 | Mid-run interruption / crash recovery | `ops.panna_sync_state` commits per-asset and per-batch progress (`checkpoint`). Re-running after an interruption resumes from the next uncompleted asset / checkpoint without duplicating already-committed data. |
| PN-26 | Corrupted / truncated Parquet or missing required column | Asset fails with `status = 'error'` and structured `error_code` in `ops.panna_sync_state`, transaction rolls back cleanly leaving prior committed data intact, and other independent assets continue or stop cleanly per policy. |

---

## 5. ECS Fargate Task, Daily 24h Schedule & Infra Safety

| ID | Failure mode / Edge case | Expected outcome |
| --- | --- | --- |
| PN-27 | Parquet persistence on AWS | `PannaSyncTask` uses ECS ephemeral storage (`20 GiB`, deleted on task stop), removes each temp Parquet immediately after processing, and writes zero objects to S3. |
| PN-28 | Network & database access | `PannaSyncTask` runs in the existing private VPC subnets with `WorkerSG` (`5432` to RDS, `443` outbound to GitHub) and uses the existing `vega_collect` credentials (`/vega/v2/collect-database-url`). |
| PN-29 | 24h automation without Mac dependency | `PannaDailySchedule` (`AWS::Events::Rule`, `vega-v2-panna-daily`, `cron(0 16 * * ? *)`) triggers `PannaSyncTask` in `vega-v2` cluster via a dedicated `PannaScheduleRole` (`ecs:RunTask` scoped to `PannaSyncTask`, `iam:PassRole` scoped to `ExecutionRole`/`TaskRole`). Controlled by parameter `PannaScheduleState` (`DISABLED` by default until backfill is verified, then `ENABLED`). |
| PN-30 | Existing CloudFormation / Deploy / Cost Caps / Image Identity invariants | `backend/Dockerfile` includes `pyarrow` cleanly, `infra/aws/worker.yaml` passes `cfn-lint` and `test_cost_caps.py` (log retention, scoped roles), and `deploy-roles.yaml` grants every action CloudFormation needs for `vega-v2-worker`. |
| PN-31 | Duplicate snake_case column mapping in `opta_player_stats.parquet` (e.g. `totalCrossNocorner` → `total_cross_nocorner`) | `load_player_stats` deduplicates target columns (`seen_sn`) so `COPY` / `INSERT` into `core.opta_player_match_extra` never fails with PostgreSQL `DuplicateColumn`. |
| PN-32 | Production RDS `idle_in_transaction_session_timeout` during external fixture matching (`fbref`/`understat`) | `_match_external_fixtures` pre-indexes team name keys once outside any transaction (sub-second matching) and opens a short `conn.transaction()` only for the bulk `unnest` write; `sync.py` guards `conn.closed` in error/cleanup handlers. |
| PN-33 | CLI `--mode status` crashes with `TypeError: Object of type Decimal is not JSON serializable` on PostgreSQL `sum(bigint)` | `--mode status` casts aggregated sums to `int` and uses `default=str` in `json.dumps`. |
| PN-34 | Arbitration of quarantined `ops.identity_review` cup clubs (Hugo's rule: Top-10 Euro U21/reserve → create; D1–D3 & continental → link active unused country-compatible PitchAPI candidate else create; D4+ amateur → ignore permanently) | `resolve_pending_team_reviews` + `--mode resolve-reviews` resolves all pending team reviews cleanly, never cross-links wrong-country or women-vs-men candidates, and `reconcile_teams` permanently skips `status='ignored'` keys on future syncs. |
| PN-35 | Permanent enforcement of Hugo's lower-division / youth / WSL / cross-confederation policy on **all future daily syncs** inside `reconcile_teams` | On every future sync: (1) Top-10 European U21/reserve clubs exclude senior candidates and auto-create cleanly; (2) domestic-cup-only clubs with no D1–D3 league/continental appearances and no `tier <= 3` candidate are automatically recorded as `status='ignored'` (never created in `core.teams` and never left `pending`); (3) women's-only (`WSL`, etc.) and non-European continental clubs never cross-link to men's or European namesakes; (4) ambiguous clubs with a unique active PitchAPI `tier <= 3` candidate auto-link to it. |
