"""The deployment's migrations from production's schema (docs/calculs/09-audit-2026-11/FAILURE_MODES.md §48, 48j–48l,
written before these tests).

Production since 20 Nov 2026, 01:49 UTC: main bfab25d4ef, `migrations applied=1 total=160` (154 applied). Its files are
those of this tree up to 154 (the merged tree only adds 155, 156, 157, 159 and 160). On a disposable local
PostgreSQL (VEGA_V2_DEPLOY_TEST_DSN, database vega_v2_deploy_test): the real `python -m vega.migrate` of a copy of this
backend holding the files up to 154 only, rows of what 159 and 160 read written then, then the real `python -m
vega.migrate` of this tree, twice. The reads after it under vega_read.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from prerequisites import required  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_DEPLOY_TEST_DSN")
ADDED = ["155_player_grade_status.sql", "156_team_side_corrections.sql", "157_parse_failures_lookup.sql",
         "159_standings_rank_conflicts.sql", "160_reads_keep_omitted_observations.sql",
         # VI-39 (20 Nov 2026): the reads of the players page's « Remplaçant » and « En forme ».
         "161_player_replacements_and_form.sql",
         # VI-40: what each player brings to his team, for « Remplaçant ».
         "162_player_team_fit.sql",
         # The five big leagues' player seasons of 2012/13 to 2020/21 (transfermarkt-datasets).
         "163_league_player_seasons.sql",
         # The archived seasons of the five big leagues on the competition page: reads only.
         "164_league_history_reads.sql",
         # The same reads with each side's archived spelling (European editions' clubs matched by name).
         "165_league_history_spellings.sql",
         # #68: a match's extra-time and shoot-out scores beside its two strengths (view only).
         "166_match_strengths_extra_time.sql",
         # #82: Score Vega v9, the players' level beside the ranking (new tables and two reads).
         "167_player_level.sql",
         # #70 / VI-49 (§51): the nations' world ranking and the national Elo's run settings.
         "168_nation_world_ranking.sql",
         # #90 (§54): Score Vega v9.1, the keeper without goals prevented is flagged on his level row.
         "169_player_level_measured.sql",
         # §55: the national teams an Elo run read (agg.nation_elo_runs), the marking and the identity pass re-armed.
         "170_nation_elo_national_set.sql",
         # VI-48 (#69): the home's importance v2, its settings and its two windows (api functions, two settings tables).
         "171_home_importance_v2.sql",
         # §57: the scorers of the national matches from International Results (core.international_goals, one read).
         "172_international_goals.sql",
         # §58: a nation's last match is a played one (api.nation_list redefined).
         "173_nation_last_played.sql",
         # §59 (VI-15): the players' suspensions (core.player_suspensions), the daily focus of the reader's queue, a club's absences.
         "174_absences_suspensions.sql",
         # #105 (§60): the Ballon d'Or race on the Score Vega v9.1 beside the v8 race (three tables, two reads).
         "175_player_award.sql",
         # §61: our probable elevens before the provider's line-ups (two tables, two reads; display only).
         "176_match_probable_lineups.sql",
         # GH137: /api/league-history's four reads made lighter (four functions redefined, the same rows; no table).
         "177_league_history_lean_reads.sql",
         # §69 (#236): a match graded as soon as its statistics arrive (the runs' contribution references, the arrivals).
         "178_match_grades_on_arrival.sql",
         # GH171 (#171): the statements' statistics of the base (the extension pg_stat_statements, ops.statement_stats).
         "179_statement_statistics.sql",
         # GH137M (#137): /api/matchdays read from the editions asked (a function, api.matchday_rounds; no table).
         "180_matchday_rounds.sql",
         # §79 (#252): a match's absent players on its day, for the card kept after the kick-off (two views; no table).
         "181_match_absences.sql",
         # GH137A (#137): the writers' data versions (five ops tables, functions, four triggers per table the api reads).
         "182_data_versions.sql",
         # GH137R (#137): scoped markers and content receipts prepared by the worker.
         "183_read_receipts.sql",
         # GH137R.3 (#137, #158): the receipts retired (183's triggers, tables and functions removed; 182 kept).
         "184_retire_read_receipts.sql",
         # GH278 S1 (#278): the provider value opta, alone in its file.
         "185_core_provider_opta.sql",
         # GH278 S1: score observations, their batches and the selected pair; three functions, no column of core.matches.
         "186_match_score_observations.sql",
         # GH278 native: fbref and understat providers for frozen historical PannaData sources.
         "187_core_providers_fbref_understat.sql",
         # GH278 native: strictly typed PannaData A+B+C+D tables, sync state, identity review, family provenance.
         "188_pannadata_native_tables.sql",
         # PERF-API-BDD (#174, #175, #176, #177, #178, #180, #184): search indexes, view joins, stmt archive guards,
         # O(1) version_totals counter, incremental refresh_editions, hot-table reloptions, fetch_log retention, archive pruning.
         "189_bdd_optimisations.sql",
         # GH #305 / VI-182: targeted replacement indexes and set-based age/value filter views (additive, -- vega:online).
         "190_player_replacement_performance.sql",
         # GH #304 / #179 / #153: partial match indexes, dirty-edition match triggers, precomputed edition_table_form
         # and club_season_directory tables/views, and lean season_finished_matches view.
         "191_site_speed_optimisations.sql",
         # VAGUE2 (#160, #162, #164, #169): ops.daily_steps, ops.rate_bucket + slot functions, lock class 92006
         # on ensure_fetch_log_partition, and agg.level_runs.prev_digest + agg.level_cells_digest.
         "192_worker_optimisations.sql",
         # GH #309 (PN-37/PN-40): core.players.merged_into pointer (mirroring 094/096 for core.teams) and player views.
         "193_player_merges.sql",
         # §89: the forecasts kept once published (agg.match_forecast_log and its read; no other table changes).
         "194_match_forecast_log.sql",
         # GH #330 / VI-185 (PN-47/PN-48): core.match_redirects, historical PitchAPI match keys in api.internal_id,
         # and merged_into filtering on api.search's core.entity_names branch.
         "195_zero_duplicate_redirects.sql",
         # GH #340 / VI-187 (PERF-BDD/WRK): tx-local GUC cache on archive removal guard, agg autovacuum/fillfactor,
         # provider_ids joins in hot views & nation_summary, composite ranking/Elo indexes, single-pass player_appearances, worker helpers.
         "196_perf_bdd_worker_api.sql",
         # GH #341 / VI-188 (PN-51/PN-52): opta_player_key ownership column on core.opta_lineup_details,
         # core.player_native_aliases, and historical PitchAPI player/team key resolution in api.internal_id.
         "197_phase2_player_ownership_and_redirects.sql",
         # GH #347 / VI-190 (PN-57..PN-62): online Reep v1 Stage 0 audit ledger ops.reep_links (zero locks on core.*).
         "198_reep_link_ledger.sql",
         # GH #374 / VI-197: UTC-day index on core.matches and lean home read views (home_match_meta,
         # home_graded_appearances, home_player_names) eliminating /api/read/home?leagues=all 503 timeouts.
         "199_home_read_performance.sql",
         # GH #376 / VI-198: online additive match_detail_fixtures view, cup_matches/cup_table_rows detail_collected
         # columns, and nation_matches collected flag for cup/tournament matches with core.match_coverage = 'ok'.
         "200_cup_match_details.sql",
         # GH #374 / VI-197 (GH374-5): covering indexes on agg.* + lean cold-cache home read views
         # (home_match_dates, home_window_matches, home_team_names, home_team_profiles, home_weekly_grades).
         "201_home_read_ultra.sql",
         # GH #394 / VI-207 (SP-1): matches_revision_idx on core.matches(revision DESC) and vega_calc grant on ops.daily_steps.
         "202_speed_and_worker_fixes.sql",
         # GH #401 / VI-209 (P0-1): core.opta_position_id() helper and agg.performance_values agg.match_zeros alignment.
         "203_p0_provider_contract.sql",
         # GH #402 / VI-210 (P0-2): Opta clock/second_yellow inplay events, non-negative home_weight_v2, historical club_squad, finished/penalties view guards.
         "204_p0_match_engine_and_sql.sql",
         # GH #125 / VI-66: Score Vega v10 and Award v2 additive columns, core.competition_prestige, updated api views.
         "205_score_v10_and_award_v2.sql",
         # GH #410 / VI-214 (Phase 1.2): consumer v10 columns, returns-v3 absence_source/role_group, non-causal substitutions framing.
         "206_phase1_consumers_v10_and_substitutions.sql",
         # GH #411 / VI-215 (Phase 2): xG v3 log_distance, xPts v3, zonal PPDA, Opta xMetrics, embedding subspace, keeper Opta backfill, red_pm.
         "207_phase2_rds_models.sql",
         # Codex review fixes (Lot B): Opta CAF_CL prestige, api.club_squad quarantine filter, agg.performance_distribution rebuild.
         "208_codex_p0_phase1_fixes.sql",
         # Codex review fixes (Lot C, PR #415): keeper_shot_totals saves+goals_conceded, match_xpts_v3 shot-by-shot, pushdown-safe zonal PPDA & enriched team stats.
         "209_codex_phase2_wiring.sql",
         # GH #429 / VI-221: audit secondary refinements (agg.player_block_cov, Opta home_importance_v2 prestige, exact 33.3/66.7 thirds + Opta profile fallbacks).
         "210_audit_secondary_refinements.sql",
         # GH #432 / VI-223: keep grouped/conference and completed regular-season SportScore tables authoritative during playoffs.
         "211_standings_playoff_authority.sql",
         # GH #431 / VI-222: normalize compact formations, repair legacy Opta position_id=32 centre-backs via ops.position_repair_212.
         "212_ranking_calibration_and_opta_positions.sql",
         # GH #440 / VI-226: multi-phase & split league official standings stages in api.standings & rank-conflict checks.
         "213_standings_phases.sql",
         # GH #449 / VI-231: Ballon d'Or award v2.2 canonical trophy families on agg.player_award_honours & api.award_honours.
         "214_award_v22_trophy_families.sql",
         # Read API hotpath covering indexes, lean key/metadata views, and single-pass manifest/nation views.
         "215_perf_read_api_hotpaths.sql",
         # Home read timeout & freshness: matches_finished_season_kickoff, lean api.home_forecast_log, and partition-pruned api.home_internationals.
         "216_home_read_timeout_and_freshness.sql",
         # Players & clubs hotpath covering indexes, inline shot public IDs, and lean match_player_summary / club_directory_sides views.
         "217_perf_players_and_clubs.sql",
         # Home, home-favourites & substitutions hotpath indexes, single-pass team_change_matches, and lean home views.
         "218_perf_home_and_substitutions.sql",
         # Official broadcaster/competition YouTube highlights for finished matches (core.highlight_channels, core.match_highlights, api.match_highlights).
         "219_match_highlights.sql",
         # Expose walking_m on api.player_physical_matches and api.competition_physical_peers (-- vega:online).
         "220_physical_walking_read.sql",
         # Pre-game tactical insights: agg.team_attacking_zones, agg.team_conceded_by_position, core.tactical_slot, api.match_preview_bundle (-- vega:online).
         "221_match_preview_insights.sql",
         # RDS perf & role fixes: SECURITY DEFINER agg.match_xpts_v3, partition-pruned api.keeper_shot_totals, guarded api.home_importance_v2 (-- vega:online).
         "222_perf_and_role_fixes.sql",
         # Partition-pruned PL/pgSQL rewrite of api.match_preview_bundle (-- vega:online).
         "223_match_preview_bundle_perf.sql",
         # League detection fallback when core.competitions.kind IS NULL (-- vega:online).
         "224_match_preview_league_detection.sql",
         # Lot 0 additive schema prerequisites for the 6 unified Vega v11/v3/v2 models (offline ALTER TABLE).
         "225_vega_models_v11_schema.sql",
         # Track Club Elo version & parameters per Elo run for atomic worker invalidation (-- vega:online).
         "226_club_elo_runs.sql",
         # §92: what a match's forecast was published with (agg.match_forecast_terms, its archive guard and its read;
         # no other table changes; -- vega:online).
         "231_match_forecast_terms.sql",
         # Phase 0 / PR 3: isolated ml_shadow schema, least-privilege roles, and Gate A release/provenance registry (-- vega:online).
         "232_ml_shadow_registry.sql",
         # Phase 1 / PR 5: append-only schedule revision and lineup observation history (-- vega:online).
         "233_ml_shadow_observations.sql",
         # Phase 1 / PR 6: immutable prospective forecast ledger and separately permissioned outcome/benchmark tables (offline FKs).
         "234_ml_shadow_forecast_ledger.sql",
         # Phase 2 / PRs 11-16: Vega-LEM v5.1 isolated ml_shadow sidecar tables (offline FKs).
         "235_ml_shadow_lem_v51.sql",
         # Phase 3 / PRs 20-21: Vega-TacticRL v3.1 isolated ml_shadow decision reports & repertoire tables (offline FKs).
         "236_ml_shadow_tacticrl_v31.sql",
         # Phase 3 / PRs 19 & 22: Score Vega v12 pure-A0 shadow challenger & multi-dimensional scouting tables (offline FKs).
         "237_ml_shadow_scouting_and_score_v12.sql"]
# SportScore editions: A, a rank shared at different points (a version already kept); B, rank 5 in a table of two (no
# version yet); C, a table that holds (its version kept).
A, B, C = 9601, 9602, 9603
# Transfermarkt units (kind, key, error after the last attempt, an episode stored, what 160 leaves of read_at).
UNITS = [
    ("injuries", "70001", "HTTP_404", False, None),  # a first read answered 404 (the earlier reader set read_at)
    ("injuries", "70002", "HTTP_500", False, None),  # an accepted empty list, then a refused refresh: the same rows
    ("injuries", "70003", None, False, "kept"),  # an accepted empty list
    ("injuries", "70004", "HTTP_500", True, "kept"),  # accepted with an episode, then refused
    ("values", "70005", "HTTP_404", False, "kept"),  # another kind
]
NATIONS = (9611, 9612)
# agg.power_runs on main 0302d45 (after 167): no migration of the national Elo changes it (§53, 53a).
POWER_RUN_COLUMNS = ["id", "kind", "season_id", "method_version", "elo_initial", "elo_k", "elo_home_advantage", "regularisation_minutes",
                     "eligibility_minutes", "total_weight", "rate_weight", "min_reference_matches", "matches", "players", "status", "started_at",
                     "finished_at", "seed_rounds", "link_matches", "level_prior_matches", "eligibility_share", "level_share", "level_weight",
                     "score_scale", "year_start", "year_end", "linked_leagues", "level_exchange", "tier_gap", "tier_gap_sd", "top_sd", "pair_sd",
                     "dispersion", "measured_se"]
FRIENDLY = 9621


def migrate(backend):
    """The production migration task's command, on `backend` (a copy of backend/ with its sql/ and vega/)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("V2_")}
    env.update(V2_MIGRATION_DATABASE_URL=DSN, PYTHONPATH=str(backend), PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run([sys.executable, "-m", "vega.migrate"], cwd=backend, env=env, capture_output=True, text=True, timeout=600)
    if done.returncode:
        raise AssertionError(done.stdout + done.stderr)
    return done.stdout.strip().splitlines()[-1]


@required(DSN and psycopg, "requires a disposable local deployment DB (VEGA_V2_DEPLOY_TEST_DSN) and psycopg")
class DeploymentMigrationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from vega.store import connect_local

        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_deploy_test":
            raise RuntimeError("dedicated local deployment DB required")
        db = cls.db = connect_local(DSN)
        db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        tmp = Path(tempfile.mkdtemp(prefix="vega-deploy-migrations-"))
        cls.addClassCleanup(shutil.rmtree, tmp, True)
        production = tmp / "backend"
        shutil.copytree(ROOT / "vega", production / "vega", ignore=shutil.ignore_patterns("__pycache__"))
        (production / "sql").mkdir()
        names = sorted(p.name for p in (ROOT / "sql").glob("*.sql"))
        cls.production_files = [n for n in names if n < "155"]
        cls.merged_added = [n for n in names if n >= "155"]
        for name in cls.production_files:
            shutil.copyfile(ROOT / "sql" / name, production / "sql" / name)
        cls.at_production = migrate(production)
        cls.seed()
        x = db.execute
        cls.migrations_before = x("SELECT version, checksum, applied_at FROM ops.schema_migrations ORDER BY 1").fetchall()
        cls.versions_before = cls.versions()
        cls.reads_before = cls.reads()
        cls.deployed = migrate(ROOT)
        cls.migrations_after = x("SELECT version, checksum, applied_at FROM ops.schema_migrations ORDER BY 1").fetchall()
        cls.versions_after = cls.versions()
        cls.reads_after = cls.reads()
        cls.again = migrate(ROOT)
        cls.migrations_again = x("SELECT version, checksum, applied_at FROM ops.schema_migrations ORDER BY 1").fetchall()
        cls.read = connect_local(DSN)
        cls.read.execute("SET ROLE vega_read")

    @classmethod
    def tearDownClass(cls):
        cls.read.close()
        cls.db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        cls.db.close()

    @classmethod
    def seed(cls):
        from vega.store import Store

        x = cls.db.execute
        with cls.db.transaction():
            assert Store(cls.db).season("2026/2027") == 2026
            # Three daily scopes of the curated adapter, run before the deployment (55g).
            x("""INSERT INTO ops.source_runs(source, scope, last_attempt_at, last_success_at, status) VALUES
                 ('vega', 'national_teams', now(), now(), 'ok'), ('vega', 'team_identity', now(), now(), 'ok'),
                 ('vega', 'country_names', now(), now(), 'ok')
                 ON CONFLICT (source, scope) DO UPDATE SET last_attempt_at = now(), last_success_at = now(), status = 'ok'""")
            for edition in (A, B, C):
                x("INSERT INTO core.competitions(id, name, kind) VALUES (%s, %s, 'league')", (edition, f"League {edition}"))
                x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (%s, %s, 2026, '2026')", (edition, edition))
            for team in range(9601, 9607):
                x("INSERT INTO core.teams(id, name) VALUES (%s, %s)", (team, f"Club {team}"))
            rows = [(A, 9601, 1, 10), (A, 9602, 1, 8), (A, 9603, 3, 5),  # rank 1 shared at 10 and 8 points
                    (B, 9604, 1, 9), (B, 9605, 5, 3),  # rank 5 in a table of two
                    (C, 9601, 1, 9), (C, 9606, 2, 6)]
            for edition, team, position, points in rows:
                x("""INSERT INTO core.standings_official(competition_season_id, stage, group_name, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, points, source, as_of)
                     VALUES (%s, NULL, NULL, %s, %s, 4, 0, 0, 0, 0, 0, %s, 'sportscore', now())""", (edition, team, position, points))
            x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('competition_season', %s, 4), ('competition_season', %s, 2)", (A, C))
            for n, (kind, key, error, episode, _) in enumerate(UNITS):
                player = 9701 + n
                x("INSERT INTO core.players(id, name) VALUES (%s, %s)", (player, f"P{player}"))
                x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('player', 'transfermarkt', %s, %s)", (key, player))
                x("""INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at, read_at, error_code)
                     VALUES (%s, %s, 5, now(), '2026-11-18T10:00:00Z', %s)""", (kind, key, error))
                if episode:
                    x("""INSERT INTO core.player_injuries(player_id, kind, label, start_date, source, as_of)
                         VALUES (%s, 'injury', 'Knee', '2026-10-01', 'transfermarkt', '2026-11-18')""", (player,))
            # 48l: Brazil–Japan, a friendly of the internationals edition (main's, 154), as cups.save writes it.
            x("INSERT INTO core.competitions(id, name, kind) VALUES (9610, 'Matchs internationaux 2026/2027', 'international')")
            x("""INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, cup_key, cup_name)
                 VALUES (9610, 9610, 2026, '2026/2027', 'nations-results:internationals:2026/2027', 'Matchs internationaux 2026/2027')""")
            x("INSERT INTO core.teams(id, name, is_national) VALUES (%s, 'Brazil', true), (%s, 'Japan', true)", NATIONS)
            round_id = x("INSERT INTO core.rounds(competition_season_id, name) VALUES (9610, 'Friendly') RETURNING id").fetchone()[0]
            x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, round_id, home_team_id, away_team_id, home_score, away_score, match_date)
                 VALUES (%s, 9610, 2026, 'international_results', 'finished', %s, %s, %s, 2, 1, '2026-10-10')""", (FRIENDLY, round_id, *NATIONS))

    @classmethod
    def versions(cls):
        return dict(cls.db.execute("SELECT resource_id, version FROM ops.resource_versions WHERE resource_kind = 'competition_season'").fetchall())

    @classmethod
    def reads(cls):
        return {(k, key): read_at for k, key, read_at in cls.db.execute("SELECT kind, provider_key, read_at FROM ops.transfermarkt_reads").fetchall()}

    def test_48j_production_s_schema_then_the_reviewed_migrations_once(self):
        # Production's files: 160 of them (154 the last), as its migration task counted.
        self.assertEqual(self.production_files[-1], "154_home_internationals.sql")
        applied = [n for n in self.production_files if "vector_optional" not in n]  # V2_VECTOR is not set in production
        self.assertEqual(len(applied), 160)
        self.assertEqual(self.at_production, "migrations applied=160 total=160 logins=unchanged")
        self.assertEqual(self.merged_added, ADDED)
        total = len(applied) + len(ADDED)
        self.assertEqual(self.deployed, f"migrations applied={len(ADDED)} total={total} logins=unchanged")
        self.assertEqual(self.again, f"migrations applied=0 total={total} logins=unchanged")
        self.assertEqual([v for v, *_ in self.migrations_after if v not in {w for w, *_ in self.migrations_before}], ADDED)
        self.assertEqual([r for r in self.migrations_after if r[0] < "155"], self.migrations_before)
        self.assertEqual(self.migrations_again, self.migrations_after)
        # The reads of 154 and of the candidate, under the read role.
        for sql in ("SELECT count(*) FROM api.home_internationals('2026-10-05', '2026-10-11')", "SELECT count(*) FROM api.standings",
                    f"SELECT count(*) FROM api.nation_matches({NATIONS[0]})", "SELECT count(*) FROM api.player_grade_status",
                    "SELECT count(*) FROM api.player_replacement_facts", "SELECT count(*) FROM api.player_replacement_ages",
                    "SELECT count(*) FROM api.player_replacement_values", "SELECT count(*) FROM api.player_profile_axes",
                    "SELECT count(*) FROM api.player_form_grades", "SELECT count(*) FROM api.team_finished_matches",
                    "SELECT count(*) FROM api.player_team_fit", "SELECT count(home_penalty_score) FROM api.match_strengths",
                    "SELECT count(*) FROM api.award_race", "SELECT count(*) FROM api.award_honours",
                    "SELECT count(*) FROM api.home_rules_v2",
                    "SELECT count(*) FROM api.home_forecast_log",
                    "SELECT count(*) FROM api.home_importance_v2(2026::smallint, ARRAY[]::integer[])",
                    "SELECT count(*) FROM api.player_suspensions", "SELECT count(*) FROM api.player_suspension_reads",
                    "SELECT count(*) FROM api.team_absence_players", "SELECT count(*) FROM api.team_absences",
                    "SELECT count(*) FROM api.match_probable_lineups", "SELECT count(*) FROM api.match_probable_lineup_players",
                    "SELECT count(*) FROM api.match_absence_players", "SELECT count(*) FROM api.match_absences",
                    "SELECT count(*) FROM api.matchday_editions('l_v0009601', '2026')",
                    "SELECT count(*) FROM api.matchday_rounds('l_v0009601', '2026')",
                    f"SELECT count(*) FROM api.nation_summary(2026::smallint, {NATIONS[0]})"):
            self.assertIsNotNone(self.read.execute(sql).fetchone()[0], sql)
        # GH137R-x: the receipts' read is gone with 184, the versions' read stays.
        self.assertEqual(self.read.execute("""SELECT to_regprocedure('api.read_receipt(text,text,text)') IS NULL,
                                              to_regprocedure('api.data_version(text[],text)') IS NOT NULL""").fetchone(), (True, True))
        friendly = self.read.execute("SELECT match_id, tournament, home_name, away_name FROM api.home_internationals('2026-10-05', '2026-10-11')").fetchall()
        self.assertEqual([r[1:] for r in friendly], [("Friendly", "Brazil", "Japan")])

    def test_54l_the_level_rows_have_their_measured_flag(self):
        # §54: 169 adds the flag to the level's rows (true until a run says otherwise) and serves it last.
        x = self.db.execute
        self.assertEqual(x("""SELECT data_type, is_nullable, column_default FROM information_schema.columns
                              WHERE table_schema = 'agg' AND table_name = 'player_level' AND column_name = 'measured'""").fetchone(),
                         ("boolean", "NO", "true"))
        served = [c for (c,) in x("""SELECT column_name FROM information_schema.columns
                                     WHERE table_schema = 'api' AND table_name = 'player_levels' ORDER BY ordinal_position""").fetchall()]
        self.assertEqual(served, ["season", "season_id", "player_key", "player_id", "name", "image_url", "team_id", "team", "team_image_url", "position",
                                  "universe", "eligible", "linked", "minutes", "level", "own", "blocks", "starts", "club", "start_share", "club_level",
                                  "score", "rank", "position_rank", "version", "computed_at", "reference_season", "measured", "league_level", "dominance"])
        # A row written as the worker in service writes it during the deployment (no flag): it reads measured.
        player = 9701
        with self.db.transaction(force_rollback=True):
            x("SET LOCAL ROLE vega_calc")
            run = x("""INSERT INTO agg.level_runs(season_id, version, status, started_at, finished_at, players, settings)
                       VALUES (2026, 'score-vega-v9', 'published', now(), now(), 2, '{}') RETURNING id""").fetchone()[0]
            x("""INSERT INTO agg.player_level(season_id, player_id, position, team_id, universe, eligible, linked, minutes, level, own, blocks, starts, club,
                   start_share, club_level, score, rank, position_rank, run_id)
                 VALUES (2026, %s, 'goalkeeper', 9601, 'men', true, true, 900, 0, 0, 0, 0, 0, 1, 0, 50, 1, 1, %s)""", (player, run))
            x("""INSERT INTO agg.player_level(season_id, player_id, position, team_id, universe, eligible, linked, minutes, level, own, blocks, starts, club,
                   start_share, club_level, score, rank, position_rank, run_id, measured)
                 VALUES (2026, %s, 'goalkeeper', 9601, 'men', true, true, 900, -1, -1, -1, 0, 0, 1, 0, 48, 2, 2, %s, false)""", (player + 1, run))
            x("SET LOCAL ROLE vega_read")
            self.assertEqual(x("SELECT player_key, measured FROM api.player_levels WHERE season_id = 2026 ORDER BY rank").fetchall(),
                             [(player, True), (player + 1, False)])

    def test_53a_the_power_runs_keep_main_s_columns_and_the_national_settings_have_their_own_table(self):
        # §53: the Open Matchday restore compares the reviewed run's whole row (open_matchday_restore.verify_elo).
        x = self.db.execute
        columns = [c for (c,) in x("""SELECT column_name FROM information_schema.columns
                                      WHERE table_schema = 'agg' AND table_name = 'power_runs' ORDER BY ordinal_position""").fetchall()]
        self.assertEqual(columns, POWER_RUN_COLUMNS)  # red before §53: the four nation_* columns of 168
        self.assertEqual([c for (c,) in x("""SELECT column_name FROM information_schema.columns
                                             WHERE table_schema = 'agg' AND table_name = 'nation_elo_runs' ORDER BY ordinal_position""").fetchall()],
                         ["run_id", "version", "k", "start_date", "seed_edition", "national_teams", "national_teams_md5"])  # 55g
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            self.assertTrue(x("SELECT has_table_privilege('vega_calc', 'agg.nation_elo_runs', %s)", (privilege,)).fetchone()[0], privilege)

    def test_55g_the_marking_and_the_identity_pass_are_re_armed_by_170(self):
        # §55: production's two daily scopes, run before the deployment, run at the worker's first pass after it.
        rows = self.db.execute("""SELECT scope, last_success_at IS NULL FROM ops.source_runs
                                  WHERE source = 'vega' AND scope IN ('national_teams', 'team_identity', 'country_names') ORDER BY 1""").fetchall()
        self.assertEqual(rows, [("country_names", False), ("national_teams", True), ("team_identity", True)])

    def test_48k_159_moves_each_conflicting_edition_once_160_clears_the_failed_units_without_an_episode(self):
        self.assertEqual(self.versions_after, {A: 5, B: 1, C: 2})
        self.assertEqual(self.versions(), self.versions_after)  # the second pass moves nothing
        served = {e for (e,) in self.read.execute("SELECT DISTINCT competition_season_id FROM api.standings WHERE source = 'sportscore'").fetchall()}
        self.assertEqual(served & {A, B, C}, {C})
        for kind, key, _, _, left in UNITS:
            kept = self.reads_after[(kind, key)]
            self.assertEqual(kept, self.reads_before[(kind, key)] if left == "kept" else None, (kind, key))
        self.assertEqual(self.reads(), self.reads_after)

    def test_48l_a_friendly_of_the_internationals_edition_is_listed_once_by_its_edition(self):
        rows = self.read.execute(f"SELECT match_id, competition, edition, round FROM api.nation_matches({NATIONS[0]})").fetchall()
        friendly = self.read.execute("SELECT api.public_id('match', %s)", (FRIENDLY,)).fetchone()[0]
        self.assertEqual([r for r in rows if r[0] == friendly], [(friendly, "Matchs internationaux 2026/2027", rows[0][2], "Friendly")])
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
