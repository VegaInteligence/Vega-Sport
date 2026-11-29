"""GH #305 / VI-182: SQL indexes, set-based age/value filter views, EXPLAIN buffer bounds,
and exact parity with api.player_replacement_facts (written before migration 190).
"""

import os
from pathlib import Path
import sys
import unittest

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


@required(DSN and psycopg, "requires a local test DB (VEGA_V2_AGG_TEST_DSN / VEGA_V2_TEST_DSN) and psycopg")
class ReplacementPerformanceMigrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from vega.store import Store

        cls.db = fresh(DSN)
        with cls.db.transaction():
            Store(cls.db).season("2026/2027")
            cls.db.execute(
                """INSERT INTO core.seasons(id, label)
                   SELECT y, y::text || '/' || (y + 1)::text FROM generate_series(1850, 2020) y
                   ON CONFLICT DO NOTHING"""
            )
            for i in range(1, 31):
                cls.db.execute("INSERT INTO core.competitions(id, name, kind) VALUES (%s, %s, 'league') ON CONFLICT DO NOTHING", (i, f"L{i}"))
                cls.db.execute("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (%s, %s, 2026, '2026/2027') ON CONFLICT DO NOTHING", (i, i))
            cls.db.execute(
                """INSERT INTO core.players(id, name, birth_date)
                   SELECT g, 'P' || g, CASE WHEN g % 3 = 0 THEN NULL ELSE date '1990-01-01' + (g % 5000) END
                   FROM generate_series(1, 5000) g"""
            )
            cls.db.execute(
                """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id)
                   SELECT 'player', 'transfermarkt', (100000 + g)::text, g FROM generate_series(1, 3500) g"""
            )
            cls.db.execute(
                """INSERT INTO core.provider_players(provider, provider_key, birth_date, read_on)
                   SELECT 'transfermarkt', (100000 + g)::text, date '1996-01-01' + (g % 4000), current_date
                   FROM generate_series(1, 3500) g"""
            )
            cls.db.execute(
                """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, quarantined_at, quarantine_reason)
                   SELECT 'player', 'transfermarkt', (100000 + g)::text, g, 'exact',
                          CASE WHEN g % 250 = 0 THEN now() END,
                          CASE WHEN g % 250 = 0 THEN 'conflict' END
                   FROM generate_series(1, 3500) g"""
            )
            cls.db.execute(
                """INSERT INTO core.player_market_values(player_id, valued_at, value_eur, source, as_of, absent_since)
                   SELECT g, date '2025-01-01' + (k * 90), (1000000 * ((g + k) % 100 + 1))::bigint, 'transfermarkt', current_date,
                          CASE WHEN k = 4 AND g % 10 = 0 THEN date '2026-02-01' END
                   FROM generate_series(1, 3500) g, generate_series(1, 4) k"""
            )
            cls.db.execute("INSERT INTO agg.embedding_models(season_id, version, players, statistics, variance_kept) VALUES (2026, 'v1', 5000, 30, 0.85)")
            cls.db.execute(
                """INSERT INTO agg.player_embeddings(season_id, player_id, minutes, women, e1,e2,e3,e4,e5,e6,e7,e8,e9,e10)
                   SELECT 2026, g, 900, false, (g%97)/10.0, (g%89)/10.0, (g%83)/10.0, (g%79)/10.0, (g%73)/10.0,
                          (g%71)/10.0, (g%67)/10.0, (g%61)/10.0, (g%59)/10.0, (g%53)/10.0
                   FROM generate_series(1, 5000) g"""
            )
            cls.db.execute(
                """INSERT INTO agg.player_grade_editions(season_id, competition_season_id, player_id, grade_count, grade_minutes, zm_sum)
                   SELECT 2026, ((g + k) % 30) + 1, g, 8, 720, 400.0
                   FROM generate_series(1, 5000) g, generate_series(0, 2) k"""
            )
        cls.db.execute("VACUUM ANALYZE")

    @classmethod
    def tearDownClass(cls):
        for schema in ("api", "ops", "agg", "core"):
            cls.db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        cls.db.close()

    def test_gh305_f_indexes_views_grants_and_data_version_tracking(self):
        indexes = {
            r[0]
            for r in self.db.execute(
                """SELECT indexname FROM pg_indexes
                   WHERE (schemaname = 'agg' AND tablename = 'player_grade_editions')
                      OR (schemaname = 'ops' AND tablename = 'provider_links')
                      OR (schemaname = 'core' AND tablename = 'player_market_values')"""
            ).fetchall()
        }
        for name in (
            "player_grade_editions_season_player",
            "provider_links_quarantined_key",
            "provider_links_quarantined_entity",
            "player_market_values_tm_active",
        ):
            self.assertIn(name, indexes, f"missing index {name}")

        # Both set-based views exist, are readable by vega_read (not writable), and tracked by ops.data_relations.
        for view in ("api.player_replacement_ages", "api.player_replacement_values"):
            self.assertTrue(self.db.execute("SELECT has_table_privilege('vega_read', %s, 'SELECT')", (view,)).fetchone()[0], view)
            self.assertFalse(self.db.execute("SELECT has_table_privilege('vega_read', %s, 'INSERT')", (view,)).fetchone()[0], view)
            self.assertIsNotNone(self.db.execute("SELECT relation FROM ops.data_relations WHERE relation = %s", (view,)).fetchone(), view)

        # Migration 190 is marked -- vega:online.
        mig = (ROOT / "sql" / "190_player_replacement_performance.sql").read_text(encoding="utf-8")
        self.assertRegex(mig, r"(?m)^-- vega:online[ \t]*$")

    def test_gh305_e_exact_parity_with_player_replacement_facts(self):
        age_diffs = self.db.execute(
            """SELECT count(*) FROM api.player_replacement_facts f
               FULL JOIN api.player_replacement_ages a USING (season_id, player_key)
               WHERE f.season_id = 2026 AND (f.age IS DISTINCT FROM a.age)"""
        ).fetchone()[0]
        self.assertEqual(age_diffs, 0)

        val_diffs = self.db.execute(
            """SELECT count(*) FROM api.player_replacement_facts f
               LEFT JOIN api.player_replacement_values v
                 ON v.season_id = f.season_id AND v.player_key = f.player_key
               WHERE f.season_id = 2026 AND (f.value_eur IS DISTINCT FROM v.value_eur)"""
        ).fetchone()[0]
        self.assertEqual(val_diffs, 0)

    def test_gh305_e_and_f_explain_plans_use_new_index_and_bounded_buffers(self):
        # 1. Lookup of 40 players in api.player_replacement_facts must use player_grade_editions_season_player.
        plan = "\n".join(
            line for (line,) in self.db.execute(
                """EXPLAIN (ANALYZE, BUFFERS)
                   SELECT n.player_key, x.grade
                   FROM (SELECT 2026::smallint AS season_id, k AS player_key FROM unnest(%s::int[]) k) n
                   CROSS JOIN LATERAL (
                     SELECT * FROM api.player_replacement_facts v
                     WHERE v.season_id = n.season_id AND v.player_key = n.player_key OFFSET 0
                   ) x""",
                (list(range(2, 42)),),
            ).fetchall()
        )
        self.assertIn("player_grade_editions_season_player", plan)

        # 2. Filtered replacement gate on 5,000 players + 170 seasons stays well under 5,000 buffers.
        squares = "+".join(f"power(o.e{i}-me.e{i},2)" for i in range(1, 11))
        plan_both = self.db.execute(
            f"""EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
                WITH me AS (SELECT * FROM api.player_embedding_vectors WHERE season_id = 2026::smallint AND player_key = 1),
                     d AS (SELECT o.season_id, o.player_key, sqrt({squares}) AS distance
                           FROM api.player_embedding_vectors o
                           JOIN me ON o.season_id = me.season_id AND o.women = me.women AND o.player_key <> me.player_key),
                     m AS (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY distance) AS median, count(*)::int AS players FROM d),
                     c AS MATERIALIZED (SELECT d.season_id, d.player_key, d.distance FROM d CROSS JOIN m WHERE d.distance < m.median),
                     f AS MATERIALIZED (
                       SELECT c.season_id, c.player_key, c.distance FROM c
                       JOIN api.player_replacement_ages a ON a.season_id = 2026::smallint AND a.player_key = c.player_key AND a.age <= 25
                       JOIN api.player_replacement_values v ON v.season_id = 2026::smallint AND v.player_key = c.player_key AND v.value_eur <= 50000000
                     ),
                     n AS (SELECT * FROM f ORDER BY distance, player_key LIMIT 300)
                SELECT n.player_key, n.distance, m.median, m.players, (SELECT count(*)::int FROM f) AS matched
                FROM m LEFT JOIN n ON true ORDER BY n.distance, n.player_key"""
        ).fetchone()[0][0]["Plan"]
        buffers = plan_both.get("Shared Hit Blocks", 0) + plan_both.get("Shared Read Blocks", 0)
        self.assertLess(buffers, 5000, f"expected bounded buffers (<5000), got {buffers}")


if __name__ == "__main__":
    unittest.main()
