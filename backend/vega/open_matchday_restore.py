"""Restore the 35 Open Matchday identities from reviewed before and after captures.

A dry run is the default. Applying requires the original capture digests and an explicit
opt-in. This path restores two tables and signals the affected edition reads. It never
derives a parent row from a CSV or rewrites Elo. Run as the schema owner.
"""
import argparse
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
import zlib

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .migrate import owner_url
from .sources.open_matchday_history import RESULTS
from .store import StoreError, connect_local
from .worker import connect


IDS = tuple((*range(8049, 8061), *range(8290, 8302), *range(8534, 8545)))
FOLDERS = {
    332: "ENG_6_national-league-north",
    333: "ENG_6_national-league-south",
    334: "ENG_7_northern-premier-league",
}
MATCHES = "core.matches"
BINDINGS = "core.provider_ids"
ELO = "agg.team_elo"
MATCH_STATS = "core.team_match_stats"
ENRICHMENT_COLUMNS = {"home_score_ht", "away_score_ht", "revision", "updated_at"}
# Relations naming a match created after the reviewed captures: 141, 143, the Fjelstul World Cup Database's pair
# (137_worldcup_database.sql), football-data.co.uk's (140_football_data.sql), the players' run's recorded exclusions
# (155_player_grade_status.sql), the reviewed side corrections (156_team_side_corrections.sql) and International
# Results' scorers (172_international_goals.sql), our probable elevens (176_match_probable_lineups.sql) and the matches
# graded on arrival of their statistics (178_match_grades_on_arrival.sql). Each is still checked for occupancy.
ADDED_DEPENDENCIES = {"core.archive_match_attestations", "ops.archive_removals", "core.worldcup_matches", "core.footballdata_matches",
                      "agg.player_grade_exclusions", "core.team_side_corrections", "core.international_goals",
                      "agg.match_probable_lineups", "agg.match_probable_lineup_players", "agg.match_grade_arrivals",
                      "core.match_score_selections", "ops.family_provenance", "core.match_actions",
                      "core.opta_player_match_extra", "core.opta_player_xmetrics", "core.opta_shot_aggregates",
                      "core.opta_lineup_details", "core.fbref_player_match_stats", "core.fbref_shots",
                      "core.understat_match_stats", "core.understat_player_match_stats", "core.understat_shots",
                      "agg.match_forecast_log", "core.match_redirects", "ops.reep_links",
                      "ops.position_repair_212", "core.match_highlights", "core.match_ties",
                      "agg.match_forecast_terms",
                      "ml_shadow.fixture_schedule_revisions", "ml_shadow.lineup_observations",
                      "ml_shadow.forecast_opportunities", "ml_shadow.match_outcomes",
                      "ml_shadow.forecast_benchmark_odds", "ml_shadow.forecast_benchmark_predictions",
                      "ml_shadow.shot_predictions", "ml_shadow.goalkeeper_match_evidence",
                      "ml_shadow.representation_snapshots", "ml_shadow.live_probability_checkpoints",
                      "ml_shadow.decision_reports"}
# The Fjelstul World Cup Database's own match keys (137_worldcup_database.sql): text keys of core.worldcup_matches, never
# an id of core.matches.
FJELSTUL_MATCH_KEYS = frozenset({"core.worldcup_matches", "core.worldcup_appearances", "core.worldcup_goals",
                                 "core.worldcup_bookings", "core.worldcup_substitutions", "core.worldcup_shootout_kicks"})
REFS = {
    "season_id": ("core.seasons", "season_id", ("id", "label")),
    "competition_season_id_season_id": ("core.competition_seasons", "competition_season_id",
                                       ("id", "season_id", "competition_id", "cup_key", "native_label")),
    "round_id": ("core.rounds", "round_id", ("id", "competition_season_id", "name", "stage")),
    "home_team_id": ("core.teams", "home_team_id", ("id", "country_code", "name", "merged_into")),
    "away_team_id": ("core.teams", "away_team_id", ("id", "country_code", "name", "merged_into")),
    "venue_id": ("core.venues", "venue_id", ("id", "name", "city")),
    "referee_id": ("core.referees", "referee_id", ("id", "name")),
}


