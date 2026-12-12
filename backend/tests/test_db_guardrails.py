"""Anti-slop database guardrails tests (offline synthetic regressions + PG 18 live schema invariants)."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "ci"))

import db_guardrails  # noqa: E402

try:
    import psycopg
except ImportError:  # pragma: no cover - offline runs without psycopg
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")


class StaticDbGuardrailsTest(unittest.TestCase):
    """Offline tests covering M1..M5, W1..W6, and A1..A3 against live repo + synthetic regressions."""

    def test_01_live_repository_passes_all_static_guardrails(self):
        violations = db_guardrails.run_all(ROOT)
        self.assertEqual(violations, [], "\n".join(v.format() for v in violations))

    def test_02_ci_workflow_and_agent_docs_wire_db_guardrails(self):
        ci_yml = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("python3 backend/ci/db_guardrails.py", ci_yml)
        root_agents = (ROOT / "AGENTS.md").read_text()
        self.assertIn("backend/AGENTS.md", root_agents)
        self.assertIn("backend/ci/db_guardrails.py", root_agents)
        backend_agents = (ROOT / "backend/AGENTS.md").read_text()
        for marker in ("-- vega:online", "SECURITY DEFINER", "IS DISTINCT FROM", "LEFT JOIN LATERAL", "season_id"):
            self.assertIn(marker, backend_agents)

    def test_03_m1_migration_requires_positive_bounded_lock_timeout(self):
        for label, bad_sql in (
            ("missing", "ALTER TABLE core.matches ADD COLUMN demo integer;\n"),
            ("after_ddl", "ALTER TABLE core.matches ADD COLUMN demo integer;\nSET LOCAL lock_timeout = '3s';\n"),
            ("zero", "SET LOCAL lock_timeout = '0';\nALTER TABLE core.matches ADD COLUMN demo integer;\n"),
            ("too_high", "SET LOCAL lock_timeout = '30s';\nALTER TABLE core.matches ADD COLUMN demo integer;\n"),
        ):
            with self.subTest(case=label):
                rules = {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_sql)}
                self.assertIn("M1", rules)

        good_sql = "SET LOCAL lock_timeout = '3s';\nALTER TABLE core.matches ADD COLUMN demo integer;\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_good.sql", good_sql), [])

    def test_04_m2_online_migration_blocks_existing_table_ddl_but_allows_new_additive_tables(self):
        for label, bad_sql in (
            ("alter_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nALTER TABLE core.matches ADD COLUMN x int;\n"),
            ("blocking_index", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE INDEX idx_x ON core.shots(player_id);\n"),
            ("drop_existing_index", "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP INDEX core.shots_player_id;\n"),
            ("drop_existing_table", "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP TABLE agg.player_index;\n"),
            ("drop_before_recreate", "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP TABLE agg.player_index;\nCREATE TABLE agg.player_index (id int);\n"),
            ("truncate_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nTRUNCATE agg.player_index;\n"),
            ("fk_onto_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.child (mid int REFERENCES core.matches(id));\n"),
            ("if_not_exists_then_index", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE IF NOT EXISTS core.matches (id int);\nCREATE INDEX idx_m ON core.matches(id);\n"),
            ("partition_of_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE core.shots_2099 PARTITION OF core.shots FOR VALUES IN (2099);\n"),
            ("attach_existing_child", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.p (id int) PARTITION BY LIST(id);\nALTER TABLE agg.p ATTACH PARTITION core.team_seasons DEFAULT;\n"),
            ("trigger_on_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TRIGGER trg_bad BEFORE INSERT ON core.matches FOR EACH ROW EXECUTE FUNCTION core.fn();\n"),
            ("quoted_existing_table", '-- vega:online\nSET LOCAL lock_timeout=\'3s\';\nALTER TABLE "core"."matches" ADD COLUMN x int;\n'),
        ):
            with self.subTest(case=label):
                rules = {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_sql)}
                self.assertIn("M2", rules, f"expected M2 violation for {label}")

        good_additive = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE TABLE agg.new_insights (
  competition_season_id integer NOT NULL,
  team_id integer NOT NULL,
  PRIMARY KEY (competition_season_id, team_id)
) PARTITION BY LIST (competition_season_id);
CREATE TABLE agg.new_insights_2099 PARTITION OF agg.new_insights FOR VALUES IN (2099);
CREATE INDEX new_insights_team ON agg.new_insights(team_id);
CREATE TEMP TABLE scratch_tmp (id int);
CREATE INDEX scratch_tmp_idx ON scratch_tmp(id);
CREATE OR REPLACE FUNCTION core.deferred_demo() RETURNS void
LANGUAGE plpgsql AS $$ BEGIN ALTER TABLE core.matches ADD COLUMN unused int; END $$;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_additive.sql", good_additive), [])

        good_offline = "SET LOCAL lock_timeout = '3s';\nCREATE INDEX idx_matches_test ON core.matches(season_id, id);\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_offline.sql", good_offline), [])

    def test_05_m3_security_definer_requires_safe_search_path_revoke_and_grant(self):
        for label, bad_sql in (
            (
                "missing_search_path",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_bad() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_bad() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_bad() TO vega_read;\n",
            ),
            (
                "unsafe_pg_temp_first",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_bad() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_temp, pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_bad() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_bad() TO vega_read;\n",
            ),
            (
                "missing_revoke_public",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_bad() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nGRANT EXECUTE ON FUNCTION api.fn_bad() TO vega_read;\n",
            ),
            (
                "missing_grant_execute",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_bad() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_bad() FROM PUBLIC;\n",
            ),
            (
                "api_missing_vega_read",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_bad() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_bad() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_bad() TO vega_calc;\n",
            ),
            (
                "single_quoted_body_spoof",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE FUNCTION api.fn_sq() RETURNS text LANGUAGE sql SECURITY DEFINER AS 'SELECT ''SET search_path = pg_catalog''';\nREVOKE ALL ON FUNCTION api.fn_sq() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_sq() TO vega_read;\n",
            ),
        ):
            with self.subTest(case=label):
                self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_sql)})

        good_all = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_good() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_good() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.fn_good() TO vega_read;
CREATE OR REPLACE FUNCTION api.fn_to() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_to() FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA api TO vega_read;
CREATE OR REPLACE FUNCTION ops.trg_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END; $$;
REVOKE ALL ON FUNCTION ops.trg_guard() FROM PUBLIC;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_goodfn.sql", good_all), [])

    def test_06_m4_api_view_blocks_materialized_cte_and_m5_blocks_core_grant_to_vega_read(self):
        bad_view = "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE VIEW api.bad_shots AS WITH s AS MATERIALIZED (SELECT season_id FROM core.shots) SELECT * FROM s;\n"
        self.assertIn("M4", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_mat.sql", bad_view)})

        for label, bad_grant in (
            ("single_table", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON core.shots TO vega_read;\n"),
            ("multi_target", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON api.matches, core.shots TO vega_read;\n"),
            ("multi_schema", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON ALL TABLES IN SCHEMA agg, core TO vega_read;\n"),
            ("schema_usage", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT USAGE ON SCHEMA core TO vega_read;\n"),
        ):
            with self.subTest(grant=label):
                self.assertIn("M5", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_grant)})

        good_fn_grant = "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT EXECUTE ON FUNCTION core.tactical_slot(smallint, text, smallint) TO vega_read;\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_fn_grant.sql", good_fn_grant), [])

    def test_07_worker_sql_rules_w1_to_w6_catch_regressions(self):
        # W1: unscoped agg view join + agg.match_scoring missing scope predicates
        bad_w1 = 'TEAM_SQL = "SELECT * FROM core.matches m LEFT JOIN agg.team_match_stats_enriched e ON e.match_id = m.id"'
        self.assertIn("W1", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w1)})
        calc_src = (ROOT / "backend/vega/calculator.py").read_text()
        mutated_calc = calc_src.replace(
            "  WHERE ms.season_id = %(sid)s\n    AND ms.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))\n",
            "",
        )
        self.assertNotEqual(mutated_calc, calc_src)
        self.assertIn("W1", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", mutated_calc)})

        # W2: upsert without top-level WHERE IS DISTINCT FROM fails; f-string with _distinct_guard passes
        bad_w2 = 'SQL = "INSERT INTO agg.standings(id, pts) VALUES (1, 3) ON CONFLICT (id) DO UPDATE SET pts = EXCLUDED.pts"'
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w2)})
        bad_w2_set = 'SQL = "INSERT INTO agg.example AS t(id, val) VALUES (1, true) ON CONFLICT (id) DO UPDATE SET val = (t.val IS DISTINCT FROM EXCLUDED.val)"'
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w2_set)})
        good_w2 = 'SQL = f"INSERT INTO agg.example(id, val) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET val = EXCLUDED.val WHERE {_distinct_guard(\'target\', [\'val\'])}"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w2), [])

        # W3: partitioned core table without season_id fails (incl. CTE / UNION leak); season-scoped query passes!
        bad_w3 = 'SQL = "SELECT count(*) FROM core.match_actions WHERE match_id = 1"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", bad_w3)})
        bad_w3_union = 'SQL = "SELECT s.match_id FROM core.shots s UNION ALL SELECT s.match_id FROM core.shots s WHERE s.season_id = %(sid)s"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w3_union)})
        good_w3_season_only = 'SQL = "SELECT count(*) FROM core.shots WHERE %(sid)s = season_id"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w3_season_only), [])

        # W4: GROUP BY in probable._refresh_watermarks
        bad_w4 = 'def _refresh_watermarks(conn, first):\n    return conn.execute("SELECT team_id, count(*) FROM core.lineup_players GROUP BY team_id")\n'
        self.assertIn("W4", {v.rule for v in db_guardrails.check_probable_source("backend/vega/probable.py", bad_w4)})

        # W5: full-season player_percentiles GROUP BY, inverted team exclusion, ungated opta_lineup_details
        models_src = (ROOT / "backend/vega/models.py").read_text()
        mutated_models = models_src.replace('if c.get("entity") != "team":', 'if c.get("entity") == "team":')
        self.assertIn("W5", {v.rule for v in db_guardrails.check_models_source("backend/vega/models.py", mutated_models)})
        pi_src = (ROOT / "backend/vega/preview_insights.py").read_text()
        mutated_pi = pi_src.replace(" WHERE match_source = 'opta'", "")
        self.assertIn("W5", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", mutated_pi)})

        # W6: unguarded or inverted self._dirty inside _save_matches_once fails
        store_src = (ROOT / "backend/vega/store.py").read_text()
        mutated_store = store_src.replace('or live_status in ("finished", "awarded")', 'or live_status not in ("finished", "awarded")')
        self.assertIn("W6", {v.rule for v in db_guardrails.check_store_source("backend/vega/store.py", mutated_store)})

    def test_08_read_api_rules_a1_to_a3_catch_regressions_without_comment_false_positives(self):
        comment_only = """
