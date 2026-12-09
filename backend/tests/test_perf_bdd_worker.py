"""Backend BDD, worker & Panna contention optimisations (GH #340 / VI-187), written red-before-code.

Failure modes documented in docs/audits/2026-12-01/perf-backend-failure-modes.md (PERF-BDD-1..7, PERF-WRK-1..6).
"""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from prerequisites import required  # noqa: E402
from template_base import fresh  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN") or os.environ.get("VEGA_V2_TEST_DSN")


def _local_allowed(dsn):
    if not dsn:
        return False
    u = urlparse(dsn)
    return u.hostname in ("127.0.0.1", "localhost", "::1") and u.path.startswith("/vega_v2_")


class PerfBackendStaticTests(unittest.TestCase):
    def test_PERF_BDD_1_role_session_settings_and_driver_memory_guards_for_t4g_medium(self):
        from vega import migrate, store

        # Keep Vague 3 spill-safe worker work_mem budgets while tightening high-concurrency Lambda roles,
        # disabling LLVM JIT + parallel workers on all login roles, and disabling psycopg auto-prepared plans.
        self.assertEqual(
            migrate.ROLE_WORK_MEM,
            {"collect": "16MB", "calc": "32MB", "read": "4MB", "account": "4MB", "panna": "32MB"},
        )
        self.assertEqual(dict(migrate.ROLE_SESSION_DEFAULTS), {"jit": "off", "max_parallel_workers_per_gather": "0"})
        self.assertIn("prepare_threshold", store.CONNECTION)
        self.assertIsNone(store.CONNECTION["prepare_threshold"])

    def test_PERF_WRK_5_side_loop_recycles_connections_after_daily_pass(self):
        from vega import worker

        recycled = []
        calls = []

        class FakeConn:
            closed = False

            def execute(self, *args, **kwargs):
                class Cur:
                    def fetchone(self):
                        return (1,)

                return Cur()

        class FakeWorker:
            conn = FakeConn()
            calc_conn = FakeConn()

            def clock(self):
                return datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

            def daily(self, stop=None):
                calls.append("daily")

            def mirror(self):
                calls.append("mirror")

        ticks = [0]

        def stop():
            ticks[0] += 1
            return ticks[0] > 2

        worker.side_loop(
            FakeWorker(),
            stop=stop,
            daily_every=0,
            media_every=999999,
            sleep=lambda _: None,
            clock=lambda: 100.0,
            recycle=lambda: recycled.append(True),
        )
        self.assertIn("daily", calls)
        self.assertEqual(len(recycled), 1, "side_loop must recycle DB connections after running daily()")

    def test_PERF_WRK_1_recompute_cadence_tamed_for_t4g_medium(self):
        from vega import worker

        self.assertGreaterEqual(worker.RECOMPUTE_AFTER, timedelta(hours=6))
        self.assertLess(worker.RECOMPUTE_AFTER, timedelta(hours=11))
        self.assertGreaterEqual(worker.RECOMPUTE_PAST_AFTER, timedelta(hours=12))
        self.assertGreater(worker.RECOMPUTE_PAST_AFTER, worker.RECOMPUTE_AFTER)

    def test_PERF_WRK_5_calc_only_opens_only_calc_connection(self):
        from vega import worker

        opened = []

        class FakeConn:
            closed = False

            def execute(self, *args, **kwargs):
                class Cur:
                    def fetchall(self):
                        return []

                    def fetchone(self):
                        return (None,)

                    def __iter__(self):
                        return iter(())

                return Cur()

            def close(self):
                self.closed = True

        def fake_connect(dsn):
            opened.append(dsn)
            return FakeConn()

        env = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
            "PITCHAPI_API_KEY": "pk_test_" + "a" * 24,
        }
        with patch.dict(os.environ, env, clear=False), \
             patch.object(worker, "connect", side_effect=fake_connect), \
             patch.object(worker, "calc_loop", side_effect=lambda w, **kw: None):
            rc = worker.main(["--calc-work", "only"])
        self.assertEqual(rc, 0)
        self.assertEqual(opened, [env["V2_CALC_DATABASE_URL"]], "calc-work only must not open a collect connection")

    def test_PERF_WRK_4_deferred_rollups_survive_reconnect_across_keep_running(self):
        from vega import worker

        seen_dicts = []
        attempt = [0]

        class FakeConn:
            closed = False

            def execute(self, *args, **kwargs):
                class Cur:
                    def fetchall(self):
                        return []

                    def fetchone(self):
                        return (None,)

                    def __iter__(self):
                        return iter(())

                return Cur()

            def close(self):
                self.closed = True

        def fake_calc_loop(w, **kw):
            attempt[0] += 1
            seen_dicts.append(w._deferred_rollups)
            if attempt[0] == 1:
                w._deferred_rollups[42] = (100.0, 100.0)
                w.calc_conn.closed = True
                raise psycopg.OperationalError("connection lost")
            # Second session after reconnect must still carry edition 42 pending!
            self.assertIn(42, w._deferred_rollups, "deferred rollups must survive keep_running reconnect")
            w._deferred_rollups.pop(42)

        env = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
            "PITCHAPI_API_KEY": "pk_test_" + "a" * 24,
        }
        ticks = [0.0]

        def fake_clock():
            ticks[0] += 1.0
            return ticks[0]

        with patch.dict(os.environ, env, clear=False), \
             patch.object(worker, "connect", side_effect=lambda _: FakeConn()), \
             patch.object(worker, "calc_loop", side_effect=fake_calc_loop), \
             patch.object(worker.time, "sleep", side_effect=lambda _: None), \
             patch.object(worker.time, "monotonic", side_effect=fake_clock):
            rc = worker.main(["--calc-work", "only"])
        self.assertEqual(rc, 0)
        self.assertEqual(attempt[0], 2)
        self.assertIs(seen_dicts[0], seen_dicts[1], "keep_running reconnect must preserve pending_rollups dict")