# The latest migrations this path was reviewed against: 153 (production on 19 Nov 2026), and 160 with 155, 156 and 157
# before it. 155 adds agg.player_grade_exclusions and 156 core.team_side_corrections, which both name a match
# (ADDED_DEPENDENCIES; FAILURE_MODES.md §38, §39); 157 adds an index and 160 columns, no relation naming a match (§44,
# §46). 161 (VI-39) adds views in api only: no table, so nothing dependencies() reads. 162 (VI-40) adds
# agg.player_team_fit, keyed by season and player: no column naming a match. 163 adds core.league_player_seasons, keyed
# by league, season, player and club (transfermarkt-datasets): no column naming a match. 164 adds functions of the api
# schema only (the archived league seasons' reads): no table; 165 replaces two of them. 166 (#68) replaces the view
# api.match_strengths (four more columns read from core.matches): no table. 167 (#82) adds agg.level_runs and
# agg.player_level, agg.player_level_cells, agg.player_level_positions, keyed by season, player, position and club, and
# two api views: no column naming a match. 168 (§51, §53) adds a column to agg.team_power, the table agg.nation_elo_runs
# keyed by an Elo run (no column of agg.power_runs, whose reviewed row verify_elo compares whole) and redefines
# api.power_clubs: no relation naming a match. 169 (#90) adds a column to agg.player_level and redefines
# api.player_levels: no relation naming a match. 170 (§55) adds two columns to agg.nation_elo_runs (none to
# agg.power_runs) and re-arms two scopes of ops.source_runs: no relation naming a match. 171 (VI-48) adds
# core.home_stakes and core.home_level_scales, settings keyed by kind and key and by scope (no column naming a match,
# a team or an edition), and api functions and a view. 172 (§57) adds core.international_goals, International Results'
# scorers, which names a match (match_id, integer, ON DELETE CASCADE: ADDED_DEPENDENCIES, checked for occupancy like the
# others; none of the 35 restored Open Matchday matches is an International Results match), and the view
# api.international_goals; no column of agg.power_runs. 173 (§58) redefines the function api.nation_list only: no
# table. 174 (§59) adds core.player_suspensions, keyed by player and naming a competition (no column naming a match or a
# team), a column and a kind on ops.transfermarkt_reads and four api views: no relation naming a match. 175 (#105, §60)
# adds agg.award_runs, agg.player_award and agg.player_award_honours, keyed by season, player, team and edition
# (competition_season_id, not a match), and two api views: no column naming a match, none of agg.power_runs. 176 (§61)
# adds agg.match_probable_lineups (match_id, integer, REFERENCES core.matches ON DELETE CASCADE) and
# agg.match_probable_lineup_players (match_id, integer, through its parent's key), our probable elevens of matches not
# started, which name a match (ADDED_DEPENDENCIES, checked for occupancy like the others; the restored Open Matchday
# matches are finished, so none has a row there), two api views and two read grants to vega_calc; no column of
# agg.power_runs. 177 (GH137) redefines four functions only (api.league_history_matches, _next, _scorers, _players): the
# same rows, no table, no column. 178 (§69) adds agg.player_contribution_refs, keyed by award year, role and indicator
# (no column naming a match), and agg.match_grade_arrivals (match_id, integer, REFERENCES core.matches ON DELETE
# CASCADE), the matches graded as soon as their player statistics arrived, which names a match (ADDED_DEPENDENCIES,
# checked for occupancy like the others; it only holds matches kicked off in the last 7 days, so none of the restored
# Open Matchday matches); both reference agg.power_runs (run_id) without a column of it; and an index of core.matches
# (no column). 179 (GH171) creates the extension pg_stat_statements and the view ops.statement_stats over it: no table,
# no column of core, agg or ops, nothing naming a match. 180 (GH137M) creates the function api.matchday_rounds, which
# reads matches and writes nothing: no table, no column. 181 (§79) creates two api views over core, agg and ops
# (api.match_absence_players, api.match_absences) and their read grant: no table, no column, nothing written.
# 182 (GH137A) adds ops.data_changes, ops.data_versions, ops.data_relations, ops.data_sources and ops.data_tracking
# (no match dependency), functions and four triggers on every table the api reads, including core.matches. An applied
# restore marks the tables it writes in ops.data_changes; a read-only dry run creates no marks.
# 183 (GH137R) records additional season marks for the restored matches and events. It adds no match FK or column;
# its receipt tables and the functions reading/writing them are independent of the restore. 184 (GH137R.3) removes what
# 183 added (the season marks' triggers, the receipt tables and their functions) and keeps 182: an applied restore marks
# the tables it writes whole, as after 182; no table, no column, nothing naming a match. 185 (GH278 S1) adds the value
# opta to core.provider: no relation. 186 (GH278 S1) adds core.observation_batches and core.match_score_observations
# (keyed by a source's own match key, text: no column naming a Vega match, so independent of the restored ids) and
# core.match_score_selections (match_id, integer, REFERENCES core.matches ON DELETE CASCADE), the pair another source's
# observation governs, which names a match (ADDED_DEPENDENCIES, checked for occupancy like the others; S1 never selects
# on a parent of Open Matchday, so none of the restored matches has a row there), and functions; no column of
# core.matches or agg.power_runs. 187 (GH278, VI-177) adds the enum values fbref and understat to core.provider: no
# relation. 188 adds native PannaData sync/identity/provenance tables and partitioned per-match facts
# (ops.family_provenance, core.match_actions, core.opta_player_match_extra, core.opta_player_xmetrics,
# core.opta_shot_aggregates, core.opta_lineup_details, core.fbref_player_match_stats, core.fbref_shots,
# core.understat_match_stats, core.understat_player_match_stats, core.understat_shots — all naming match_id integer and
# registered in ADDED_DEPENDENCIES, checked for occupancy like the others; none holds rows for the 35 restored Open
# Matchday matches); no column of core.matches or agg.power_runs. 189 (PERF-API-BDD: #174, #175, #176, #177, #178,
# #180, #184) adds search indexes, rewrites three api views, migrates non-partitioned archive removal triggers to
# FOR EACH STATEMENT, adds ops.version_totals and ops.dirty_editions (no match_id column), ops.refresh_editions(integer[]),
# ops.purge_old_fetch_log(integer), hot-table storage reloptions, and season_id <= 2020 pruning in
# agg.refresh_archive_seasons(); no column of core.matches or agg.power_runs and no new table naming a match.
# 190 (GH #305 / VI-182) adds four indexes (agg.player_grade_editions, ops.provider_links, core.player_market_values)
# and two read-only api views (api.player_replacement_ages, api.player_replacement_values); no table, no column of
# core.matches or agg.power_runs.
# 191 (GH #304 / #179 / #153) adds three partial indexes on core.matches, statement triggers marking non-archive/non-cup
# editions in ops.dirty_editions, two precomputed edition tables (agg.edition_table_form, agg.club_season_directory —
# keyed by (competition_season_id, team_id), no match_id column), four api views (api.season_finished_matches,
# api.dirty_editions, api.edition_table_form, api.club_season_directory) and incremental refresh functions; no column of
# core.matches or agg.power_runs and no new table naming a match.
# 192 (VAGUE2: #160, #162, #164, #169) adds ops.daily_steps, ops.rate_bucket + pacing functions, changes
# ops.ensure_fetch_log_partition lock class to 92006, and adds agg.level_runs.prev_digest + agg.level_cells_digest;
# no column of core.matches or agg.power_runs and no new table naming a match.
# 193_player_merges.sql (GH #309) adds core.players.merged_into (mirroring 094/096 for teams) and filters merged rows
# from player read views while resolving legacy public IDs in api.internal_id; no column of core.matches or
# agg.power_runs and no new table naming a match.
# 194 (§89) adds agg.match_forecast_log (match_id, integer, REFERENCES core.matches ON DELETE CASCADE), the last
# forecast written before a match's kick-off, which names a match (ADDED_DEPENDENCIES, checked for occupancy like the
# others; a row is written only for a match still to play within 14 days, from the day 194 is applied, so none of the
# restored Open Matchday matches has one), and the view api.match_forecast_log; no column of core.matches or
# agg.power_runs.
# 231 (§92) adds agg.match_forecast_terms (match_id, integer, no foreign key: 141's archive_removed_match_id guard
# on it), what a forecast of agg.match_forecasts was published with, which names a match (ADDED_DEPENDENCIES, checked
# for occupancy like the others; a row exists only beside a forecast, of a match still to play, so none of the
# restored Open Matchday matches has one), and the view api.match_forecast_terms; no column of core.matches or
# agg.power_runs.
# 195 (GH #330 / VI-185) adds core.match_redirects (old_match_id, match_id REFERENCES core.matches ON DELETE CASCADE,
# both checked for occupancy in ADDED_DEPENDENCIES), updates api.internal_id('match', ...) for historical keys and
# retired m_v* redirects, and filters merged entities on api.search; no column of core.matches or agg.power_runs.
# 196 (GH #340 / VI-187) adds tx-local GUC caching to ops.reject_removed_archive_reference(), optimizes
# ops.scoped_data_version (preserving pg_partition_tree), sets fillfactor/autovacuum reloptions on bulk-rewritten
# agg.* tables, rewrites hot api views and api.nation_list/api.nation_summary to join core.provider_ids instead of
# api.public_id(), adds composite ranking/Elo indexes, eliminates double scans in api.player_appearances, and adds
# ops.elo_input_watermark()/ops.drain_dirty_editions()/ops.deferred_edition_rollups (FK to competition_seasons ON DELETE CASCADE);
# no column of core.matches or agg.power_runs and no new table naming a match.
# 197 (GH #341 / VI-188) adds nullable opta_player_key text on core.opta_lineup_details (no new index; player index is
# from 195), player-only marker table core.player_native_aliases(player_id REFERENCES core.players ON DELETE RESTRICT —
# no column naming a match), and updates api.internal_id for historical PitchAPI player/team keys; no column of
# core.matches or agg.power_runs.
# 198 (GH #347 / VI-190) adds online ledger ops.reep_links (entity_type, target_provider, target_key, entity_id —
# polymorphic entity_id naming a match when entity_type = 'match', registered in ADDED_DEPENDENCIES and guarded by
# archive_removed_entity_id trigger; PN-55 forbids writing any open_matchday/archive row there, so none of the 35
# restored Open Matchday matches has a row); zero DDL on core.* and no column of core.matches or agg.power_runs.
# 199 (GH #374 / VI-197) adds online covering expression index matches_season_utc_day on core.matches and three
# read-only base-table views (api.home_match_meta, api.home_graded_appearances, api.home_player_names); no new
# table, no column of core.matches or agg.power_runs.
# 200 (GH #376 / VI-198) adds read-only api.match_detail_fixtures view, appends match_public_id & detail_collected
# to api.cup_matches / api.cup_table_rows, and updates api.nation_matches(integer) to mark collected cup matches;
# strictly online views/function, no new table, no column of core.matches or agg.power_runs.
# 201 (GH #374 / VI-197, GH374-5) adds covering indexes on agg.player_season_stats, agg.player_grade_editions,
# agg.player_match_grades, and core.player_match_stats plus five read-only base-table views (api.home_match_dates,
# api.home_window_matches, api.home_team_names, api.home_team_profiles, api.home_weekly_grades); no new table,
# no column of core.matches or agg.power_runs.
# 202 (GH #394 / VI-207, SP-1) adds matches_revision_idx on core.matches(revision DESC) and grants ops.daily_steps
# to vega_calc; no new table, no column of core.matches or agg.power_runs.
# 203 (GH #401 / VI-209, P0-1) adds pure IMMUTABLE function core.opta_position_id() and updates agg.performance_values
# view to apply agg.match_zeros consistently with api.player_appearances; no new table, no column of core.matches or agg.power_runs.
# 204 (GH #402 / VI-210, P0-2) updates read views/functions (api.match_inplay_events, api.home_weight_v2,
# api.club_squad, api.keeper_shot_totals, api.player_shot_profile, api.player_pass_share, api.player_pass_partners,
# api.team_pass_edges, api.team_change_matches); no new table, no column of core.matches or agg.power_runs.
# 205 (GH #125 / VI-66) adds additive Score Vega v10 / Award v2 columns on agg.player_level*, agg.player_award,
# canonical core.competition_prestige(competition_id) table (no match_id column), and appends read columns to
# api.player_levels and api.award_race; no column of core.matches or agg.power_runs.
# 214 (GH #449 / VI-231) adds nullable family text on agg.player_award_honours, appends family to api.award_honours,
# and seeds canonical supercup/open-cups families into core.competition_prestige; no column of core.matches or agg.power_runs.
# 215 adds covering indexes on core.*/agg.*, lean key/metadata api views, and optimizes api.competitions, api.edition_keys,
# api.home_internationals, and api.nation_list; no new table, no column of core.matches or agg.power_runs.
# 216 adds matches_finished_season_kickoff on core.matches, lean api.home_forecast_log view, and partition-pruned
# UTC-day-indexed api.home_internationals; no new table, no column of core.matches or agg.power_runs.
# 217 adds covering indexes on core.lineup_players, core.player_match_stats, agg.player_list_teams, and
# agg.player_list_positions, appends inline public-ID columns to api.match_shots, and adds lean read-only views
# api.match_player_summary and api.club_directory_sides; no new table, no column of core.matches or agg.power_runs.
# 218 adds covering/run indexes on agg.team_power, agg.player_level, agg.player_power, core.player_match_stats,
# core.matches, and core.lineup_players, optimizes api.team_change_matches/player_identities/team_identities/home_graded_appearances,
# adds lean read-only views api.home_leader_matches, api.home_finishing_stats, and api.home_player_played, and tunes
# autovacuum reloptions on agg.player_season_stats/player_grade_editions/player_list_editions; no new table, no column of core.matches or agg.power_runs.
# 219 adds core.highlight_channels (channel registry, no match FK), core.match_highlights (match_id integer REFERENCES
# core.matches ON DELETE CASCADE, registered in ADDED_DEPENDENCIES; only populated for recent finished matches with
# official YouTube highlights, so none of the 35 restored Open Matchday matches has a row), and api.match_highlights;
# no column of core.matches or agg.power_runs.
# 221 adds agg.team_attacking_zones and agg.team_conceded_by_position (keyed by competition_season_id and team_id,
# no match_id column and no FKs on core.*), pure immutable core.tactical_slot(), and SECURITY DEFINER function
# api.match_preview_bundle(integer); no column of core.matches or agg.power_runs.
# 223 rewrites api.match_preview_bundle(integer) as PL/pgSQL with explicit season_id partition pruning (function-only,
# no table or column changes).
# 224 updates league detection inside api.match_preview_bundle(integer) when core.competitions.kind IS NULL (function-only).
# 232 (Phase 0 / PR 3) adds the isolated ml_shadow schema, dedicated roles (vega_ml_writer, vega_ml_inference,
# vega_ml_evaluator), and six shared release/provenance registry tables (model_releases, release_artifacts,
# release_gate_results, input_snapshots, snapshot_sources, release_events — none carries a match_id or edition column),
# and extends ops.archive_match_dependents/ops.archive_edition_dependents to scan ml_shadow; no column of core.matches
# or agg.power_runs.
# 233 (Phase 1 / PR 5) adds append-only ml_shadow.fixture_schedule_revisions (match_id, competition_season_id) and
# ml_shadow.lineup_observations (match_id), both registered in ADDED_DEPENDENCIES and guarded by archive_removed_*
# triggers (zero FKs onto core.*); none holds rows for the 35 restored Open Matchday matches; no column of core.matches
# or agg.power_runs.
# 234 (Phase 1 / PR 6) adds the immutable prospective forecast ledger (forecast_opportunities, forecast_issues,
# forecast_attempts, forecast_opportunity_events) and separately permissioned evaluation/benchmark tables
# (match_outcomes, forecast_benchmark_odds, forecast_benchmark_predictions, forecast_evaluations); the four tables
# carrying match_id are registered in ADDED_DEPENDENCIES and guarded by archive_removed_match_id triggers; none holds
# rows for the 35 restored Open Matchday matches; no column of core.matches or agg.power_runs.
# 235 (Phase 2 / PRs 11-16) adds the Vega-LEM v5.1 isolated ml_shadow sidecar tables (shot_predictions,
# ingestion_exclusions, goalkeeper_match_evidence, goalkeeper_profiles, player_contributions, representation_snapshots,
# similarity_neighbors, live_probability_checkpoints); the four tables carrying match_id or (entity_type, entity_id)
# are registered in ADDED_DEPENDENCIES and guarded by archive_removed_* triggers; none holds rows for the 35 restored
# Open Matchday matches; no column of core.matches or agg.power_runs.
# 236 (Phase 3 / PRs 20-21) adds Vega-TacticRL v3.1 isolated ml_shadow serving & caching tables (decision_reports,
# decision_dimensions, repertoire_profiles); ml_shadow.decision_reports carries match_id, is registered in
# ADDED_DEPENDENCIES, and is guarded by archive_removed_match_id; none holds rows for the 35 restored Open Matchday
# matches; no column of core.matches or agg.power_runs.
# 237 (Phase 3 / PRs 19 & 22) adds Score Vega v12 pure-A0 challenger and scouting evidence tables in ml_shadow
# (player_ability_candidates, scouting_profiles, player_market_context); none carries match_id, competition_season_id,
# or (entity_type, entity_id); no column of core.matches or agg.power_runs.
# A later migration needs its own review here.
REVIEWED_SCHEMAS = ("153_transfer_history_served.sql", "163_league_player_seasons.sql", "164_league_history_reads.sql",
                    "165_league_history_spellings.sql", "166_match_strengths_extra_time.sql", "167_player_level.sql",
                    "168_nation_world_ranking.sql", "169_player_level_measured.sql",
                    "170_nation_elo_national_set.sql", "171_home_importance_v2.sql", "172_international_goals.sql",
                    "173_nation_last_played.sql", "174_absences_suspensions.sql",
                    "175_player_award.sql", "176_match_probable_lineups.sql", "177_league_history_lean_reads.sql",
                    "178_match_grades_on_arrival.sql", "179_statement_statistics.sql", "180_matchday_rounds.sql",
                    "181_match_absences.sql", "182_data_versions.sql", "183_read_receipts.sql",
                    "184_retire_read_receipts.sql", "185_core_provider_opta.sql", "186_match_score_observations.sql",
                    "187_core_providers_fbref_understat.sql", "188_pannadata_native_tables.sql",
                    "189_bdd_optimisations.sql", "190_player_replacement_performance.sql",
                    "191_site_speed_optimisations.sql", "192_worker_optimisations.sql",
                    "193_player_merges.sql", "194_match_forecast_log.sql", "195_zero_duplicate_redirects.sql",
                    "196_perf_bdd_worker_api.sql", "197_phase2_player_ownership_and_redirects.sql",
                    "198_reep_link_ledger.sql", "199_home_read_performance.sql",
                    "200_cup_match_details.sql", "201_home_read_ultra.sql", "202_speed_and_worker_fixes.sql",
                    "203_p0_provider_contract.sql", "204_p0_match_engine_and_sql.sql",
                    "205_score_v10_and_award_v2.sql", "206_phase1_consumers_v10_and_substitutions.sql",
                    "207_phase2_rds_models.sql", "208_codex_p0_phase1_fixes.sql",
                    "209_codex_phase2_wiring.sql", "210_audit_secondary_refinements.sql",
                    "211_standings_playoff_authority.sql",
                    "212_ranking_calibration_and_opta_positions.sql",
                    "213_standings_phases.sql",
                    "214_award_v22_trophy_families.sql",
                    "215_perf_read_api_hotpaths.sql",
                    "216_home_read_timeout_and_freshness.sql",
                    "217_perf_players_and_clubs.sql",
                    "218_perf_home_and_substitutions.sql",
                    "219_match_highlights.sql",
                    "220_physical_walking_read.sql",
                    "221_match_preview_insights.sql",
                    "222_perf_and_role_fixes.sql",
                    "223_match_preview_bundle_perf.sql",
                    "224_match_preview_league_detection.sql",
                    "225_vega_models_v11_schema.sql",
                    "226_club_elo_runs.sql", "231_match_forecast_terms.sql", "232_ml_shadow_registry.sql",
                    "233_ml_shadow_observations.sql", "234_ml_shadow_forecast_ledger.sql",
                    "235_ml_shadow_lem_v51.sql", "236_ml_shadow_tacticrl_v31.sql",
                    "237_ml_shadow_scouting_and_score_v12.sql")


