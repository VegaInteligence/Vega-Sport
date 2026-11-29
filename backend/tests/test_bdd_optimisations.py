"""BDD & worker optimisations (GH #174, #175, #176, #177, #178, #180, #183, #184), written before the code.

Failure modes documented in docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md (PERF-API-BDD).
"""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from template_base import fresh  # noqa: E402
from prerequisites import required  # noqa: E402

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


@required(psycopg is not None and _local_allowed(DSN), "requires local disposable PostgreSQL 18 DSN and psycopg")
class BddOptimisationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fresh(DSN)
        cls.x = cls.db.execute

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        cls.db.close()

    def test_GH177_search_trigram_indexes_and_unused_dropped(self):
        indexes = {
            row[0]: row[1]
            for row in self.x(
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'core' AND tablename IN ('players', 'teams', 'entity_names')"
            ).fetchall()
        }
        self.assertIn("players_search_name_trgm", indexes)
        self.assertIn("gin_trgm_ops", indexes["players_search_name_trgm"])
        self.assertIn("teams_search_name_trgm", indexes)
        self.assertIn("gin_trgm_ops", indexes["teams_search_name_trgm"])
        self.assertIn("teams_search_initials", indexes)
        self.assertNotIn("players_name_trgm", indexes, "unused old index on players.name must be dropped")
        self.assertNotIn("entity_names_trgm", indexes, "unused old index on entity_names.normalized must be dropped")

        # Populate enough synthetic rows to force the planner to prefer the GIN trigram index over Seq Scan.
        with self.db.transaction():
            self.x("""
                INSERT INTO core.players(name)
                SELECT 'SynthPlayer_' || g || '_' || md5(g::text)
                FROM generate_series(1, 15000) g
            """)
            self.x("INSERT INTO core.players(name) VALUES ('Kylian Mbappé Lottin')")
        self.x("ANALYZE core.players")
        plan = "\n".join(
            row[0]
            for row in self.x(
                "EXPLAIN SELECT player_id FROM api.player_keys WHERE search_name LIKE ANY(ARRAY['%mbappe%'])"
            ).fetchall()
        )
        self.assertIn("players_search_name_trgm", plan, f"expected GIN index scan, got:\n{plan}")

    def test_GH180_views_use_provider_ids_join_not_public_id_function(self):
        for view in ("competitions", "team_countries", "editions"):
            defn = self.x(
                "SELECT definition FROM pg_views WHERE schemaname = 'api' AND viewname = %s",
                (view,),
            ).fetchone()[0]
            with self.subTest(view=view):
                self.assertNotIn("api.public_id(", defn, f"api.{view} must join core.provider_ids instead of calling api.public_id()")
                self.assertIn("provider_ids", defn)

    def test_GH174_archive_guards_statement_level_on_bulk_tables_and_still_reject(self):
        # agg.team_elo is bulk-loaded and non-partitioned -> statement-level trigger using NEW TABLE.
        defs = [
            row[0]
            for row in self.x("""
                SELECT pg_get_triggerdef(t.oid)
                FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'agg' AND c.relname = 'team_elo' AND t.tgname LIKE 'archive\\_removed\\_%' ESCAPE '\\'
                  AND NOT t.tgisinternal
            """).fetchall()
        ]
        self.assertTrue(defs, "agg.team_elo must retain archive_removed_* triggers for ops.archive_lock_references()")
        self.assertTrue(all("FOR EACH STATEMENT" in d and "NEW TABLE" in d for d in defs), defs)

        # Must still reject inserting a tombstoned match_id into agg.team_elo.
        self.x("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.teams(id, name) VALUES (9901, 'Guard FC') ON CONFLICT DO NOTHING")
        run_id = self.x("INSERT INTO agg.power_runs(kind, method_version, status) VALUES ('elo', 'test', 'published') RETURNING id").fetchone()[0]
        self.x("INSERT INTO ops.archive_removals(kind, id, season_id) VALUES ('match', 888881, 2020) ON CONFLICT DO NOTHING")
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.x("""
                INSERT INTO agg.team_elo(match_id, team_id, season_id, kickoff_at, elo_before, elo_after, expected, result, run_id)
                VALUES (888881, 9901, 2025, now(), 1500, 1510, 0.5, 1, %s)
            """, (run_id,))
        # Non-tombstoned match inserts cleanly.
        self.x("""
            INSERT INTO agg.team_elo(match_id, team_id, season_id, kickoff_at, elo_before, elo_after, expected, result, run_id)
            VALUES (888882, 9901, 2025, now(), 1500, 1510, 0.5, 1, %s)
        """, (run_id,))
        self.x("DELETE FROM agg.team_elo WHERE match_id = 888882")
        self.x("DELETE FROM ops.archive_removals WHERE kind = 'match' AND id = 888881")

    def test_GH175_version_totals_o1_counter_and_incremental_refresh_editions(self):
        # Counter table exists and matches sum(version) across INSERT, UPDATE, DELETE.
        self.assertIsNotNone(self.x("SELECT to_regclass('ops.version_totals')").fetchone()[0])
        def check_equal():
            expected = self.x("SELECT coalesce(sum(version), 0)::bigint FROM ops.resource_versions").fetchone()[0]
            actual = self.x("SELECT total FROM ops.version_totals WHERE id = 1").fetchone()[0]
            self.assertEqual(actual, expected)

        check_equal()
        self.x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('home', 991, 3)")
        check_equal()
        self.x("UPDATE ops.resource_versions SET version = version + 5 WHERE resource_kind = 'home' AND resource_id = 991")
        check_equal()
        self.x("DELETE FROM ops.resource_versions WHERE resource_kind = 'home' AND resource_id = 991")
        check_equal()

        # ops.refresh_editions(integer[]) exists alongside zero-arg ops.refresh_editions().
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.refresh_editions(integer[])')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.refresh_editions()')").fetchone()[0])
        # Calling incremental refresh with empty array is a fast no-op.
        self.assertEqual(self.x("SELECT ops.refresh_editions(ARRAY[]::integer[])").fetchone()[0], 0)

    def test_GH176_hot_table_reloptions_fetch_jobs_index_and_calculator_noop_skip(self):
        # Superseded fetch_jobs_pending index removed.
        idx = self.x("SELECT 1 FROM pg_indexes WHERE schemaname = 'ops' AND indexname = 'fetch_jobs_pending'").fetchone()
        self.assertIsNone(idx, "superseded ops.fetch_jobs_pending index must be dropped")
        # Hot tables have tuned reloptions.
        for schema, table in (
            ("agg", "player_season_stats"),
            ("agg", "team_season_stats"),
            ("ops", "fetch_jobs"),
            ("ops", "resource_versions"),
        ):
            opts = self.x(
                "SELECT reloptions FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s",
                (schema, table),
            ).fetchone()[0]
            with self.subTest(table=f"{schema}.{table}"):
                self.assertTrue(opts, f"{schema}.{table} must have storage/autovacuum reloptions")

        # Calculator SQL contains IS DISTINCT FROM guard so identical rows are not rewritten.
        from vega import calculator
        self.assertIn("IS DISTINCT FROM", calculator.PLAYER_SQL)
        self.assertIn("IS DISTINCT FROM", calculator.TEAM_SQL)
        self.assertIn("IS DISTINCT FROM", calculator.STANDINGS_SQL)

    def test_GH178_purge_old_fetch_log_partitions_and_store_memoization(self):
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.purge_old_fetch_log(integer)')").fetchone()[0])
        old_dt = datetime(2020, 1, 15, tzinfo=timezone.utc)
        now_dt = datetime.now(timezone.utc)
        self.x("SELECT ops.ensure_fetch_log_partition(%s)", (old_dt,))
        self.x("SELECT ops.ensure_fetch_log_partition(%s)", (now_dt,))
        self.assertIsNotNone(self.x("SELECT to_regclass('ops.fetch_log_202001')").fetchone()[0])
        dropped = self.x("SELECT ops.purge_old_fetch_log(3)").fetchone()[0]
        self.assertGreaterEqual(dropped, 1)
        self.assertIsNone(self.x("SELECT to_regclass('ops.fetch_log_202001')").fetchone()[0])
        cur_part = "ops.fetch_log_" + now_dt.strftime("%Y%m")
        self.assertIsNotNone(self.x("SELECT to_regclass(%s)", (cur_part,)).fetchone()[0])

        # Store.log_fetch memoizes ensure_fetch_log_partition per month.
        from vega.store import Store
        store = Store(self.db)
        self.assertTrue(hasattr(store, "_fetch_log_months"), "Store should memoize ensured fetch_log months")

    def test_GH183_migrate_enforces_lock_timeout(self):
        from vega import store

        # Verify store.migrate() sets lock_timeout inside migration transactions (check behavior against a real lock).
        with tempfile.TemporaryDirectory() as tmp:
            # Create a fake blocked migration in a fresh cloned DB? Simpler: check lock_timeout during a held lock
            # on ops.schema_migrations using a separate connection.
            blocker = psycopg.connect(DSN)
            self.addCleanup(blocker.close)
            blocker.execute("LOCK TABLE ops.schema_migrations IN ACCESS EXCLUSIVE MODE")
            try:
                self.db.execute("SET statement_timeout = '10s'")
                started = time.monotonic()
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    store.migrate(self.db)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 8.0, f"migrate should fail fast on lock_timeout=3s, took {elapsed:.1f}s")
            finally:
                self.db.execute("RESET statement_timeout")
                blocker.rollback()

    def test_GH184_archive_seasons_function_prunes_non_archive_match_events(self):
        defn = self.x("SELECT pg_get_functiondef('agg.refresh_archive_seasons()'::regprocedure)").fetchone()[0]
        self.assertIn("season_id <= 2020", defn)


if __name__ == "__main__":
    unittest.main()
