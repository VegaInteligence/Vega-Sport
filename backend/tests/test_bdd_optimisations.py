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
        # Counter table and lock-free ops.version_total() / compact_version_totals() match sum(version) across INSERT, UPDATE, DELETE.
        self.assertIsNotNone(self.x("SELECT to_regclass('ops.version_totals')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regclass('ops.version_deltas')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.version_total()')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.compact_version_totals()')").fetchone()[0])

        def check_equal():
            expected = self.x("SELECT coalesce(sum(version), 0)::bigint FROM ops.resource_versions").fetchone()[0]
            actual = self.x("SELECT ops.version_total()").fetchone()[0]
            self.assertEqual(actual, expected)

        check_equal()
        self.x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('home', 991, 3)")
        check_equal()
        self.x("UPDATE ops.resource_versions SET version = version + 5 WHERE resource_kind = 'home' AND resource_id = 991")
        check_equal()
        self.x("SELECT ops.compact_version_totals()")
        self.assertEqual(self.x("SELECT count(*) FROM ops.version_deltas").fetchone()[0], 0)
        check_equal()
        self.x("DELETE FROM ops.resource_versions WHERE resource_kind = 'home' AND resource_id = 991")
        check_equal()
        self.x("SELECT ops.compact_version_totals()")
        check_equal()

        # ops.refresh_editions(integer[]) exists alongside zero-arg ops.refresh_editions().
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.refresh_editions(integer[])')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.refresh_editions()')").fetchone()[0])
        # Calling incremental refresh with empty array is a fast no-op.
        self.assertEqual(self.x("SELECT ops.refresh_editions(ARRAY[]::integer[])").fetchone()[0], 0)

    def test_GH175_concurrent_resource_versions_no_deadlock_on_version_totals(self):
        # Codex P1 on PR #302: concurrent writers updating ops.resource_versions rows in overlapping sets must not
        # deadlock on a singleton ops.version_totals row lock.
        self.x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('competition_season', 7701, 1), ('home', 7702, 1) ON CONFLICT DO NOTHING")
        c1 = psycopg.connect(DSN, autocommit=False)
        c2 = psycopg.connect(DSN, autocommit=False)
        self.addCleanup(c1.close)
        self.addCleanup(c2.close)
        c1.execute("SET statement_timeout = '5s'")
        c2.execute("SET statement_timeout = '5s'")
        errors = []
        c2_started = threading.Event()

        def worker_c2():
            try:
                c2_started.set()
                c2.execute("UPDATE ops.resource_versions SET version = version + 1 WHERE resource_kind = 'home' AND resource_id = 7702")
                time.sleep(0.3)
                c2.commit()
            except BaseException as exc:
                errors.append(exc)
                c2.rollback()

        try:
            c1.execute("UPDATE ops.resource_versions SET version = version + 1 WHERE resource_kind = 'competition_season' AND resource_id = 7701")
            t = threading.Thread(target=worker_c2)
            t.start()
            c2_started.wait(timeout=2.0)
            time.sleep(0.15)
            c1.execute("UPDATE ops.resource_versions SET version = version + 1 WHERE resource_kind = 'home' AND resource_id = 7702")
            c1.commit()
            t.join(timeout=6.0)
            self.assertFalse(t.is_alive(), "concurrent writer hung")
            self.assertEqual(errors, [], f"concurrent resource_versions writer failed: {errors}")
        finally:
            self.x("DELETE FROM ops.resource_versions WHERE (resource_kind = 'competition_season' AND resource_id = 7701) OR (resource_kind = 'home' AND resource_id = 7702)")

    def test_GH175_full_refresh_drains_dirty_first_and_family_state_watermark_marks_dirty(self):
        # Codex P2 #3 on PR #302: ops.refresh_editions must drain ops.dirty_editions BEFORE reading scoped_matches
        # so concurrent dirty markers committed during a full refresh are never wiped afterward.
        defn = self.x("SELECT pg_get_functiondef('ops.refresh_editions(integer[])'::regprocedure)").fetchone()[0]
        del_pos = defn.find("DELETE FROM ops.dirty_editions")
        cte_pos = defn.find("WITH scoped_matches AS")
        self.assertGreater(del_pos, 0, "expected DELETE FROM ops.dirty_editions in ops.refresh_editions")
        self.assertGreater(cte_pos, 0, "expected WITH scoped_matches AS in ops.refresh_editions")
        self.assertLess(del_pos, cte_pos, "DELETE FROM ops.dirty_editions must execute before WITH scoped_matches AS")

        # Codex P2 #4 on PR #302: advancing ops.family_state.last_success_at without bumping ops.resource_versions
        # (unchanged-fingerprint fetch) must still mark the match's edition dirty so agg.editions.retrieved_at updates.
        from vega.worker import publish

        t0 = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 11, 29, 10, 10, 0, tzinfo=timezone.utc)
        self.x("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competitions(id, name, kind) VALUES (7710, 'Watermark League', 'league') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (7710, 7710, 2025, '2025/2026', true) ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.teams(id, name) VALUES (7711, 'WM Home'), (7712, 'WM Away') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, match_date) VALUES (77101, 7710, 2025, 'pitchapi', 'finished', 7711, 7712, DATE '2026-11-28') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO ops.family_state(match_id, family, status, last_success_at, last_attempt_at) VALUES (77101, 'summary', 'ok', %s, %s) ON CONFLICT (match_id, family) DO UPDATE SET last_success_at = EXCLUDED.last_success_at", (t0, t0))
        self.x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('competition_season', 7710, 1) ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1")
        try:
            publish(self.db, t0, force=True)
            self.assertEqual(
                self.x("SELECT retrieved_at FROM agg.editions WHERE competition_season_id = 7710").fetchone()[0],
                t0,
            )
            self.assertEqual(self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 7710").fetchone()[0], 0)

            # Unchanged-fingerprint fetch: ONLY last_success_at advances, NO resource_versions bump for edition 7710.
            self.x("UPDATE ops.family_state SET last_success_at = %s, last_attempt_at = %s WHERE match_id = 77101 AND family = 'summary'", (t1, t1))
            self.assertEqual(
                self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 7710").fetchone()[0],
                1,
                "advancing ops.family_state.last_success_at must mark the edition dirty",
            )
            # Trigger an incremental publish via an unrelated resource bump.
            self.x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('home', 7719, 1) ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1")
            publish(self.db, t1, force=False)
            self.assertEqual(
                self.x("SELECT retrieved_at FROM agg.editions WHERE competition_season_id = 7710").fetchone()[0],
                t1,
                "incremental publish must advance agg.editions.retrieved_at after watermark-only fetch",
            )
        finally:
            self.x("DELETE FROM ops.resource_versions WHERE (resource_kind = 'home' AND resource_id = 7719) OR (resource_kind = 'competition_season' AND resource_id = 7710)")
            self.x("DELETE FROM ops.family_state WHERE match_id = 77101")
            self.x("DELETE FROM core.matches WHERE id = 77101")
            self.x("DELETE FROM agg.editions WHERE competition_season_id = 7710")
            self.x("DELETE FROM core.competition_seasons WHERE id = 7710")
            self.x("DELETE FROM core.competitions WHERE id = 7710")
            self.x("DELETE FROM core.teams WHERE id IN (7711, 7712)")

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
        # Codex P1 on PR #302: agg.refresh_archive_seasons() must dynamically prune to actual archive seasons
        # without dropping post-2020 archive goal counts (e.g. 2021/2022 competitions PitchAPI lacks).
        defn = self.x("SELECT pg_get_functiondef('agg.refresh_archive_seasons()'::regprocedure)").fetchone()[0]
        self.assertNotIn("season_id <= 2020", defn, "must not hardcode a 2020 cutoff")
        self.assertIn("archive_seasons", defn)
        self.assertIn("m.season_id = e.season_id", defn)

        from vega.store import Store
        Store(self.db).season("2021/2022")
        Store(self.db).season("2025/2026")
        self.x("INSERT INTO core.competitions(id, name, kind) VALUES (7720, 'Post2020 Archive Cup', 'league') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, archive_key) VALUES (7721, 7720, 2021, '2021/2022', 'test_post2020') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (7725, 7720, 2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.teams(id, name) VALUES (7721, 'Arc Home'), (7722, 'Arc Away') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, archive_key) VALUES (77201, 7721, 2021, 'openfootball', 'finished', 7721, 7722, 2, 0, DATE '2021-09-10', 'r:test_post2020:1') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date) VALUES (77205, 7725, 2025, 'pitchapi', 'finished', 7721, 7722, 1, 0, DATE '2025-09-10') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.match_events(season_id, match_id, seq, event_type, team_id, minute) VALUES (2021, 77201, 1, 'goal', 7721, 12), (2021, 77201, 2, 'goal', 7721, 55), (2025, 77205, 1, 'goal', 7721, 30)")
        try:
            self.x("SELECT agg.refresh_archive_seasons()")
            row_2021 = self.x("SELECT goal_matches, goal_events FROM agg.archive_seasons WHERE season_id = 2021").fetchone()
            self.assertEqual(row_2021, (1, 2), "post-2020 archive goal counts must be preserved")
            row_2025 = self.x("SELECT 1 FROM agg.archive_seasons WHERE season_id = 2025").fetchone()
            self.assertIsNone(row_2025, "non-archive PitchAPI season must not appear in agg.archive_seasons")
        finally:
            self.x("DELETE FROM core.match_events WHERE match_id IN (77201, 77205)")
            self.x("DELETE FROM core.matches WHERE id IN (77201, 77205)")
            self.x("DELETE FROM core.competition_seasons WHERE id IN (7721, 7725)")
            self.x("DELETE FROM core.competitions WHERE id = 7720")
            self.x("DELETE FROM core.teams WHERE id IN (7721, 7722)")
            self.x("SELECT agg.refresh_archive_seasons()")


if __name__ == "__main__":
    unittest.main()