class Refusal(RuntimeError):
    """The reviewed copy and the current state do not agree."""


def require(ok, message):
    if not ok:
        raise Refusal(message)


def sha(data):
    return sha256(data).hexdigest()


def load_capture(path, expected):
    with path.open("rb") as stream:
        raw = stream.read(2_000_001)
    require(len(raw) <= 2_000_000 and sha(raw) == expected, "capture digest or size mismatch")
    decoder = zlib.decompressobj()
    plain = decoder.decompress(raw, 4_000_001)
    require(len(plain) <= 4_000_000 and decoder.eof and not decoder.unused_data, "incomplete capture compression")
    view = json.loads(plain)
    require(view["probe_version"] in ("astra-preimage-v2", "preimage-v3-private-restore") and view["read_only"] == "on", "wrong capture format")
    for gap in view["not_verified"]:
        table = gap.get("table")
        # A private column makes a nonempty observation partial. No column value
        # is required when the predicate was actually evaluated and found zero rows.
        read = view["reads"].get("table." + table, {}) if table else {}
        require(gap["reason"] == "columns_intentionally_omitted" and read.get("count") == 0 and read.get("ok"),
                "incomplete capture dependency: " + str(gap.get("read", table)))
    return view


def rows(capture, key, count=None):
    entry = capture["reads"][key]
    require(entry["ok"] and entry.get("complete") and not entry.get("rls_active"), "incomplete read: " + key)
    raw = entry["rows_json"]
    require(sha("\n".join(raw).encode()) == entry["sha256"] and len(raw) == entry["count"], "corrupt read: " + key)
    require(count is None or len(raw) == count, "unexpected rows in " + key)
    require(not raw or not entry.get("omitted_columns"), "incomplete row in " + key)
    return [json.loads(line) for line in raw]


