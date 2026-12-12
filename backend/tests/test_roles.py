"""Database roles (017_roles.sql): each component reaches only its own schemas."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from urllib.parse import urlparse
from template_base import fresh

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import psycopg
except ImportError:
    psycopg = None
DSN = os.environ.get("VEGA_V2_ROLES_TEST_DSN")


@unittest.skipUnless(DSN and psycopg, "requires disposable local roles DB and psycopg")
class RolesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from vega.store import Store

        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_roles_test":
            raise RuntimeError("dedicated local roles DB required")
        cls.db = fresh(DSN)
        cls.Store = Store

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("RESET ROLE")
        cls.db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        cls.db.close()

    def as_role(self, role):
        self.db.execute(f"SET ROLE {role}")
        self.addCleanup(self.db.execute, "RESET ROLE")

    def denied(self, sql):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with self.db.transaction():
                self.db.execute(sql)

    def test_collect_writes_core_and_ops_and_creates_partitions(self):
        self.as_role("vega_collect")
        store = self.Store(self.db)
        with self.db.transaction():
            self.assertEqual(store.season("2027/2028"), 2027)
            store.season("1999/2000")
        names = {r[0] for r in self.db.execute("SELECT relname FROM pg_class WHERE relname LIKE 'shots_%'")}
        self.assertTrue({"shots_s2027", "shots_archive"} <= names)
        self.assertEqual(
            self.db.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname='shots_s2027'").fetchone()[0],
            "postgres",
        )
        store.log_attempt(
            "calendar",
            {"fetched_at": datetime(2027, 3, 4, tzinfo=timezone.utc), "status": 200, "error_code": None, "request_id": None, "duration_ms": 5},
            target_date=datetime(2027, 3, 4).date(),
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.fetch_log_202703").fetchone()[0], 1)
        self.denied("SELECT 1 FROM agg.team_season_stats")
        self.denied("CREATE TABLE core.intruder(id integer)")

    def test_collect_publishes_incrementally_without_reading_agg_editions(self):
        from vega.worker import PUBLISH_EVERY, publish

        t0 = datetime(2028, 9, 10, 18, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + PUBLISH_EVERY
        self.db.execute(
            "UPDATE ops.publication SET generation = 0, source_version = 0, published_at = %s",
            (t0 - PUBLISH_EVERY,),
        )
        try:
            self.as_role("vega_collect")
            self.denied("SELECT 1 FROM agg.editions LIMIT 1")
            store = self.Store(self.db)
            with self.db.transaction():
                season = store.season("2028/2029")
            self.db.execute(
                "INSERT INTO core.competitions(id, name, kind) VALUES (8801, 'Role Publish League', 'league') ON CONFLICT DO NOTHING"
            )
            self.db.execute(
                "INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) "
                "VALUES (8801, 8801, %s, '2028/2029', true) ON CONFLICT DO NOTHING",
                (season,),
            )
            self.db.execute(
                "INSERT INTO core.teams(id, name) VALUES (8801, 'Role Home'), (8802, 'Role Away') ON CONFLICT DO NOTHING"
            )
            self.db.execute(
                "INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, "
                "home_score, away_score, match_date, kickoff_at) "
                "VALUES (880101, 8801, %s, 'pitchapi', 'finished', 8801, 8802, 2, 1, DATE '2028-09-10', %s) ON CONFLICT DO NOTHING",
                (season, t0),
            )
            self.db.execute(
                "INSERT INTO ops.family_state(match_id, family, status, last_success_at, last_attempt_at) "
                "VALUES (880101, 'summary', 'ok', %s, %s) "
                "ON CONFLICT (match_id, family) DO UPDATE SET last_success_at = EXCLUDED.last_success_at, last_attempt_at = EXCLUDED.last_attempt_at",
                (t0, t0),
            )
            self.db.execute(
                "INSERT INTO ops.resource_versions(resource_kind, resource_id, version) "
                "VALUES ('competition_season', 8801, 1) "
                "ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1"
            )

            # First publish (generation == 0): full ops.refresh_editions() via SECURITY DEFINER without touching agg.editions directly.
            g1 = publish(self.db, t0, force=False)
            self.assertIsNotNone(g1)
            self.assertGreater(g1, 0)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 8801").fetchone()[0],
                0,
            )

            # Watermark update marks edition 8801 dirty; unrelated resource version triggers incremental publish.
            self.db.execute(
                "UPDATE ops.family_state SET last_success_at = %s, last_attempt_at = %s WHERE match_id = 880101 AND family = 'summary'",
                (t1, t1),
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 8801").fetchone()[0],
                1,
            )
            self.db.execute(
                "INSERT INTO ops.resource_versions(resource_kind, resource_id, version) "
                "VALUES ('home', 8809, 1) "
                "ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1"
            )

            g2 = publish(self.db, t1, force=False)
            self.assertEqual(g2, g1 + 1)
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 8801").fetchone()[0],
                0,
            )

            self.db.execute("RESET ROLE")
            self.assertEqual(
                self.db.execute("SELECT match_count, retrieved_at FROM agg.editions WHERE competition_season_id = 8801").fetchone(),
                (1, t1),
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM agg.edition_table_form WHERE competition_season_id = 8801").fetchone()[0],
                2,
            )
        finally:
            self.db.execute("RESET ROLE")
            self.db.execute(
                "DELETE FROM ops.resource_versions WHERE (resource_kind = 'home' AND resource_id = 8809) "
                "OR (resource_kind = 'competition_season' AND resource_id = 8801)"
            )
            self.db.execute("DELETE FROM ops.family_state WHERE match_id = 880101")
            self.db.execute("DELETE FROM ops.dirty_editions WHERE competition_season_id = 8801")
            self.db.execute("DELETE FROM core.matches WHERE id = 880101")
            self.db.execute("DELETE FROM agg.edition_table_form WHERE competition_season_id = 8801")
            self.db.execute("DELETE FROM agg.club_season_directory WHERE competition_season_id = 8801")
            self.db.execute("DELETE FROM agg.editions WHERE competition_season_id = 8801")
            self.db.execute("DELETE FROM core.competition_seasons WHERE id = 8801")
            self.db.execute("DELETE FROM core.competitions WHERE id = 8801")
            self.db.execute("DELETE FROM core.teams WHERE id IN (8801, 8802)")
            self.db.execute("UPDATE ops.publication SET generation = 0, source_version = 0")

    def test_calc_reads_core_writes_agg(self):
        self.as_role("vega_calc")
        with self.db.transaction():
            self.db.execute("INSERT INTO agg.calc_runs(kind, model_version) VALUES ('levels', 'test')")
            self.db.execute("SELECT count(*) FROM core.matches").fetchone()
        self.denied("INSERT INTO core.countries(code) VALUES ('ZZZ')")
        self.denied("INSERT INTO ops.fetch_jobs(lane, family, global_key) VALUES ('reference', 'league', 'catalogue')")

    def test_read_sees_api_only(self):
        self.as_role("vega_read")
        self.assertEqual(self.db.execute("SELECT count(*) FROM api.match_list").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT api.public_id('team', 7)").fetchone()[0], "t_v0000007")
        self.db.execute("SELECT * FROM api.publication").fetchone()
        self.denied("SELECT 1 FROM core.matches")
        self.denied("SELECT 1 FROM agg.player_season_stats")
        self.denied("SELECT 1 FROM ops.fetch_jobs")

    def test_migration_task_creates_logins_idempotently(self):
        from vega import migrate

        env = {"V2_MIGRATION_DATABASE_URL": DSN, "V2_COLLECT_PASSWORD": "pw-collect-1", "V2_READ_PASSWORD": "pw-read-1"}
        for _ in range(2):
            self.assertEqual(migrate.main(env), 0)
        rows = self.db.execute(
            """SELECT r.rolname, r.rolcanlogin, r.rolconnlimit, g.rolname FROM pg_roles r
               JOIN pg_auth_members m ON m.member = r.oid JOIN pg_roles g ON g.oid = m.roleid
               WHERE r.rolname LIKE 'vega_v2_%' ORDER BY 1"""
        ).fetchall()
        self.assertEqual(rows, [("vega_v2_collect", True, migrate.CONNECTION_LIMITS["collect"], "vega_collect"), ("vega_v2_read", True, migrate.CONNECTION_LIMITS["read"], "vega_read")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.schema_migrations").fetchone()[0], len(list((ROOT / "sql").glob("*.sql"))) - 2)

    def test_migration_task_sets_login_work_mem(self):
        from urllib.parse import urlsplit, urlunsplit
        from vega import migrate

        had_calc = bool(self.db.execute("SELECT 1 FROM pg_roles WHERE rolname = 'vega_v2_calc'").fetchone())
        env = {
            "V2_MIGRATION_DATABASE_URL": DSN,
            "V2_COLLECT_PASSWORD": "pw-collect-1",
            "V2_CALC_PASSWORD": "pw-calc-1",
            "V2_READ_PASSWORD": "pw-read-1",
        }
        try:
            self.assertEqual(migrate.main(env), 0)
            configs = dict(
                self.db.execute(
                    """SELECT rolname, rolconfig FROM pg_roles
                       WHERE rolname IN ('vega_v2_collect', 'vega_v2_calc', 'vega_v2_read') ORDER BY 1"""
                ).fetchall()
            )
            self.assertIn("work_mem=16MB", configs["vega_v2_collect"] or [])
            self.assertIn("work_mem=32MB", configs["vega_v2_calc"] or [])
            self.assertIn("work_mem=4MB", configs["vega_v2_read"] or [])
            for login in ("vega_v2_collect", "vega_v2_calc", "vega_v2_read"):
                self.assertIn("jit=off", configs[login] or [])
                self.assertIn("max_parallel_workers_per_gather=0", configs[login] or [])
            target = urlsplit(DSN)
            read_dsn = urlunsplit(target._replace(netloc=f"vega_v2_read:pw-read-1@{target.hostname}:{target.port}"))
            with psycopg.connect(read_dsn, autocommit=True) as read_conn:
                self.assertEqual(read_conn.execute("SHOW work_mem").fetchone()[0], "4MB")
                self.assertEqual(read_conn.execute("SHOW jit").fetchone()[0], "off")
                self.assertEqual(read_conn.execute("SHOW max_parallel_workers_per_gather").fetchone()[0], "0")
        finally:
            if not had_calc:
                self.db.execute("DROP ROLE IF EXISTS vega_v2_calc")

    def test_owner_url_from_the_rds_secret(self):
        from vega.migrate import owner_url

        url = owner_url({"V2_DB_HOST": "h.example", "V2_DB_NAME": "vega_v2", "V2_DB_USER": "vega_owner", "V2_DB_PASSWORD": "p@ss/w:rd"})
        self.assertEqual(url, "postgresql://vega_owner:p%40ss%2Fw%3Ard@h.example:5432/vega_v2?sslmode=verify-full&sslrootcert=/app/rds-ca.pem")
        self.assertIsNone(owner_url({"V2_DB_HOST": "h"}))


if __name__ == "__main__":
    unittest.main()