// Replaced EXISTS(SELECT 1 FROM api.match_shots) with LATERAL
const sql = `
  SELECT 1 FROM api.matches m -- formerly FROM core.matches
  LEFT JOIN LATERAL (SELECT 1 FROM api.match_shots sh WHERE sh.match_id=m.id LIMIT 1) s ON true
  WHERE m.id = $1
`;
"""
        self.assertEqual(db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", comment_only), [])
        self.assertIn("A1", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", "const q = `SELECT EXISTS(SELECT 1 FROM api.match_shots s WHERE s.match_id=w.id)`;")})
        self.assertIn("A2", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", "const q = `SELECT id FROM core.matches WHERE season_id=$1`;")})
        self.assertIn("A2", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", "const q = `SELECT id FROM ml_shadow.forecast_issues WHERE opportunity_id=$1`;")})
        self.assertIn("A3", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/home.mjs", "async function homeVersion(r) { return 1; }")})

    def test_09_ml_shadow_guardrails_m5_w2_a2_and_worker_auto_discovery(self):
        # M5 protects ml_shadow from vega_read and protects odds/evaluation tables from vega_ml_inference/writer.
        for label, bad_sql in (
            ("vega_read_ml_table", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON ml_shadow.model_releases TO vega_read;\n"),
            ("vega_read_ml_schema", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT USAGE ON SCHEMA ml_shadow TO vega_read;\n"),
            ("inference_odds", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON core.match_odds TO vega_ml_inference;\n"),
            ("inference_eval", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON ml_shadow.forecast_benchmark_odds TO vega_ml_inference;\n"),
            ("inference_bulk_core", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON ALL TABLES IN SCHEMA core TO vega_ml_inference;\n"),
            ("inference_bulk_ml", "-- vega:online\nSET LOCAL lock_timeout='3s';\nGRANT SELECT ON ALL TABLES IN SCHEMA ml_shadow TO vega_ml_inference;\n"),
        ):
            with self.subTest(m5=label):
                self.assertIn("M5", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/240_{label}.sql", bad_sql)})

        # W2 catches unguarded ml_shadow ON CONFLICT DO UPDATE SET, but permits append-only ON CONFLICT DO NOTHING.
        bad_ml_w2 = 'SQL = "INSERT INTO ml_shadow.demo(id, val) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET val = EXCLUDED.val"'
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/ml_demo.py", bad_ml_w2)})
        good_ml_append = 'SQL = "INSERT INTO ml_shadow.demo(id, val) VALUES (1, 2) ON CONFLICT (id) DO NOTHING"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/ml_demo.py", good_ml_append), [])

        # Worker auto-discovery scans newly created modules under backend/vega/ without manual registration.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            ml_file = tmp_root / "backend/vega/ml_brand_new.py"
            ml_file.parent.mkdir(parents=True, exist_ok=True)
            ml_file.write_text(
                'Q1 = "SELECT * FROM core.shots WHERE match_id = 1"\n'
                'Q2 = "INSERT INTO ml_shadow.demo(id, v) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET v = EXCLUDED.v"\n'
                'Q3 = "SELECT * FROM agg.team_match_stats_enriched"\n',
                encoding="utf-8",
            )
            found_rules = {v.rule for v in db_guardrails.check_worker_files(tmp_root)}
            self.assertEqual(found_rules, {"W1", "W2", "W3"})

        # Legacy allowlist stays frozen: never exempts W1, calculator, preview_insights, or any ml_/shadow module.
        for path, rules in db_guardrails.LEGACY_WORKER_SQL_ALLOWLIST.items():
            self.assertNotIn("W1", rules, f"W1 must never be allowlisted ({path})")
            self.assertFalse(Path(path).name.startswith("ml_"), f"ml_* modules must never be allowlisted ({path})")
            self.assertNotIn("shadow", path, f"shadow modules must never be allowlisted ({path})")
            self.assertNotIn(path, ("backend/vega/calculator.py", "backend/vega/preview_insights.py"))


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class LiveSchemaGuardrailsTest(unittest.TestCase):
    """Authoritative PG 18 catalog invariants over the full migrated schema."""

    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
            raise RuntimeError("dedicated local agg DB required")
        from template_base import fresh

        cls.db = fresh(DSN)
        cls.addClassCleanup(cls._drop, cls.db)

    @staticmethod
    def _drop(db):
        db.execute("DROP SCHEMA IF EXISTS ml_shadow,api,ops,agg,core CASCADE")
        db.close()

    def test_1_every_security_definer_function_pins_safe_search_path(self):
        rows = self.db.execute(
            """SELECT n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
                      coalesce(p.proconfig, ARRAY[]::text[])
               FROM pg_proc p
               JOIN pg_namespace n ON n.oid = p.pronamespace
               WHERE n.nspname IN ('api', 'agg', 'core', 'ops', 'ml_shadow')
                 AND p.prosecdef IS TRUE
               ORDER BY 1"""
        ).fetchall()
        bad = []
        for fn, cfg in rows:
            sp_entries = [entry.split("=", 1)[1] for entry in cfg if entry.startswith("search_path=")]
            if not sp_entries or not db_guardrails.is_safe_search_path(sp_entries[-1]):
                bad.append((fn, cfg))
        self.assertEqual(bad, [], f"SECURITY DEFINER functions with missing or unsafe search_path: {bad}")

    def test_2_every_api_view_and_fn_is_readable_by_vega_read_and_definer_safe(self):
        views = [
            r[0]
            for r in self.db.execute(
                "SELECT viewname FROM pg_views WHERE schemaname = 'api' ORDER BY viewname"
            ).fetchall()
        ]
        self.assertGreater(len(views), 100, "expected migrated api.* views")

        failures = []
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_read")
            for vname in views:
                try:
                    self.db.execute(f'SELECT * FROM api."{vname}" LIMIT 0').fetchall()
                except Exception as exc:
                    failures.append(f"api.{vname}: {exc}")
        self.assertEqual(failures, [], "api.* views unreadable by vega_read:\n" + "\n".join(failures))

        view_funcs = self.db.execute(
            """SELECT DISTINCT
                 pn.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')' AS fn,
                 p.provolatile::text,
                 p.prosecdef,
                 has_function_privilege('vega_read', p.oid, 'EXECUTE') AS can_exec,
                 pg_get_functiondef(p.oid) AS def_sql
               FROM pg_class c
               JOIN pg_namespace cn ON cn.oid = c.relnamespace AND cn.nspname = 'api' AND c.relkind = 'v'
               JOIN pg_rewrite rw ON rw.ev_class = c.oid
               JOIN pg_depend d ON d.objid = rw.oid AND d.refclassid = 'pg_proc'::regclass
               JOIN pg_proc p ON p.oid = d.refobjid AND p.prokind = 'f'
               JOIN pg_namespace pn ON pn.oid = p.pronamespace AND pn.nspname IN ('api', 'agg', 'core', 'ops', 'ml_shadow')
               ORDER BY 1"""
        ).fetchall()

        missing_exec = []
        unsafe_invoker = []
        table_read_re = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE|DELETE\s+FROM)\s+(?:core|agg|ops|ml_shadow)\.[a-z_][a-z0-9_]*\b", re.I)
        for fn, provolatile, prosecdef, can_exec, def_sql in view_funcs:
            if not can_exec:
                missing_exec.append(fn)
            if provolatile != "i" and not prosecdef:
                body = def_sql.split("\nAS ", 1)[1] if "\nAS " in def_sql else def_sql
                if table_read_re.search(db_guardrails.strip_sql_comments(body)):
                    unsafe_invoker.append(fn)

        self.assertEqual(missing_exec, [], f"Functions called by api.* views missing EXECUTE for vega_read: {missing_exec}")
        self.assertEqual(
            unsafe_invoker,
            [],
            f"Non-IMMUTABLE functions called by api.* views reading core/agg/ops without SECURITY DEFINER: {unsafe_invoker}",
        )

        unexecutable_api_fns = [
            r[0]
            for r in self.db.execute(
                """SELECT n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')'
                   FROM pg_proc p
                   JOIN pg_namespace n ON n.oid = p.pronamespace
                   JOIN pg_type t ON t.oid = p.prorettype
                   WHERE n.nspname = 'api'
                     AND p.prokind = 'f'
                     AND p.prosecdef IS TRUE
                     AND t.typname NOT IN ('trigger', 'event_trigger')
                     AND NOT has_function_privilege('vega_read', p.oid, 'EXECUTE')
                   ORDER BY 1"""
            ).fetchall()
        ]
        self.assertEqual(
            unexecutable_api_fns,
            [],
            f"api.* SECURITY DEFINER functions missing EXECUTE for vega_read: {unexecutable_api_fns}",
        )

    def test_3_every_partitioned_core_match_table_has_season_match_index(self):
        rows = self.db.execute(
            """SELECT c.relname
               FROM pg_partitioned_table pt
               JOIN pg_class c ON c.oid = pt.partrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'core'
               WHERE EXISTS (
                 SELECT 1 FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attname = 'match_id' AND NOT a.attisdropped
               )
               AND EXISTS (
                 SELECT 1 FROM pg_attribute a
                 WHERE a.attrelid = c.oid AND a.attname = 'season_id' AND NOT a.attisdropped
               )
               AND NOT EXISTS (
                 SELECT 1
                 FROM pg_index i
                 JOIN pg_attribute a1 ON a1.attrelid = c.oid AND a1.attnum = i.indkey[0] AND a1.attname = 'season_id'
                 JOIN pg_attribute a2 ON a2.attrelid = c.oid AND a2.attnum = i.indkey[1] AND a2.attname = 'match_id'
                 WHERE i.indrelid = c.oid AND i.indisvalid
               )
               ORDER BY 1"""
        ).fetchall()
        self.assertEqual([r[0] for r in rows], [], f"Partitioned core.* tables missing leading (season_id, match_id) index: {rows}")

    def test_4_ml_shadow_role_isolation_and_zero_odds(self):
        # vega_read has zero access to ml_shadow schema or any relation inside it.
        self.assertFalse(
            self.db.execute("SELECT has_schema_privilege('vega_read', 'ml_shadow', 'USAGE')").fetchone()[0]
        )
        leaked_read = self.db.execute(
            """SELECT c.relname
               FROM pg_class c
               JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'ml_shadow'
                 AND c.relkind IN ('r', 'p', 'v', 'm')
                 AND has_table_privilege('vega_read', c.oid, 'SELECT')
               ORDER BY 1"""
        ).fetchall()
        self.assertEqual(leaked_read, [], f"vega_read must not read ml_shadow relations: {leaked_read}")

        # vega_ml_inference and vega_ml_writer have zero access to bookmaker odds or evaluation tables.
        forbidden = (
            "core.match_odds",
            "core.footballdata_matches",
            "ml_shadow.match_outcomes",
            "ml_shadow.forecast_benchmark_odds",
            "ml_shadow.forecast_benchmark_predictions",
            "ml_shadow.forecast_evaluations",
        )
        for role in ("vega_ml_inference", "vega_ml_writer"):
            for tbl in forbidden:
                if self.db.execute("SELECT to_regclass(%s) IS NOT NULL", (tbl,)).fetchone()[0]:
                    self.assertFalse(
                        self.db.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, tbl)).fetchone()[0],
                        f"{role} must not have SELECT on {tbl}",
                    )


if __name__ == "__main__":
    unittest.main()