def plain_rows(capture, key, count=None):
    entry = capture["reads"][key]
    bounds = count is None or entry["count"] == len(entry["rows"]) == count
    require(entry["ok"] and bounds, "incomplete read: " + key)
    return entry["rows"]


def typed(reference):
    return sql.Identifier(*reference.split("."))


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def same_rows(actual, expected):
    return sorted(map(compact, actual)) == sorted(map(compact, expected))


def select_rows(conn, table, where, parameters=()):
    return [r[0] for r in conn.execute(
        sql.SQL("SELECT to_jsonb(t) FROM {} t WHERE {}").format(typed(table), where), parameters
    )]


def inspect_capture(before, after):
    facts = before["witnesses"]
    keys = before["provider_keys"]
    require(facts == after["witnesses"] and [r[0] for r in facts] == list(IDS)
            and keys == after["provider_keys"] and len(set(keys)) == len(keys) == len(IDS), "incident scope mismatch")
    parents = rows(before, "table." + MATCHES, len(IDS))
    bindings = rows(before, "table." + BINDINGS, len(IDS))
    by_id = {r["id"]: r for r in parents}
    key_by_id = {r["entity_id"]: r for r in bindings}
    require(set(by_id) == set(key_by_id) == set(IDS), "duplicate physical row")
    for fact, key in zip(facts, keys, strict=True):
        ident, home, away, day, hs, aws, edition = fact
        m, p = by_id[ident], key_by_id[ident]
        proof = RESULTS.get(key) or {}
        require(proof.get("id_at_incident") == ident and proof.get("score") == [hs, aws], "sporting attestation mismatch")
        require([m[c] for c in ("id", "home_team_id", "away_team_id", "match_date", "home_score",
                               "away_score", "competition_season_id")] == fact
                and m["season_id"] == 2026 and m["source"] == "open_matchday" and m["status"] == "finished"
                and home != away and hs >= 0 and aws >= 0
                and key == f"{FOLDERS[edition]}:2026/2027:{day}|{m['home_team_name']}|{m['away_team_name']}"
                and p["entity_type"] == "match" and p["provider"] == "open_matchday"
                and p["provider_key"] == key and p["is_current"], "source identity mismatch")
    require(not plain_rows(after, "id_and_pair_candidates", 0), "destination collision in signed capture")
    table_keys = {k[6:] for k in before["reads"] if k.startswith("table.")}
    require(table_keys == {k[6:] for k in after["reads"] if k.startswith("table.")}, "different capture dependency inventories")
    for table in table_keys - {MATCHES, BINDINGS, ELO}:
        rows(before, "table." + table, 0)
    for table in table_keys - {ELO}:
        rows(after, "table." + table, 0)
    elo = rows(after, "table." + ELO, 70)
    bits = plain_rows(after, "elo_float_bits", 70)
    run = rows(after, "elo_runs", 1)
    expected_sides = {(mid, team) for mid, home, away, *_ in facts for team in (home, away)}
    require({(r["match_id"], r["team_id"]) for r in elo} == expected_sides
            and all(r["run_id"] == 2097 and r["season_id"] == 2026 for r in elo)
            and run[0]["id"] == 2097 and run[0]["status"] == "published"
            and same_rows(elo, rows(before, "table." + ELO, 70))
            and bits == plain_rows(before, "elo_float_bits", 70)
            and same_rows(run, rows(before, "elo_runs", 1)), "Elo evidence differs across captures")
    return facts, parents, bindings, table_keys, elo, bits, run


