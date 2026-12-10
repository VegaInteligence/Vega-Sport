"""Site-speed BDD & precomputation optimisations (GH #304 / #179 / #153), written before the code.

Failure modes documented in docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md (SITE-SPEED-1, SITE-SPEED-2).
"""

import os
from pathlib import Path
import sys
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
class SiteSpeedOptimisationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fresh(DSN)
        cls.x = cls.db.execute

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
        cls.db.close()

    def test_SITE_SPEED_1_partial_indexes_and_season_finished_matches_view(self):
        indexes = {
            row[0]
            for row in self.x(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'core' AND tablename = 'matches'"
            ).fetchall()
        }
        for name in (
            "matches_finished_season_edition_kickoff",
            "matches_upcoming_home",
            "matches_upcoming_away",
        ):
            self.assertIn(name, indexes, f"missing partial index core.{name}")
        self.assertIsNotNone(self.x("SELECT to_regclass('api.season_finished_matches')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regclass('api.dirty_editions')").fetchone()[0])
        # vega_read has SELECT on the new views.
        for view in ("api.season_finished_matches", "api.dirty_editions", "api.edition_table_form", "api.club_season_directory"):
            can_read = self.x("SELECT has_table_privilege('vega_read', %s, 'SELECT')", (view,)).fetchone()[0]
            self.assertTrue(can_read, f"vega_read must have SELECT on {view}")

    def test_SITE_SPEED_2_precomputed_tables_triggers_and_incremental_refresh(self):
        # Precomputed tables and refresh functions exist.
        self.assertIsNotNone(self.x("SELECT to_regclass('agg.edition_table_form')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regclass('agg.club_season_directory')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.refresh_edition_table_form(integer[])')").fetchone()[0])
        self.assertIsNotNone(self.x("SELECT to_regprocedure('ops.refresh_club_season_directory(integer[])')").fetchone()[0])

        # Archive removal guard triggers exist on both new tables (required by test_24h).
        for tbl in ("edition_table_form", "club_season_directory"):
            cnt = self.x("""
                SELECT count(*) FROM pg_trigger t
                JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'agg' AND c.relname = %s AND t.tgname LIKE 'archive\\_removed\\_%%' ESCAPE '\\'
                  AND NOT t.tgisinternal
            """, (tbl,)).fetchone()[0]
            self.assertGreaterEqual(cnt, 2, f"agg.{tbl} must carry archive removal guard triggers")

        # Direct INSERT into core.matches marks edition dirty; ops.refresh_editions() drains dirty and populates precomputed tables.
        self.x("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.countries(code) VALUES ('FRA') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competitions(id, name, country_code, kind) VALUES (8801, 'Speed League', 'FRA', 'league') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('competition', 'pitchapi', 'l_3FJFUl', 8801) ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label, is_current) VALUES (8801, 8801, 2025, '2025/2026', true) ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.teams(id, name, country_code) VALUES (8811, 'Speed Alpha', 'FRA'), (8812, 'Speed Beta', 'FRA') ON CONFLICT DO NOTHING")
        self.x("INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('team', 'pitchapi', 't_spd001', 8811), ('team', 'pitchapi', 't_spd002', 8812) ON CONFLICT DO NOTHING")
        self.x("DELETE FROM ops.dirty_editions WHERE competition_season_id = 8801")
        try:
            self.x("""
                INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date, kickoff_at)
                VALUES (880101, 8801, 2025, 'pitchapi', 'finished', 8811, 8812, 3, 1, DATE '2026-10-01', TIMESTAMPTZ '2026-10-01T19:00:00Z')
            """)
            dirty = self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 8801").fetchone()[0]
            self.assertEqual(dirty, 1, "direct core.matches insert must mark edition dirty in ops.dirty_editions")

            self.x("SELECT ops.refresh_editions(ARRAY[8801])")
            self.assertEqual(self.x("SELECT count(*) FROM ops.dirty_editions WHERE competition_season_id = 8801").fetchone()[0], 0)

            form_rows = self.x("""
                SELECT team_id, played, points, goals_for, goals_against, rank, streak
                FROM api.edition_table_form WHERE competition_season_id = 8801 ORDER BY rank
            """).fetchall()
            self.assertEqual(form_rows, [
                ("t_spd001", 1, 3, 3, 1, 1, 1),
                ("t_spd002", 1, 0, 1, 3, 2, 0),
            ])

            dir_rows = self.x("""
                SELECT team_id, match_count, rec_played, rec_won, home_won, away_lost
                FROM api.club_season_directory WHERE competition_season_id = 8801 ORDER BY team_id
            """).fetchall()
            self.assertEqual(dir_rows, [
                ("t_spd001", 1, 1, 1, 1, 0),
                ("t_spd002", 1, 1, 0, 0, 1),
            ])
        finally:
            self.x("DELETE FROM core.matches WHERE id = 880101")
            self.x("SELECT ops.refresh_editions(ARRAY[8801])")
            self.x("DELETE FROM core.competition_seasons WHERE id = 8801")
            self.x("DELETE FROM core.provider_ids WHERE entity_id IN (8801, 8811, 8812)")
            self.x("DELETE FROM core.competitions WHERE id = 8801")
            self.x("DELETE FROM core.teams WHERE id IN (8811, 8812)")


if __name__ == "__main__":
    unittest.main()
