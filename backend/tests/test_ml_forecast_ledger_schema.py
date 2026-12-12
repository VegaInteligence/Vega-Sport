"""Schema, immutability, and ZERO-ODDS role-isolation tests for 234_ml_shadow_forecast_ledger.sql."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from prerequisites import required  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")

LEDGER_TABLES = (
    "ml_shadow.forecast_opportunities",
    "ml_shadow.forecast_issues",
    "ml_shadow.forecast_attempts",
    "ml_shadow.forecast_opportunity_events",
)

EVAL_ONLY_TABLES = (
    "ml_shadow.match_outcomes",
    "ml_shadow.forecast_benchmark_odds",
    "ml_shadow.forecast_benchmark_predictions",
    "ml_shadow.forecast_evaluations",
)


class LedgerMigrationContractTest(unittest.TestCase):
    def test_234_omits_online_marker_and_declares_lock_timeout(self):
        from vega.migrate import ONLINE

        sql_text = (ROOT / "sql" / "234_ml_shadow_forecast_ledger.sql").read_text(encoding="utf-8")
        self.assertIsNone(ONLINE.search(sql_text))
        self.assertIn("SET LOCAL lock_timeout = '3s';", sql_text)
        self.assertIn("UNIQUE (opportunity_id, system_id)", sql_text)
        self.assertIn("octet_length(grid_payload) = grid_rows * grid_cols * 8", sql_text)


@required(DSN and psycopg, "requires disposable local agg DB (VEGA_V2_AGG_TEST_DSN) and psycopg")
class MlForecastLedgerSchemaPgTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
            raise RuntimeError("dedicated local agg DB required")
        from template_base import fresh

        cls.db = fresh(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("RESET ROLE")
        cls.db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        cls.db.close()

    def _assert_denied(self, role: str, sql_text: str):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with self.db.transaction():
                self.db.execute(f"SET LOCAL ROLE {role}")
                self.db.execute(sql_text)

    def test_1_zero_odds_and_role_isolation_enforced_by_database(self):
        # vega_read has zero privileges on any of the 8 new tables.
        for tbl in (*LEDGER_TABLES, *EVAL_ONLY_TABLES):
            self.assertFalse(
                self.db.execute("SELECT has_table_privilege('vega_read', %s, 'SELECT')", (tbl,)).fetchone()[0],
                f"vega_read must not read {tbl}",
            )
            self._assert_denied("vega_read", f"SELECT 1 FROM {tbl} LIMIT 1")

        # vega_ml_inference and vega_ml_writer have ZERO privileges on outcome/benchmark/eval tables!
        for role in ("vega_ml_inference", "vega_ml_writer"):
            for tbl in EVAL_ONLY_TABLES:
                for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    self.assertFalse(
                        self.db.execute("SELECT has_table_privilege(%s, %s, %s)", (role, tbl, priv)).fetchone()[0],
                        f"{role} must not have {priv} on {tbl}",
                    )
                self._assert_denied(role, f"SELECT 1 FROM {tbl} LIMIT 1")

        # vega_ml_writer has INSERT+SELECT ONLY (never UPDATE/DELETE/TRUNCATE) on the 4 ledger tables.
        for tbl in LEDGER_TABLES:
            self.assertTrue(self.db.execute("SELECT has_table_privilege('vega_ml_writer', %s, 'SELECT')", (tbl,)).fetchone()[0])
            self.assertTrue(self.db.execute("SELECT has_table_privilege('vega_ml_writer', %s, 'INSERT')", (tbl,)).fetchone()[0])
            for forbidden in ("UPDATE", "DELETE", "TRUNCATE"):
                self.assertFalse(
                    self.db.execute("SELECT has_table_privilege('vega_ml_writer', %s, %s)", (tbl, forbidden)).fetchone()[0],
                    f"vega_ml_writer must not have {forbidden} on immutable {tbl}",
                )

        # vega_ml_evaluator can read ledger tables and append to evaluation/benchmark tables (no UPDATE/DELETE).
        for tbl in LEDGER_TABLES:
            self.assertTrue(self.db.execute("SELECT has_table_privilege('vega_ml_evaluator', %s, 'SELECT')", (tbl,)).fetchone()[0])
            self.assertFalse(self.db.execute("SELECT has_table_privilege('vega_ml_evaluator', %s, 'INSERT')", (tbl,)).fetchone()[0])
        for tbl in EVAL_ONLY_TABLES:
            self.assertTrue(self.db.execute("SELECT has_table_privilege('vega_ml_evaluator', %s, 'SELECT')", (tbl,)).fetchone()[0])
            self.assertTrue(self.db.execute("SELECT has_table_privilege('vega_ml_evaluator', %s, 'INSERT')", (tbl,)).fetchone()[0])
            for forbidden in ("UPDATE", "DELETE", "TRUNCATE"):
                self.assertFalse(
                    self.db.execute("SELECT has_table_privilege('vega_ml_evaluator', %s, %s)", (tbl, forbidden)).fetchone()[0],
                    f"vega_ml_evaluator must not have {forbidden} on immutable {tbl}",
                )

    def test_2_archive_guards_and_immutability_triggers_present_on_all_tables(self):
        match_tables = (
            "ml_shadow.forecast_opportunities",
            "ml_shadow.match_outcomes",
            "ml_shadow.forecast_benchmark_odds",
            "ml_shadow.forecast_benchmark_predictions",
        )
        for tbl in match_tables:
            has_guard = self.db.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM pg_trigger
                     WHERE tgrelid = %s::regclass AND tgname = 'archive_removed_match_id' AND NOT tgisinternal
                   )""",
                (tbl,),
            ).fetchone()[0]
            self.assertTrue(has_guard, f"Missing archive_removed_match_id trigger on {tbl}")

        for tbl in (*LEDGER_TABLES, *EVAL_ONLY_TABLES):
            has_immut = self.db.execute(
                """SELECT EXISTS (
                     SELECT 1 FROM pg_trigger
                     WHERE tgrelid = %s::regclass AND tgname LIKE 'reject_%%_mutation' AND NOT tgisinternal
                   )""",
                (tbl,),
            ).fetchone()[0]
            self.assertTrue(has_immut, f"Missing immutability trigger on {tbl}")


if __name__ == "__main__":
    unittest.main()