def guard_schema(conn, before, after):
    directory = Path(__file__).resolve().parents[1] / "sql"
    known = {p.name: sha(p.read_text().encode()) for p in directory.glob("*.sql")}
    applied = dict(conn.execute("SELECT version, encode(checksum,'hex') FROM ops.schema_migrations"))
    require(applied == {k: h for k, h in known.items() if "vector_optional" not in k or k in applied}, "destination schema mismatch")
    early = {k: h for k, h in known.items() if k <= "133_cohort_max_wait.sql" and ("vector_optional" not in k or k in applied)}
    require(tuple(sorted(applied))[-1] in REVIEWED_SCHEMAS, "unreviewed destination schema version")
    for capture in (before, after):
        require({n: h for n, h, _ in plain_rows(capture, "migrations")} == early, "preimage schema mismatch")


def dependencies(conn):
    attributes = conn.execute("""
        SELECT n.nspname||'.'||c.relname,a.attname,t.typname
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid
          JOIN pg_type t ON t.oid=a.atttypid
        WHERE n.nspname IN ('core','agg','ops','ml_shadow') AND c.relkind IN ('r','p') AND NOT c.relispartition
          AND a.attnum>0 AND NOT a.attisdropped
    """).fetchall()
    queries = {}
    available = {(table,col) for table,col,_ in attributes}

    def predicate(table, expression):
        queries.setdefault(table, set()).add(expression.as_string(conn))

    for table, column, data_type in attributes:
        if column == "match_key" and data_type == "text" and table in FJELSTUL_MATCH_KEYS:
            continue
        if (column in ("match_id", "match_key") or column.endswith("_match_id")
                or (table == "core.archive_match_attestations" and column == "former_id")):
            require(data_type in ("int2", "int4", "int8"), "unreviewed reference type: " + table + "." + column)
            predicate(table, sql.SQL("t.{}=ANY(%s)").format(sql.Identifier(column)))
        for id_col, type_col in (("entity_id","entity_type"), ("resource_id","resource_kind")):
            if column == id_col and (table,type_col) in available:
                require(data_type in ("int2", "int4", "int8"), "unreviewed polymorphic reference: " + table)
                predicate(table, sql.SQL("t.{}=ANY(%s) AND t.{}::text='match'").format(sql.Identifier(column),sql.Identifier(type_col)))
    for table, column in conn.execute("""
        SELECT n.nspname||'.'||c.relname,a.attname
          FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON c.relnamespace=n.oid
          JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=k.conkey[
             array_position(k.confkey,(SELECT attnum FROM pg_attribute WHERE attrelid='core.matches'::regclass AND attname='id'))]
         WHERE k.contype='f' AND k.confrelid='core.matches'::regclass AND NOT c.relispartition
    """):
        predicate(table, sql.SQL("t.{}=ANY(%s)").format(sql.Identifier(column)))
    predicate("ops.archive_removals", sql.SQL("t.id=ANY(%s) AND t.kind='match'"))
    return queries