@required(psycopg is not None and _local_allowed(DSN), "requires local disposable PostgreSQL 18 DSN and psycopg")
class PerfBddWorkerDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fresh(DSN)
        cls.x = cls.db.execute

    @classmethod
    def tearDownClass(cls):
        for schema in ("api", "ops", "agg", "core"):
            cls.db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        cls.db.close()

    def test_PERF_BDD_2_archive_removal_guard_guc_fast_path_and_invalidation(self):
        # Migration 196 adds tx-local GUC caching to ops.reject_removed_archive_reference() and invalidates it on
        # any INSERT/UPDATE/DELETE/TRUNCATE on ops.archive_removals while keeping 182's GUC-guarded row triggers intact.
        trig = self.x(
            "SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgrelid = 'ops.archive_removals'::regclass AND tgname = 'archive_removals_cache_reset' AND NOT tgisinternal"
        ).fetchone()
        self.assertIsNotNone(trig, "ops.archive_removals must carry archive_removals_cache_reset trigger")
        self.assertIn("FOR EACH STATEMENT", trig[0])
        src, cfg = self.x(
            "SELECT prosrc, proconfig FROM pg_proc WHERE oid = 'ops.reject_removed_archive_reference()'::regprocedure"
        ).fetchone()
        self.assertIn("vega.archive_empty_", src)
        self.assertIn("vega.archive_ok_", src)
        self.assertEqual(list(cfg or ()), ["search_path=pg_catalog"], "SECURITY DEFINER must pin search_path=pg_catalog without pg_temp")

        # Verify live tx-local GUC caching + immediate invalidation when a tombstone is added in the same transaction.
        with self.db.transaction(force_rollback=True):
            self.x("TRUNCATE ops.archive_removals")
            self.x("INSERT INTO ops.parse_failures(entity_type, entity_id, error_code) VALUES ('match', 960101, 'TEST')")
            self.assertEqual(self.x("SELECT current_setting('vega.archive_empty_match', true)").fetchone()[0], "1")
            # Adding a tombstone MUST immediately invalidate the cached empty flag and reject a referencing insert.
            self.x("INSERT INTO ops.archive_removals(kind, id, season_id) VALUES ('match', 960102, 2025)")
            self.assertEqual(self.x("SELECT current_setting('vega.archive_empty_match', true)").fetchone()[0], "")
            # Non-tombstone insert when archive_removals is non-empty succeeds and caches vega.archive_ok_match.
            self.x("INSERT INTO ops.parse_failures(entity_type, entity_id, error_code) VALUES ('match', 960103, 'TEST')")
            self.assertEqual(self.x("SELECT current_setting('vega.archive_ok_match', true)").fetchone()[0], "960103")
            with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                self.x("INSERT INTO ops.parse_failures(entity_type, entity_id, error_code) VALUES ('match', 960102, 'TEST')")

    def test_PERF_BDD_3_autovacuum_tuned_on_bulk_agg_tables(self):
        expected = (
            "team_elo",
            "team_power",
            "player_power",
            "player_power_matches",
            "player_power_roles",
            "player_match_grades",
            "player_level",
            "player_level_positions",
            "player_level_cells",
            "player_award",
            "player_award_honours",
            "player_percentiles",
            "team_percentiles",
            "player_list_editions",
            "player_list_teams",
            "player_list_positions",
            "match_forecasts",
            "season_projections",
            "season_projection_places",
            "edition_table_form",
            "club_season_directory",
        )
        opts = dict(
            self.x(
                """SELECT c.relname, c.reloptions
                   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'agg' AND c.relname = ANY(%s)""",
                (list(expected),),
            ).fetchall()
        )
        for tbl in expected:
            with self.subTest(table=tbl):
                relopts = set(opts.get(tbl) or ())
                self.assertIn("autovacuum_vacuum_scale_factor=0.02", relopts, f"agg.{tbl} reloptions={relopts}")
                self.assertIn("autovacuum_analyze_scale_factor=0.01", relopts, f"agg.{tbl} reloptions={relopts}")

    def test_PERF_BDD_4_hot_views_avoid_per_row_public_id_function(self):
        for view in ("power_players", "player_levels", "award_race", "award_honours", "power_clubs", "match_keys"):
            defn = self.x(
                "SELECT definition FROM pg_views WHERE schemaname = 'api' AND viewname = %s",
                (view,),
            ).fetchone()[0]
            with self.subTest(view=view):
                self.assertNotIn("api.public_id(", defn, f"api.{view} must join core.provider_ids instead of api.public_id()")
                self.assertIn("provider_ids", defn)
        for fn in ("api.nation_list(smallint)", "api.nation_summary(smallint,integer)"):
            oid = self.x("SELECT to_regprocedure(%s)", (fn,)).fetchone()[0]
            self.assertIsNotNone(oid, f"missing function {fn}")
            src = self.x("SELECT prosrc FROM pg_proc WHERE oid = %s::regprocedure", (fn,)).fetchone()[0]
            self.assertNotIn("api.public_id(", src, f"{fn} must join core.provider_ids instead of api.public_id()")
            self.assertIn("provider_ids", src)

    def test_PERF_BDD_5_ranking_and_elo_composite_indexes_present(self):
        indexes = {
            (r[0], r[1])
            for r in self.x("SELECT tablename, indexname FROM pg_indexes WHERE schemaname = 'agg'").fetchall()
        }
        for tbl, idx in (
            ("player_power", "player_power_season_universe_rank"),
            ("player_power", "player_power_season_universe_role_rank"),
            ("player_power", "player_power_award_race"),
            ("player_level", "player_level_season_universe_rank"),
            ("player_level", "player_level_season_universe_pos_rank"),
            ("player_award", "player_award_season_rank"),
            ("team_elo", "team_elo_run_id"),
        ):
            self.assertIn((tbl, idx), indexes, f"missing index agg.{idx} on agg.{tbl}")

    def test_PERF_BDD_6_player_appearances_eliminates_double_table_joins(self):
        defn = self.x("SELECT definition FROM pg_views WHERE schemaname = 'api' AND viewname = 'player_appearances'").fetchone()[0]
        # Must not wrap key UNION ALL as `k` and then re-LEFT JOIN player_match_stats and lineup_players.
        self.assertNotIn("LEFT JOIN core.player_match_stats s ON", defn)
        self.assertIn("UNION ALL", defn)

    def test_PERF_BDD_7_scoped_data_version_single_migration_scan_and_preserves_partition_tree(self):
        src = self.x("SELECT prosrc FROM pg_proc WHERE oid = 'ops.scoped_data_version(text[],text,text[])'::regprocedure").fetchone()[0]
        self.assertEqual(src.count("FROM ops.schema_migrations"), 1, "scoped_data_version should scan ops.schema_migrations once")
        self.assertIn("pg_partition_tree", src, "scoped_data_version must preserve pg_partition_tree for GH137A-s")

    def test_PERF_WRK_2_elo_due_watermark_skips_redundant_anti_join(self):
        from vega.worker import elo_due

        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.elo_input_watermark()')").fetchone()[0])
        # Seed a clean published Elo run with matching nation_elo_runs
        from vega import elo_v2, power

        run_id = self.x(
            "INSERT INTO agg.power_runs(kind, method_version, status, started_at, finished_at) VALUES ('elo', %s, 'published', now(), now()) RETURNING id",
            (power.METHOD_VERSION,),
        ).fetchone()[0]
        cnt, digest = self.x(power.NATION_SET).fetchone()
        self.x(
            "INSERT INTO agg.nation_elo_runs(run_id, version, k, start_date, national_teams, national_teams_md5) VALUES (%s, %s, 40, '2021-01-01', %s, %s)",
            (run_id, power.NATION_ELO_VERSION, cnt, digest),
        )
        self.x(
            "INSERT INTO agg.club_elo_runs(run_id, version, margin_lam, margin_a, margin_b, pooled_home_prior) VALUES (%s, %s, %s, %s, %s, %s)",
            (run_id, power.CLUB_ELO_VERSION, elo_v2.CLUB_MARGIN_LAM, elo_v2.CLUB_MARGIN_A, elo_v2.CLUB_MARGIN_B, elo_v2.POOLED_HOME_PRIOR),
        )
        try:
            self.assertFalse(elo_due(self.db))
            # Second call with unchanged watermark must NOT run the full NOT EXISTS anti-join against core.matches.
            sqls = []
            real = self.db

            class Spy:
                def __getattr__(self, name):
                    return getattr(real, name)

                def execute(self, query, params=None, **kwargs):
                    sqls.append(str(query))
                    return real.execute(query, params, **kwargs)

            self.assertFalse(elo_due(Spy()))
            self.assertFalse(
                any("agg.team_elo e WHERE NOT EXISTS" in q for q in sqls),
                f"idle elo_due should skip full anti-join when watermark is unchanged; ran: {sqls}",
            )
        finally:
            from vega import worker as worker_mod

            worker_mod._ELO_CLEAN_WATERMARK.clear()
            self.x("DELETE FROM agg.club_elo_runs WHERE run_id = %s", (run_id,))
            self.x("DELETE FROM agg.power_runs WHERE id = %s", (run_id,))
            self.x("DELETE FROM ops.daily_steps WHERE step = 'elo_anti_join_ok'")

    def test_PERF_WRK_3_drain_dirty_editions_under_vega_calc_without_bumping_generation(self):
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.drain_dirty_editions()')").fetchone()[0])
        self.x("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competitions(id, name, kind) VALUES (9501, 'Drain League', 'league') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (9501, 9501, 2025, '2025/2026', true) ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.teams(id, name) VALUES (9501, 'Drain A'), (9502, 'Drain B') ON CONFLICT DO NOTHING")
        self.x("UPDATE ops.publication SET generation = 7, source_version = 7")
        self.x(
            "INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date) "
            "VALUES (950101, 9501, 2025, 'pitchapi', 'finished', 9501, 9502, 2, 0, DATE '2026-10-01') ON CONFLICT DO NOTHING"
        )
        try:
            self.assertEqual(self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 9501").fetchone()[0], 1)
            # While publish() holds advisory lock 92004 on another session, drain_dirty_editions() skips non-blockingly.
            with psycopg.connect(DSN, autocommit=True) as holder:
                with holder.transaction():
                    holder.execute("SELECT pg_advisory_xact_lock(92004)")
                    with self.db.transaction():
                        self.x("SET LOCAL ROLE vega_calc")
                        skipped = self.x("SELECT ops.drain_dirty_editions()").fetchone()[0]
                    self.assertEqual(skipped, 0, "drain_dirty_editions must return 0 without blocking while lock 92004 is held")
            self.assertEqual(self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 9501").fetchone()[0], 1)
            # Once lock 92004 is released, drain_dirty_editions() drains cleanly.
            with self.db.transaction():
                self.x("SET LOCAL ROLE vega_calc")
                drained = self.x("SELECT ops.drain_dirty_editions()").fetchone()[0]
            self.assertGreaterEqual(drained, 1)
            self.assertEqual(self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 9501").fetchone()[0], 0)
            # publish() must acquire advisory lock 92004 to serialize with drain_dirty_editions().
            publish_src = (ROOT / "vega" / "worker.py").read_text(encoding="utf-8")
            self.assertIn("pg_advisory_xact_lock(92004)", publish_src)
            self.assertEqual(self.x("SELECT generation FROM ops.publication").fetchone()[0], 7, "draining dirty_editions must not bump generation")
            self.assertEqual(self.x("SELECT count(*) FROM agg.edition_table_form WHERE competition_season_id = 9501").fetchone()[0], 2)
        finally:
            self.x("DELETE FROM core.matches WHERE id = 950101")
            self.x("SELECT ops.refresh_editions(ARRAY[9501])")
            self.x("DELETE FROM agg.edition_table_form WHERE competition_season_id = 9501")
            self.x("DELETE FROM agg.club_season_directory WHERE competition_season_id = 9501")
            self.x("DELETE FROM agg.editions WHERE competition_season_id = 9501")
            self.x("DELETE FROM core.competition_seasons WHERE id = 9501")
            self.x("DELETE FROM core.competitions WHERE id = 9501")
            self.x("DELETE FROM core.teams WHERE id IN (9501, 9502)")
            self.x("UPDATE ops.publication SET generation = 0, source_version = 0")

    def test_PERF_WRK_4_calculator_defers_edition_rollups_when_tracker_passed(self):
        from vega import calculator
        from vega.store import Store

        self.assertTrue(hasattr(calculator, "flush_deferred_rollups"))
        store = Store(self.db)
        with self.db.transaction():
            season = store.season("2025/2026")
        self.x("INSERT INTO core.competitions(id, name, kind) VALUES (9511, 'Debounce League', 'league') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (9511, 9511, %s, '2025/2026') ON CONFLICT DO NOTHING", (season,))
        self.x("INSERT INTO core.teams(id, name) VALUES (9511, 'Deb A'), (9512, 'Deb B') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.players(id, name) VALUES (9511, 'Deb Player') ON CONFLICT DO NOTHING")
        self.x(
            "INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date) "
            "VALUES (951101, 9511, %s, 'pitchapi', 'finished', 9511, 9512, 1, 0, DATE '2026-10-02') ON CONFLICT DO NOTHING",
            (season,),
        )
        self.x(
            "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played, goals) VALUES (%s, 951101, 9511, 9511, 90, 1) ON CONFLICT DO NOTHING",
            (season,),
        )
        self.x("DELETE FROM ops.dirty_scopes WHERE competition_season_id = 9511")
        self.x("INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id) VALUES ('player_season', 9511, 9511, 9511)")
        try:
            deferred = {}
            sqls = []
            real = self.db

            class Spy:
                def __getattr__(self, name):
                    return getattr(real, name)

                def transaction(self):
                    return real.transaction()

                def execute(self, query, params=None, **kwargs):
                    sqls.append(str(query))
                    return real.execute(query, params, **kwargs)

            done = calculator.process_dirty(Spy(), deferred_rollups=deferred, now=100.0)
            self.assertEqual(done, 1)
            self.assertIn(9511, deferred, "edition rollup should be queued in deferred_rollups")
            self.assertFalse(any("refresh_player_list" in q for q in sqls), "incremental pass must defer refresh_player_list")
            self.assertFalse(any("refresh_performance_distribution" in q for q in sqls))
            # Codex P2 #2: deferred marker MUST be persisted durably in Postgres before dirty_scopes are cleared.
            self.assertEqual(
                self.x("SELECT count(*) FROM ops.deferred_edition_rollups WHERE competition_season_id = 9511").fetchone()[0],
                1,
                "deferred edition rollup must be persisted durably in ops.deferred_edition_rollups",
            )
            ver_before = self.x(
                "SELECT version FROM ops.resource_versions WHERE resource_kind = 'competition_season' AND resource_id = 9511"
            ).fetchone()[0]

            # Before quiet/max window expires: nothing flushed
            self.assertEqual(calculator.flush_deferred_rollups(self.db, deferred, now=110.0), 0)
            self.assertIn(9511, deferred)

            # Once quiet window passes: flushed, player_list_editions populated, durable marker cleared, AND edition version bumped (Codex P2 #1).
            self.assertEqual(calculator.flush_deferred_rollups(self.db, deferred, now=200.0), 1)
            self.assertNotIn(9511, deferred)
            self.assertEqual(
                self.x("SELECT count(*) FROM ops.deferred_edition_rollups WHERE competition_season_id = 9511").fetchone()[0],
                0,
            )
            self.assertEqual(self.x("SELECT count(*) FROM agg.player_list_editions WHERE competition_season_id = 9511").fetchone()[0], 1)
            ver_after = self.x(
                "SELECT version FROM ops.resource_versions WHERE resource_kind = 'competition_season' AND resource_id = 9511"
            ).fetchone()[0]
            self.assertGreater(ver_after, ver_before, "deferred rollup flush must advance competition_season version atomically")

            # Simulate OOM/SIGKILL process restart (empty in-memory dict): replacement calculator recovers durable marker from Postgres!
            self.x("INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id) VALUES ('player_season', 9511, 9511, 9511)")
            self.assertEqual(calculator.process_dirty(self.db, deferred_rollups={}, now=300.0), 1)
            self.x("UPDATE ops.deferred_edition_rollups SET first_queued_at = now() - interval '60 seconds', last_queued_at = now() - interval '60 seconds' WHERE competition_season_id = 9511")
            ver_pre_restart = self.x(
                "SELECT version FROM ops.resource_versions WHERE resource_kind = 'competition_season' AND resource_id = 9511"
            ).fetchone()[0]
            restarted_tracker = {}
            with self.db.transaction():
                self.x("SET LOCAL ROLE vega_calc")
                self.assertEqual(calculator.flush_deferred_rollups(self.db, restarted_tracker), 1, "restarted process with empty dict must flush durable marker")
            self.assertEqual(
                self.x("SELECT count(*) FROM ops.deferred_edition_rollups WHERE competition_season_id = 9511").fetchone()[0],
                0,
            )
            ver_post_restart = self.x(
                "SELECT version FROM ops.resource_versions WHERE resource_kind = 'competition_season' AND resource_id = 9511"
            ).fetchone()[0]
            self.assertGreater(ver_post_restart, ver_pre_restart)
        finally:
            self.x("DELETE FROM ops.dirty_scopes WHERE competition_season_id = 9511")
            if self.x("SELECT to_regclass('ops.deferred_edition_rollups')").fetchone()[0]:
                self.x("DELETE FROM ops.deferred_edition_rollups WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.player_list_editions WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.player_list_teams WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.player_list_positions WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.performance_distribution WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.player_season_stats WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.team_season_stats WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.team_game_states WHERE competition_season_id = 9511")
            self.x("DELETE FROM agg.match_zeros WHERE competition_season_id = 9511")
            self.x("DELETE FROM core.player_match_stats WHERE match_id = 951101")
            self.x("DELETE FROM core.matches WHERE id = 951101")
            self.x("DELETE FROM core.competition_seasons WHERE id = 9511")
            self.x("DELETE FROM agg.cohort_competitions WHERE competition_id = 9511")
            self.x("DELETE FROM core.competitions WHERE id = 9511")
            self.x("DELETE FROM core.teams WHERE id IN (9511, 9512)")
            self.x("DELETE FROM core.players WHERE id = 9511")

    def test_PERF_WRK_6_panna_copy_upsert_skips_identical_row_rewrites(self):
        from vega.panna.ingest import _copy_upsert
        from vega.store import Store

        store = Store(self.db)
        with self.db.transaction():
            season = store.season("2025/2026")
        self.x("INSERT INTO core.competitions(id, name, kind) VALUES (9521, 'Panna League', 'league') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (9521, 9521, %s, '2025/2026') ON CONFLICT DO NOTHING", (season,))
        self.x("INSERT INTO core.teams(id, name) VALUES (9521, 'Pan A'), (9522, 'Pan B') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.players(id, name) VALUES (9521, 'Pan Player') ON CONFLICT DO NOTHING")
        self.x(
            "INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date) "
            "VALUES (952101, 9521, %s, 'opta', 'finished', 9521, 9522, DATE '2026-10-03') ON CONFLICT DO NOTHING",
            (season,),
        )
        try:
            cols = ["season_id", "match_id", "team_id", "player_id", "minutes_played", "goals"]
            rows = [(season, 952101, 9521, 9521, 90, 2)]
            with self.db.transaction():
                _copy_upsert(self.db, "player_match_stats", cols, rows, ["season_id", "match_id", "player_id"], coalesce_update=True)
            xmin_before = self.x(
                "SELECT xmin::text FROM core.player_match_stats WHERE season_id = %s AND match_id = 952101 AND player_id = 9521",
                (season,),
            ).fetchone()[0]
            self.x("SELECT ops.fold_data_changes()")
            # Identical re-upsert must not rewrite the heap tuple or emit a data_changes mark.
            with self.db.transaction():
                _copy_upsert(self.db, "player_match_stats", cols, rows, ["season_id", "match_id", "player_id"], coalesce_update=True)
            xmin_after = self.x(
                "SELECT xmin::text FROM core.player_match_stats WHERE season_id = %s AND match_id = 952101 AND player_id = 9521",
                (season,),
            ).fetchone()[0]
            self.assertEqual(xmin_after, xmin_before, "_copy_upsert rewrote an identical tuple (missing IS DISTINCT FROM guard)")
            self.assertEqual(
                self.x("SELECT count(*) FROM ops.data_changes WHERE relation = 'core.player_match_stats'").fetchone()[0],
                0,
                "identical _copy_upsert must leave 0 ops.data_changes marks",
            )
            # Genuine value change still updates cleanly.
            with self.db.transaction():
                _copy_upsert(self.db, "player_match_stats", cols, [(season, 952101, 9521, 9521, 90, 3)], ["season_id", "match_id", "player_id"], coalesce_update=True)
            self.assertEqual(
                self.x("SELECT goals FROM core.player_match_stats WHERE season_id = %s AND match_id = 952101 AND player_id = 9521", (season,)).fetchone()[0],
                3,
            )
        finally:
            self.x("DELETE FROM core.player_match_stats WHERE match_id = 952101")
            self.x("DELETE FROM core.matches WHERE id = 952101")
            self.x("DELETE FROM core.competition_seasons WHERE id = 9521")
            self.x("DELETE FROM core.competitions WHERE id = 9521")
            self.x("DELETE FROM core.teams WHERE id IN (9521, 9522)")
            self.x("DELETE FROM core.players WHERE id = 9521")


if __name__ == "__main__":
    unittest.main()