def guard_references(conn, capture, matches):
    for name, (table, field, cols) in REFS.items():
        actual_ids = {m[field] for m in matches if m[field] is not None}
        saved = rows(capture, "parent.matches_" + name + "_fkey", len(actual_ids))
        require({r["id"] for r in saved} == actual_ids, "missing parent evidence: " + field)
        actual = select_rows(conn, table, sql.SQL("t.id=ANY(%s)"), (list(actual_ids),))
        narrow = lambda records: [{col: r[col] for col in cols} for r in records]
        require(same_rows(narrow(actual), narrow(saved)), "referenced parent drift: " + table)
        if table == "core.teams":
            require(all(t["merged_into"] is None for t in actual), "merged team needs identity review")
    require(all(conn.execute("SELECT 1 FROM core.rounds WHERE id=%s AND competition_season_id=%s",
                              (m["round_id"], m["competition_season_id"])).fetchone()
                for m in matches if m["round_id"] is not None), "round edition mismatch")


def verify_elo(conn, elo, bits, run, captured_after, needed):
    have = select_rows(conn, ELO, sql.SQL("t.match_id=ANY(%s)"), (list(IDS),))
    actual_bits = conn.execute("""
        SELECT match_id,team_id,jsonb_build_object('elo_before',encode(float4send(elo_before),'hex'),
          'elo_after',encode(float4send(elo_after),'hex'),'expected',encode(float4send(expected),'hex'),
          'result',encode(float4send(result),'hex'),'stakes',encode(float4send(stakes),'hex'))
        FROM agg.team_elo WHERE match_id=ANY(%s) ORDER BY match_id,team_id
    """, (list(IDS),)).fetchall()
    original_run = select_rows(conn, "agg.power_runs", sql.SQL("t.id=2097"))
    if (same_rows(elo, have) and bits == [list(r) for r in actual_bits] and same_rows(run, original_run)):
        return {"preserved_elo": 70, "elo_pending_sides": 0, "elo_run": 2097}
    require(same_rows([dict(run[0], status="superseded")], original_run),
            "Elo drift: the original run differs from the reviewed publication")
    published = select_rows(conn, "agg.power_runs", sql.SQL("t.kind='elo' AND t.season_id IS NULL AND t.status='published'"))
    require(len(published) == 1, "Elo drift: expected one later published run")
    later = published[0]
    require(later["id"] > 2097 and later["finished_at"] and later["matches"] and
            datetime.fromisoformat(later["finished_at"]) > datetime.fromisoformat(captured_after),
            "Elo drift: newer publication not established")
    counted, malformed = conn.execute("""
        SELECT count(*),count(*) FILTER (WHERE n<>2 OR NOT same_run)
          FROM (SELECT count(*) AS n,bool_and(run_id=%s) AS same_run FROM agg.team_elo GROUP BY match_id) checks
    """, (later["id"],)).fetchone()
    require(counted == later["matches"] and not malformed, "Elo drift: incomplete later published population")
    if have:
        expected = {(r["match_id"], r["team_id"], r["season_id"]) for r in elo}
        sides = {(r["match_id"], r["team_id"], r["season_id"]) for r in have}
        require(not needed and len(have) == len(expected) and sides == expected,
                "Elo drift: later published sides differ from the restored identities")
        return {"preserved_elo": 70, "elo_pending_sides": 0, "elo_run": later["id"]}
    return {"preserved_elo": 0, "elo_pending_sides": 70, "elo_run": later["id"]}


def guard_sequence(conn):
    last, called = conn.execute("SELECT last_value,is_called FROM core.matches_id_seq").fetchone()
    step, cycle, cache = conn.execute("SELECT seqincrement,seqcycle,seqcache FROM pg_sequence WHERE seqrelid='core.matches_id_seq'::regclass").fetchone()
    max_existing = conn.execute("SELECT max(id) FROM core.matches").fetchone()[0] or 0
    require(step == 1 and not cycle and cache == 1 and last + int(called) > max(max_existing, *IDS), "match identity sequence unsafe")


def current_state(conn, facts, parents, bindings, *, allow_enrichment=False):
    mids = list(IDS)
    keys = [r["provider_key"] for r in bindings]
    existing = select_rows(conn, MATCHES, sql.SQL("t.id=ANY(%s)"), (mids,))
    keyed = select_rows(conn, BINDINGS, sql.SQL(
        "t.entity_type='match' AND (t.entity_id=ANY(%s) OR (t.provider='open_matchday' AND t.provider_key=ANY(%s)))"),
        (mids, keys))
    for mid, home, away, day, _, _, eid in facts:
        duplicate = conn.execute("""
            SELECT id FROM core.matches WHERE match_date=%s AND id<>%s
              AND ((home_team_id=%s AND away_team_id=%s) OR (home_team_id=%s AND away_team_id=%s)) LIMIT 1
        """, (day,mid,home,away,away,home)).fetchone()
        require(duplicate is None, "same-day pair collision at " + str(mid))
    if existing or keyed:
        require(same_rows(keyed, bindings), "physical identity or provider key collision")
        if not same_rows(existing, parents):
            def identity(rows):
                return [{k: v for k, v in row.items() if k not in ENRICHMENT_COLUMNS} for row in rows]

            require(allow_enrichment and same_rows(identity(existing), identity(parents)), "physical identity or provider key collision")
            original = {m["id"]: m for m in parents}
            for row in existing:
                saved = original[row["id"]]
                require(row == saved or (row["revision"] > saved["revision"] and
                        datetime.fromisoformat(row["updated_at"]) >= datetime.fromisoformat(saved["updated_at"])),
                        "physical row changes have no newer enrichment revision")
        return False
    return True


def restore(conn, before, after, apply):
    facts, parents, bindings, captured, elo, bits, run = inspect_capture(before, after)
    with conn.transaction():
        if not apply:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        conn.execute("SET LOCAL statement_timeout='20s'")
        conn.execute("SET LOCAL lock_timeout='3s'")
        if apply:
            require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('vega_v2_migrate',0))").fetchone()[0], "migration busy")
        require(conn.execute("""SELECT pg_has_role(relowner,'USAGE') FROM pg_class
            WHERE oid='core.matches'::regclass""").fetchone()[0], "maintenance requires the match table owner")
        guard_schema(conn, before, after)
        checks = dependencies(conn)
        expected = captured - {MATCHES}
        require(expected <= set(checks) <= expected | ADDED_DEPENDENCIES, "unreviewed destination dependency inventory")
        if apply:
            locked = set(checks) | {v[0] for v in REFS.values()} | {MATCHES, "core.competitions", "agg.power_runs",
                                                                 "ops.resource_versions"}
            conn.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE NOWAIT").format(sql.SQL(", ").join(map(typed, sorted(locked)))))
        guard_references(conn, before, parents)
        needed = current_state(conn, facts, parents, bindings, allow_enrichment=True)
        elo_state = verify_elo(conn, elo, bits, run, after["at"], needed)
        guard_sequence(conn)
        for table, predicates in checks.items():
            if table in (ELO, BINDINGS):
                continue
            where = sql.SQL(" OR ").join(sql.SQL("(") + sql.SQL(p) + sql.SQL(")") for p in sorted(predicates))
            if table == MATCH_STATS and not needed:
                # After restoration the normal writer may enrich only the verified match and its participants.
                where = sql.SQL("({}) AND NOT EXISTS (SELECT 1 FROM core.matches m WHERE m.id=t.match_id "
                                "AND m.season_id=t.season_id AND t.team_id IN (m.home_team_id,m.away_team_id))").format(where)
            occupied = conn.execute(sql.SQL("SELECT 1 FROM {} t WHERE {} LIMIT 1").format(typed(table), where),
                                    tuple(list(IDS) for _ in predicates)).fetchone()
            require(occupied is None, "unexpected dependent row in " + table)
        for table, data in ((MATCHES, parents), (BINDINGS, bindings)):
            columns = {r[0] for r in conn.execute("SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped", (table,))}
            require(all(set(r) == columns for r in data), "incomplete physical row: " + table)
        report = {"would_restore": len(IDS) if needed else 0, "restored": 0, **elo_state, "edition_versions": {}}
        if needed and apply:
            for table, data in ((MATCHES, parents), (BINDINGS, bindings)):
                conn.execute(sql.SQL("INSERT INTO {} SELECT * FROM jsonb_populate_recordset(NULL::{},%s)").format(typed(table), typed(table)),
                             (Jsonb(data),))
            require(not current_state(conn, facts, parents, bindings), "restored identity differs")
            require(verify_elo(conn, elo, bits, run, after["at"], False) == elo_state, "Elo drift during restoration")
            conn.execute("UPDATE core.competition_seasons SET cup_updated_at=now() WHERE id=ANY(%s)", (list(FOLDERS),))
            for edition in sorted(FOLDERS):
                version = conn.execute("""INSERT INTO ops.resource_versions(resource_kind,resource_id) VALUES('competition_season',%s)
                    ON CONFLICT(resource_kind,resource_id) DO UPDATE SET version=ops.resource_versions.version+1,updated_at=now()
                    RETURNING version""", (edition,)).fetchone()[0]
                report["edition_versions"][edition] = version
            report["restored"] = len(IDS)
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--dsn", help="dedicated loopback rehearsal database")
    destination.add_argument("--maintenance", action="store_true", help="use the schema owner configuration of vega.migrate")
    for name in ("preimage", "postimage"):
        parser.add_argument("--" + name, required=True, type=Path)
        parser.add_argument("--" + name + "-sha256", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        dsn = owner_url(os.environ) if args.maintenance else args.dsn
        if args.maintenance:
            require(dsn, "V2_MIGRATION_DATABASE_URL or V2_DB_HOST/NAME/USER/PASSWORD is required")
            connector = connect
        else:
            target = urlsplit(dsn)
            require(target.hostname == "127.0.0.1" and re.fullmatch(r"/vega_v2_open_matchday_restore_[a-z0-9_]+", target.path)
                    and not target.query and not target.fragment, "dedicated loopback copy required")
            connector = connect_local
        before = load_capture(args.preimage, args.preimage_sha256)
        after = load_capture(args.postimage, args.postimage_sha256)
        with connector(dsn) as conn:
            print(json.dumps(restore(conn, before, after, args.apply)))
    except psycopg.errors.LockNotAvailable:
        parser.exit(1, "restoration copy busy\n")
    except (Refusal, StoreError, psycopg.Error, KeyError, ValueError, TypeError, OSError, zlib.error) as error:
        parser.exit(1, f"restoration refused: {error}\n")


if __name__ == "__main__":
    main()
