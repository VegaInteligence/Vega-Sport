"""Static and PostgreSQL 18 runtime anti-slop guardrails (AGENTS.md, backend/AGENTS.md, backend/ci/db_guardrails.py).

Offline tests (StaticDbGuardrailsTest):
  - Verify the real repository passes backend/ci/db_guardrails.py with zero violations.
  - Verify ci.yml runs backend/ci/db_guardrails.py in the fast Static lint job and AGENTS.md / backend/AGENTS.md document it.
  - Feed synthetic "slop code" fixtures for every rule (M1..M5, W1..W6, A1..A3) and assert each is rejected loudly.

PG 18 live schema tests (LiveSchemaGuardrailsTest, skipped without VEGA_V2_AGG_TEST_DSN):
  - Every SECURITY DEFINER function in api/agg/core/ops pins search_path in proconfig.
  - Every api.* view is selectable under SET LOCAL ROLE vega_read (0 permission errors).
  - Every non-IMMUTABLE function invoked by any api.* view that queries core/agg/ops tables is granted EXECUTE to
    vega_read AND marked SECURITY DEFINER with search_path (automatically catches agg.match_xpts_v3-class 42501 bugs).
  - Every partitioned core.* table with a match_id column has an index/PK starting with (season_id, match_id).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend/ci"))

import db_guardrails  # noqa: E402

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")


class StaticDbGuardrailsTest(unittest.TestCase):
    def test_01_live_repository_passes_all_static_guardrails(self):
        violations = db_guardrails.run_all(ROOT)
        self.assertEqual(
            violations,
            [],
            "Live repo violated DB guardrails:\n" + "\n".join(v.format() for v in violations),
        )

    def test_02_ci_workflow_and_agent_docs_wire_db_guardrails(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("python3 backend/ci/db_guardrails.py", ci)
        lint_section = ci.split("  lint:\n", 1)[1]
        self.assertIn("backend/ci/db_guardrails.py", lint_section)

        root_agents = (ROOT / "AGENTS.md").read_text()
        backend_agents = (ROOT / "backend/AGENTS.md").read_text()
        self.assertIn("backend/AGENTS.md", root_agents)
        self.assertIn("backend/ci/db_guardrails.py", root_agents)
        self.assertIn("backend/ci/db_guardrails.py", backend_agents)
        self.assertIn("IS DISTINCT FROM", backend_agents)
        self.assertIn("SECURITY DEFINER", backend_agents)

    def test_03_m1_migration_requires_lock_timeout_before_ddl(self):
        bad = "CREATE OR REPLACE VIEW api.v_bad AS SELECT 1;\n"
        rules = {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_bad.sql", bad)}
        self.assertIn("M1", rules)

        late = "CREATE OR REPLACE VIEW api.v_bad AS SELECT 1;\nSET LOCAL lock_timeout = '3s';\n"
        self.assertIn("M1", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_late.sql", late)})

        for label, disabled in (
            ("zero", "SET LOCAL lock_timeout = '0';\nALTER TABLE core.matches ADD COLUMN x int;\n"),
            ("zero_s", "SET LOCAL lock_timeout = '0s';\nCREATE OR REPLACE VIEW api.v_bad AS SELECT 1;\n"),
            ("default", "SET LOCAL lock_timeout = DEFAULT;\nCREATE OR REPLACE VIEW api.v_bad AS SELECT 1;\n"),
            ("too_high", "SET LOCAL lock_timeout = '60s';\nCREATE OR REPLACE VIEW api.v_bad AS SELECT 1;\n"),
        ):
            with self.subTest(lock_timeout=label):
                self.assertIn("M1", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", disabled)})

        good = "-- vega:online\nSET LOCAL lock_timeout = '3s';\nCREATE OR REPLACE VIEW api.v_good AS SELECT 1;\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_good.sql", good), [])

    def test_04_m2_online_migration_blocks_existing_table_ddl_but_allows_new_additive_tables(self):
        for label, bad_sql in (
            ("alter_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nALTER TABLE core.matches ADD COLUMN x int;\n"),
            ("index_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE INDEX idx_bad ON core.shots(season_id);\n"),
            ("drop_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP TABLE agg.old_tbl;\n"),
            ("truncate_existing", "-- vega:online\nSET LOCAL lock_timeout='3s';\nTRUNCATE agg.player_index;\n"),
            (
                "fk_to_existing",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.new_tbl (id int PRIMARY KEY, cs_id int REFERENCES core.competition_seasons(id));\n",
            ),
            (
                "if_not_exists_spoof_index",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE IF NOT EXISTS core.matches (id int);\nCREATE INDEX idx_spoof ON core.matches(id);\n",
            ),
            (
                "alter_new_table_fk_to_existing",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.new_t (id int PRIMARY KEY, match_id int);\nALTER TABLE agg.new_t ADD FOREIGN KEY (match_id) REFERENCES core.matches(id);\n",
            ),
            (
                "multi_target_truncate",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.new_t (id int);\nTRUNCATE agg.new_t, core.matches;\n",
            ),
            (
                "multi_target_drop",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.new_t (id int);\nDROP TABLE agg.new_t, core.matches;\n",
            ),
            (
                "partition_of_existing_parent",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE core.shots_2099 PARTITION OF core.shots FOR VALUES IN (2099);\n",
            ),
            (
                "partition_if_not_exists_of_existing_parent",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE IF NOT EXISTS core.shots_2099 PARTITION OF core.shots FOR VALUES IN (2099);\n",
            ),
            (
                "drop_before_recreate",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP TABLE agg.player_index;\nCREATE TABLE agg.player_index (id integer);\n",
            ),
            (
                "alter_before_create",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nALTER TABLE agg.rebuilt ADD COLUMN x int;\nCREATE TABLE agg.rebuilt (id integer);\n",
            ),
            (
                "drop_existing_index",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP INDEX core.shots_player_id;\n",
            ),
            (
                "multi_target_drop_index",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.new_t (id int);\nCREATE INDEX idx_new_t ON agg.new_t(id);\nDROP INDEX agg.idx_new_t, core.shots_player_id;\n",
            ),
            (
                "reindex_existing_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nREINDEX TABLE core.matches;\n",
            ),
            (
                "unqualified_alter_via_search_path",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nSET LOCAL search_path = core, pg_catalog;\nALTER TABLE matches ADD COLUMN guard_test integer;\n",
            ),
            (
                "unqualified_drop_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP TABLE matches;\n",
            ),
            (
                "quoted_alter_existing_table",
                '-- vega:online\nSET LOCAL lock_timeout=\'3s\';\nALTER TABLE "core"."matches" ADD COLUMN guard_test int;\n',
            ),
            (
                "quoted_drop_existing_index",
                '-- vega:online\nSET LOCAL lock_timeout=\'3s\';\nDROP INDEX "core"."shots_player_id";\n',
            ),
            (
                "cross_schema_bare_drop_index",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.guard_new (id int);\nCREATE INDEX shots_player_id ON agg.guard_new(id);\nSET LOCAL search_path = core, pg_catalog;\nDROP INDEX shots_player_id;\n",
            ),
            (
                "search_path_pg_catalog_first_switches_schema",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.matches (id int);\nSET LOCAL search_path = agg, pg_catalog;\nSET LOCAL search_path = pg_catalog, core;\nALTER TABLE matches ADD COLUMN bad int;\n",
            ),
            (
                "do_block_alter_existing_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDO $$ BEGIN ALTER TABLE core.matches ADD COLUMN bad int; END $$;\n",
            ),
            (
                "do_block_truncate_existing_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDO $$ BEGIN TRUNCATE core.matches; END $$;\n",
            ),
            (
                "do_block_drop_existing_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDO $$ BEGIN IF true THEN DROP TABLE core.matches; END IF; END $$;\n",
            ),
            (
                "do_block_dynamic_execute",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDO $$ BEGIN EXECUTE 'TRUNCATE core.matches'; END $$;\n",
            ),
            (
                "attach_existing_child_to_new_parent",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TABLE agg.guard_parent (LIKE core.team_seasons) PARTITION BY LIST(team_id);\nALTER TABLE agg.guard_parent ATTACH PARTITION core.team_seasons DEFAULT;\n",
            ),
            (
                "create_trigger_on_existing_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE TRIGGER guard_new BEFORE INSERT ON core.matches FOR EACH ROW EXECUTE FUNCTION core.protect_attested_archive_match();\n",
            ),
            (
                "drop_trigger_on_existing_table",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nDROP TRIGGER IF EXISTS guard_old ON core.matches;\n",
            ),
        ):
            with self.subTest(case=label):
                rules = {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_sql)}
                self.assertIn("M2", rules, f"expected M2 violation for {label}")

        # Benign DO block without DDL passes M2.
        good_do_block = "-- vega:online\nSET LOCAL lock_timeout = '3s';\nDO $$ BEGIN PERFORM 1; END $$;\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_good_do.sql", good_do_block), [])

        # Newly created TEMP/TEMPORARY table + index on it is online-safe in M2.
        good_temp_table = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE TEMP TABLE guard_scratch (id int);
CREATE INDEX guard_scratch_idx ON guard_scratch(id);
DROP INDEX guard_scratch_idx;
DROP TABLE guard_scratch;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_good_temp.sql", good_temp_table), [])

        # Deferred function body containing ALTER TABLE is NOT executed during migration (online-safe).
        good_deferred_fn = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION core.guard_test() RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  ALTER TABLE core.matches ADD COLUMN unused_deferred int;
END
$$;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_deferred_fn.sql", good_deferred_fn), [])

        # Additive new table + partition/index/self-FK/drop-own-index on that newly created table is valid -- vega:online!
        good_additive = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE TABLE agg.new_insights (
  competition_season_id integer NOT NULL,
  team_id integer NOT NULL,
  PRIMARY KEY (competition_season_id, team_id)
) PARTITION BY LIST (competition_season_id);
CREATE TABLE agg.new_insights_2099 PARTITION OF agg.new_insights FOR VALUES IN (2099);
CREATE INDEX new_insights_team ON agg.new_insights(team_id);
DROP INDEX agg.new_insights_team;
CREATE INDEX new_insights_team_v2 ON agg.new_insights(team_id);
CREATE TABLE agg.new_tree (
  id integer PRIMARY KEY,
  parent_id integer REFERENCES agg.new_tree(id)
);
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_additive.sql", good_additive), [])

        # Offline migration (no -- vega:online) may create indexes on existing tables.
        good_offline = """-- Deliberately offline: takes SHARE lock on core.matches
SET LOCAL lock_timeout = '3s';
CREATE INDEX idx_matches_test ON core.matches(season_id, id);
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_offline.sql", good_offline), [])

    def test_05_m3_security_definer_requires_search_path_and_revoke_public(self):
        no_sp = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_bad() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER AS $$
  -- SET search_path = pg_catalog (comment inside body must not spoof header!)
  SELECT 1
$$;
REVOKE ALL ON FUNCTION api.fn_bad() FROM PUBLIC;
"""
        self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_nosp.sql", no_sp)})

        no_revoke = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_bad2() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
GRANT EXECUTE ON FUNCTION api.fn_bad2() TO vega_read;
"""
        self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_norev.sql", no_revoke)})

        good = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_good() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_good() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.fn_good() TO vega_read;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_goodfn.sql", good), [])

        # Unsafe search_path values (pg_temp first, public, DEFAULT, arbitrary schema) MUST fail M3!
        for label, bad_sp in (
            ("pg_temp_first", "pg_temp, pg_catalog"),
            ("public_included", "pg_catalog, public"),
            ("default_path", "DEFAULT"),
            ("custom_schema", "core, pg_catalog"),
        ):
            with self.subTest(search_path=label):
                sql_bad_sp = f"""-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_unsafe_{label}() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = {bad_sp} AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_unsafe_{label}() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.fn_unsafe_{label}() TO vega_read;
"""
                self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", sql_bad_sp)})

        # PostgreSQL also accepts `SET search_path TO ...` syntax and `pg_catalog, pg_temp` (pg_temp last).
        good_to = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_good_to() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_good_to() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.fn_good_to() TO vega_read;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_goodfn_to.sql", good_to), [])
        good_pgtemp_last = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_good_pgtemp() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_good_pgtemp() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.fn_good_pgtemp() TO vega_read;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_goodfn_pgtemp.sql", good_pgtemp_last), [])

        # Two overloads: revoking or granting only the integer overload MUST still flag the text overload!
        two_overloads_bad_revoke = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.ov(p_id int) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT p_id $$;
CREATE OR REPLACE FUNCTION api.ov(p_key text) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.ov(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.ov(integer), api.ov(text) TO vega_read;
"""
        self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_ov_bad_rev.sql", two_overloads_bad_revoke)})

        two_overloads_bad_grant = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.ov(p_id int) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT p_id $$;
CREATE OR REPLACE FUNCTION api.ov(p_key text) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.ov(integer), api.ov(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.ov(integer) TO vega_read;
"""
        self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_ov_bad_gr.sql", two_overloads_bad_grant)})

        two_overloads_good = two_overloads_bad_grant + "GRANT EXECUTE ON FUNCTION api.ov(text) TO vega_read;\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_ov_good.sql", two_overloads_good), [])

        # Missing GRANT EXECUTE, GRANT TO PUBLIC, or api.* granted without vega_read MUST fail M3!
        for label, bad_sql in (
            (
                "missing_grant_execute",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_nogrant() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_nogrant() FROM PUBLIC;\n",
            ),
            (
                "grant_to_public",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_pub() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_pub() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_pub() TO vega_read, PUBLIC;\n",
            ),
            (
                "api_missing_vega_read",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_calc_only() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_calc_only() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_calc_only() TO vega_calc;\n",
            ),
            (
                "grant_then_revoke_vega_read",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_revoked() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_revoked() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_revoked() TO vega_read;\nREVOKE EXECUTE ON FUNCTION api.fn_revoked() FROM vega_read;\n",
            ),
            (
                "grant_then_schema_revoke_vega_read",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE OR REPLACE FUNCTION api.fn_srev() RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.fn_srev() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.fn_srev() TO vega_read;\nREVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA api FROM vega_read;\n",
            ),
            (
                "alter_fn_to_secdef_without_hardening",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE FUNCTION api.guard_test() RETURNS integer LANGUAGE sql AS $$ SELECT 1 $$;\nALTER FUNCTION api.guard_test() SECURITY DEFINER;\n",
            ),
            (
                "alter_fn_unsafe_search_path",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE FUNCTION api.guard_sp() RETURNS integer LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.guard_sp() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.guard_sp() TO vega_read;\nALTER FUNCTION api.guard_sp() SET search_path = pg_temp, pg_catalog;\n",
            ),
            (
                "alter_fn_reset_search_path",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE FUNCTION api.guard_rst() RETURNS integer LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;\nREVOKE ALL ON FUNCTION api.guard_rst() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.guard_rst() TO vega_read;\nALTER FUNCTION api.guard_rst() RESET search_path;\n",
            ),
            (
                "single_quoted_body_spoofs_search_path",
                "-- vega:online\nSET LOCAL lock_timeout='3s';\nCREATE FUNCTION api.guard_sq() RETURNS text LANGUAGE sql SECURITY DEFINER AS 'SELECT ''SET search_path = pg_catalog''';\nREVOKE ALL ON FUNCTION api.guard_sq() FROM PUBLIC;\nGRANT EXECUTE ON FUNCTION api.guard_sq() TO vega_read;\n",
            ),
        ):
            with self.subTest(grant_case=label):
                self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_sql)})

        # Trigger SECURITY DEFINER functions are never called directly; REVOKE FROM PUBLIC without GRANT EXECUTE is valid.
        good_trigger = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION ops.trg_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$ BEGIN RETURN NEW; END; $$;
REVOKE ALL ON FUNCTION ops.trg_guard() FROM PUBLIC;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_trg.sql", good_trigger), [])

        # Schema-wide GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA api TO vega_read (after CREATE FUNCTION) is valid.
        good_schema_grant = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE FUNCTION api.fn_schema_grant() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_schema_grant() FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA api TO vega_read;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_schema_grant.sql", good_schema_grant), [])

        # Schema-wide GRANT executed BEFORE CREATE FUNCTION does NOT grant to the newly created function in PostgreSQL.
        bad_schema_grant_order = """-- vega:online
SET LOCAL lock_timeout = '3s';
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA api TO vega_read;
CREATE OR REPLACE FUNCTION api.fn_schema_late() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_schema_late() FROM PUBLIC;
"""
        self.assertIn("M3", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_schema_late.sql", bad_schema_grant_order)})

        # Replacing an already-created SECURITY DEFINER function preserves its PostgreSQL ACLs.
        good_replace_preserves_acl = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE FUNCTION api.fn_rep() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 1 $$;
REVOKE ALL ON FUNCTION api.fn_rep() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api.fn_rep() TO vega_read;
CREATE OR REPLACE FUNCTION api.fn_rep() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$ SELECT 2 $$;
"""
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_rep_acl.sql", good_replace_preserves_acl), [])

    def test_06_m4_api_view_blocks_materialized_cte_and_m5_blocks_core_grant_to_vega_read(self):
        bad_view = """-- vega:online
SET LOCAL lock_timeout = '3s';
CREATE OR REPLACE VIEW api.bad_shots AS
WITH all_shots AS MATERIALIZED (SELECT season_id, match_id FROM core.shots)
SELECT * FROM all_shots;
"""
        self.assertIn("M4", {v.rule for v in db_guardrails.check_migration_text("backend/sql/225_mat.sql", bad_view)})

        for label, bad_grant in (
            ("single_table", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT SELECT ON core.shots TO vega_read;\n"),
            ("multi_target", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT SELECT ON api.matches, core.shots TO vega_read;\n"),
            ("all_tables_schema", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT SELECT ON ALL TABLES IN SCHEMA core TO vega_read;\n"),
            ("all_tables_multi_schema_core_second", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT SELECT ON ALL TABLES IN SCHEMA agg, core TO vega_read;\n"),
            ("all_tables_multi_schema_quoted_core", '-- vega:online\nSET LOCAL lock_timeout = \'3s\';\nGRANT SELECT ON ALL TABLES IN SCHEMA agg, "core" TO vega_read;\n'),
            ("schema_usage", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT USAGE ON SCHEMA core TO vega_read;\n"),
            ("multi_schema_usage_core_second", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT USAGE ON SCHEMA api, core TO vega_read;\n"),
            ("default_privileges_core", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nALTER DEFAULT PRIVILEGES IN SCHEMA agg, core GRANT SELECT ON TABLES TO vega_read;\n"),
            ("global_default_privileges", "-- vega:online\nSET LOCAL lock_timeout = '3s';\nALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO vega_read;\n"),
        ):
            with self.subTest(grant=label):
                self.assertIn("M5", {v.rule for v in db_guardrails.check_migration_text(f"backend/sql/225_{label}.sql", bad_grant)})

        # GRANT EXECUTE on a core.* immutable/SECURITY DEFINER helper function to vega_read stays allowed.
        good_fn_grant = "-- vega:online\nSET LOCAL lock_timeout = '3s';\nGRANT EXECUTE ON FUNCTION core.tactical_slot(smallint, text, smallint) TO vega_read;\n"
        self.assertEqual(db_guardrails.check_migration_text("backend/sql/225_fn_grant.sql", good_fn_grant), [])

    def test_07_worker_sql_rules_w1_to_w6_catch_regressions(self):
        # W1: unscoped agg view join (incl. agg.match_scoring missing season_id or match_id scope,
        # even when it is the final CTE before an outer query reusing the same alias `ms`).
        bad_w1 = 'TEAM_SQL = "SELECT * FROM core.matches m LEFT JOIN agg.team_match_stats_enriched e ON e.match_id = m.id"'
        self.assertIn("W1", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w1)})
        bad_w1_ms = (
            'TEAM_SQL = "WITH match_scoring_scoped AS MATERIALIZED (SELECT ms.* FROM agg.match_scoring ms) '
            'SELECT * FROM core.matches cm LEFT JOIN match_scoring_scoped ms ON ms.season_id = cm.season_id AND ms.match_id = cm.id"'
        )
        self.assertIn("W1", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w1_ms)})
        bad_w1_ms_nomatch = 'TEAM_SQL = "SELECT ms.* FROM agg.match_scoring ms WHERE ms.season_id = %(sid)s"'
        self.assertIn("W1", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w1_ms_nomatch)})
        good_w1_ms = 'TEAM_SQL = "SELECT ms.* FROM agg.match_scoring ms WHERE ms.season_id = %(sid)s AND ms.match_id = ANY(%(mids)s)"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w1_ms), [])
        # Also verify removing the WHERE predicates directly from live calculator.py's match_scoring_scoped CTE is caught.
        calc_src = (db_guardrails.ROOT / "backend/vega/calculator.py").read_text()
        mutated_calc = calc_src.replace(
            "  WHERE ms.season_id = %(sid)s\n    AND ms.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))\n",
            "",
        )
        self.assertNotEqual(mutated_calc, calc_src)
        self.assertIn("W1", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", mutated_calc)})

        # W2: upsert without top-level conflict-update WHERE IS DISTINCT FROM fails (including
        # outer upsert after a guarded CTE upsert, IS DISTINCT FROM inside SET expression, or
        # nested subquery WHERE inside SET), while f-string interpolating ONLY the guard passes!
        bad_w2 = 'SQL = "INSERT INTO agg.standings(id, pts) VALUES (1, 3) ON CONFLICT (id) DO UPDATE SET pts = EXCLUDED.pts"'
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w2)})
        bad_w2_set_expr = 'SQL = "INSERT INTO agg.example AS t(id, val) VALUES (1, true) ON CONFLICT (id) DO UPDATE SET val = (t.val IS DISTINCT FROM EXCLUDED.val)"'
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w2_set_expr)})
        bad_w2_subq_where = 'SQL = "INSERT INTO agg.example AS t(id, val) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET val = (SELECT x FROM u WHERE u.a IS DISTINCT FROM u.b)"'
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w2_subq_where)})
        bad_w2_cte_plus_outer = (
            'SQL = "WITH first_up AS ('
            'INSERT INTO agg.standings(id, pts) VALUES (1, 3) ON CONFLICT (id) DO UPDATE SET pts = EXCLUDED.pts WHERE agg.standings.pts IS DISTINCT FROM EXCLUDED.pts RETURNING id'
            ') INSERT INTO agg.team_season_stats(id, pts) SELECT id, 3 FROM first_up ON CONFLICT (id) DO UPDATE SET pts = EXCLUDED.pts"'
        )
        self.assertIn("W2", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w2_cte_plus_outer)})
        good_w2_fstring = 'SQL = f"INSERT INTO agg.example(id, val) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET val = EXCLUDED.val WHERE {_distinct_guard(\'target\', [\'val\'])}"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w2_fstring), [])

        # W3: partitioned core table without a constraining season_id predicate (including projection-only,
        # multi-CTE leak, UNION/INTERSECT/EXCEPT branch leak, and nested subquery leak)
        bad_w3 = 'SQL = "SELECT count(*) FROM core.match_actions WHERE match_id = 1"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", bad_w3)})
        bad_w3_proj = 'SQL = "SELECT season_id, match_id FROM core.shots WHERE match_id = %(mid)s"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w3_proj)})
        bad_w3_cte = 'SQL = "WITH a AS (SELECT id FROM core.matches WHERE season_id = %(sid)s), b AS (SELECT s.match_id FROM core.shots s WHERE s.match_id = 1) SELECT * FROM b"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w3_cte)})
        bad_w3_union = 'SQL = "SELECT s.match_id FROM core.shots s UNION ALL SELECT s.match_id FROM core.shots s WHERE s.season_id = %(sid)s"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w3_union)})
        bad_w3_subq = 'SQL = "SELECT s.match_id FROM core.shots s WHERE s.match_id IN (SELECT s.match_id FROM core.shots s WHERE s.season_id = %(sid)s)"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w3_subq)})
        bad_w3_lineups = 'SQL = "SELECT l.match_id, l.team_id, l.formation FROM core.lineups l WHERE l.match_id = ANY(%(mids)s)"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", bad_w3_lineups)})
        bad_w3_tautology = 'SQL = "SELECT s.match_id FROM core.shots s WHERE s.season_id = s.season_id AND s.match_id = %(mid)s"'
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", bad_w3_tautology)})
        # Live preview_insights.py mutation: replacing `ps.season_id = %(sid)s` with tautology `ps.season_id = ps.season_id` MUST fail W3!
        pi_taut_src = (db_guardrails.ROOT / "backend/vega/preview_insights.py").read_text()
        mutated_pi_taut = pi_taut_src.replace("WHERE ps.season_id = %(sid)s", "WHERE ps.season_id = ps.season_id", 1)
        self.assertNotEqual(mutated_pi_taut, pi_taut_src)
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", mutated_pi_taut)})
        good_w3 = 'SQL = "SELECT s.match_id FROM core.shots s WHERE s.season_id = %(sid)s AND s.match_id = %(mid)s"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w3), [])
        good_w3_union = 'SQL = "SELECT s.match_id FROM core.shots s WHERE s.season_id = %(sid)s AND s.match_id = %(mid)s UNION ALL SELECT s.match_id FROM core.shots s WHERE s.season_id = %(sid)s AND s.match_id = %(mid)s"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w3_union), [])
        # Live calculator.py mutation: removing match_id bound from picked_shots_agg MUST fail W3!
        mutated_calc_shots = calc_src.replace(
            "    AND sh.match_id = ANY(ARRAY(SELECT match_id FROM picked_matches))\n",
            "",
        )
        self.assertNotEqual(mutated_calc_shots, calc_src)
        self.assertIn("W3", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/calculator.py", mutated_calc_shots)})
        good_w3_unaliased = 'SQL = "SELECT match_id FROM core.shots WHERE season_id = %(sid)s AND match_id = %(mid)s"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w3_unaliased), [])
        good_w3_unaliased_reversed = 'SQL = "SELECT match_id FROM core.shots WHERE %(sid)s = season_id AND match_id = %(mid)s"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w3_unaliased_reversed), [])
        good_w1_ms_unaliased_reversed = 'SQL = "SELECT match_id FROM agg.match_scoring WHERE %(sid)s = season_id AND %(mid)s = match_id"'
        self.assertEqual(db_guardrails.check_calc_sql_text("backend/vega/calculator.py", good_w1_ms_unaliased_reversed), [])

        # W4: GROUP BY in probable._refresh_watermarks
        bad_w4 = 'def _refresh_watermarks(conn, first):\n    return conn.execute("SELECT team_id, count(*) FROM core.lineup_players GROUP BY team_id")\n'
        self.assertIn("W4", {v.rule for v in db_guardrails.check_probable_source("backend/vega/probable.py", bad_w4)})

        # W5: full-season player_percentiles GROUP BY + missing team skip in process_cohorts
        bad_w5 = """
def refresh_player_index(conn, season):
    conn.execute("WITH m AS (SELECT cohort_id, player_id, max(covered_minutes) FROM agg.player_percentiles GROUP BY 1, 2) INSERT INTO agg.player_index VALUES (1) ON CONFLICT (player_id, season_id) DO UPDATE SET vega_index = EXCLUDED.vega_index")

def process_cohorts(conn):
    seasons.add(c["season"])
    refresh_player_index(conn, s)
"""
        rules_w5 = {v.rule for v in db_guardrails.check_models_source("backend/vega/models.py", bad_w5)}
        self.assertIn("W5", rules_w5)
        self.assertIn("W2", rules_w5)
        bad_w5_set_distinct = """
def refresh_player_index(conn, season):
    conn.execute("INSERT INTO agg.player_index AS t VALUES (1, true) ON CONFLICT (player_id, season_id) DO UPDATE SET flag = (t.flag IS DISTINCT FROM EXCLUDED.flag)")
"""
        self.assertIn("W2", {v.rule for v in db_guardrails.check_models_source("backend/vega/models.py", bad_w5_set_distinct)})
        # Live models.py mutation: inverting `!= "team"` to `== "team"` MUST trigger W5!
        models_src = (db_guardrails.ROOT / "backend/vega/models.py").read_text()
        mutated_models = models_src.replace('if c.get("entity") != "team":', 'if c.get("entity") == "team":')
        self.assertNotEqual(mutated_models, models_src)
        self.assertIn("W5", {v.rule for v in db_guardrails.check_models_source("backend/vega/models.py", mutated_models)})

        # W5: core.opta_lineup_details probe MUST gate on `match_source = 'opta'`, and tactical_slot MUST deduplicate inputs!
        pi_src = (db_guardrails.ROOT / "backend/vega/preview_insights.py").read_text()
        mutated_pi_opta = pi_src.replace(" WHERE match_source = 'opta'", "")
        self.assertNotEqual(mutated_pi_opta, pi_src)
        self.assertIn("W5", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", mutated_pi_opta)})
        bad_w5_slot = 'SQL = "SELECT core.tactical_slot(lp.position_id, l.formation, 14) FROM opp_raw lp JOIN picked_lineups l ON l.match_id = lp.match_id"'
        self.assertIn("W5", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", bad_w5_slot)})
        # Moving SELECT DISTINCT from the inner input subquery to the outer slot_map SELECT MUST fail W5!
        mutated_pi_distinct = pi_src.replace(
            "slot_map AS MATERIALIZED (\n  SELECT\n",
            "slot_map AS MATERIALIZED (\n  SELECT DISTINCT\n",
        ).replace(
            "  FROM (\n    SELECT DISTINCT\n",
            "  FROM (\n    SELECT\n",
        )
        self.assertNotEqual(mutated_pi_distinct, pi_src)
        self.assertIn("W5", {v.rule for v in db_guardrails.check_calc_sql_text("backend/vega/preview_insights.py", mutated_pi_distinct)})

        # W6: unguarded or inverted-polarity self._dirty inside _save_matches_once fails,
        # while nested inner condition inside positive status guard passes.
        bad_w6 = """
class Store:
    def _save_matches_once(self):
        if changed:
            self._dirty(mid, cs, teams)
"""
        self.assertIn("W6", {v.rule for v in db_guardrails.check_store_source("backend/vega/store.py", bad_w6)})
        bad_w6_inverted = """
class Store:
    def _save_matches_once(self):
        if moved or live_status not in ("finished", "awarded"):
            self._dirty(mid, cs, teams)
"""
        self.assertIn("W6", {v.rule for v in db_guardrails.check_store_source("backend/vega/store.py", bad_w6_inverted)})
        bad_w6_not_moved = """
class Store:
    def _save_matches_once(self):
        if not moved:
            self._dirty(mid, cs, teams)
"""
        self.assertIn("W6", {v.rule for v in db_guardrails.check_store_source("backend/vega/store.py", bad_w6_not_moved)})
        # Live store.py mutation: inverting `in ("finished", "awarded")` to `not in` MUST be caught!
        store_src = (db_guardrails.ROOT / "backend/vega/store.py").read_text()
        mutated_store = store_src.replace(
            'or live_status in ("finished", "awarded")',
            'or live_status not in ("finished", "awarded")',
        )
        self.assertNotEqual(mutated_store, store_src)
        self.assertIn("W6", {v.rule for v in db_guardrails.check_store_source("backend/vega/store.py", mutated_store)})
        good_w6_nested = """
class Store:
    def _save_matches_once(self):
        if status in ('finished', 'awarded'):
            if changed:
                self._dirty(mid, cs, teams)
"""
        self.assertEqual(db_guardrails.check_store_source("backend/vega/store.py", good_w6_nested), [])

    def test_08_read_api_rules_a1_to_a3_catch_regressions_without_comment_false_positives(self):
        # Comment mentioning EXISTS(SELECT 1 FROM api.match_shots) or trailing SQL `-- FROM core.matches`
        # must NOT trigger A1/A2!
        comment_only = """
// Replaced EXISTS(SELECT 1 FROM api.match_shots) with LATERAL
const sql = `
  -- avoids EXISTS(SELECT 1 FROM api.match_shots sh WHERE sh.match_id=w.match_id)
  SELECT 1 FROM api.matches m -- formerly FROM core.matches
  LEFT JOIN LATERAL (SELECT 1 FROM api.match_shots sh WHERE sh.match_id=m.id LIMIT 1) s ON true
  WHERE m.id = $1
`;
"""
        self.assertEqual(db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", comment_only), [])

        # Live bare EXISTS MUST trigger A1!
        bad_a1 = "const sql = `SELECT EXISTS(SELECT 1 FROM api.match_shots sh WHERE sh.match_id=w.match_id) FROM api.matches w`;"
        self.assertIn("A1", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", bad_a1)})

        # Direct core.* query MUST trigger A2!
        bad_a2 = "const sql = `SELECT id FROM core.matches WHERE season_id = $1`;"
        self.assertIn("A2", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/demo.mjs", bad_a2)})

        # Missing bound season / returnMeta in homeVersion MUST trigger A3!
        bad_a3 = "async function homeVersion(read, filters, now) { return editionsVersion(read, [], 'SELECT 1', [filters.scope.season], now); }"
        self.assertIn("A3", {v.rule for v in db_guardrails.check_api_route_source("backend/api/src/routes/home.mjs", bad_a3)})

        # Long homeVersion (>3500 chars) with all required tokens MUST still pass A3!
        home_src = (db_guardrails.ROOT / "backend/api/src/routes/home.mjs").read_text()
        padded_home = home_src.replace("function homeVersion(", "function homeVersion(")
        hv_open = padded_home.find("{", padded_home.find("function homeVersion("))
        self.assertGreater(hv_open, 0)
        padded_home = padded_home[: hv_open + 1] + ("\n" * 4000) + padded_home[hv_open + 1 :]
        self.assertEqual(db_guardrails.check_api_route_source("backend/api/src/routes/home.mjs", padded_home), [])


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class LiveSchemaGuardrailsTest(unittest.TestCase):
    """PG 18 catalog invariants over the full migrated schema (roles, SECURITY DEFINER, api.* views, partitioned indexes)."""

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
        db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        db.close()

    def test_1_every_security_definer_function_pins_search_path(self):
        rows = self.db.execute(
            """SELECT n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
                      coalesce(p.proconfig, ARRAY[]::text[])
               FROM pg_proc p
               JOIN pg_namespace n ON n.oid = p.pronamespace
               WHERE n.nspname IN ('api', 'agg', 'core', 'ops')
                 AND p.prosecdef IS TRUE
               ORDER BY 1"""
        ).fetchall()
        bad = []
        for fn, cfg in rows:
            sp_entries = [entry.split("=", 1)[1] for entry in cfg if entry.startswith("search_path=")]
            if not sp_entries or not db_guardrails.is_safe_search_path(sp_entries[-1]):
                bad.append((fn, cfg))
        self.assertEqual(bad, [], f"SECURITY DEFINER functions with missing or unsafe search_path: {bad}")

    def test_2_every_api_view_is_readable_by_vega_read_and_definer_safe(self):
        views = [
            r[0]
            for r in self.db.execute(
                "SELECT viewname FROM pg_views WHERE schemaname = 'api' ORDER BY viewname"
            ).fetchall()
        ]
        self.assertGreater(len(views), 100, "expected migrated api.* views")

        # Every api.* view must execute cleanly under vega_read.
        failures = []
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE vega_read")
            for vname in views:
                try:
                    self.db.execute(f'SELECT * FROM api."{vname}" LIMIT 0').fetchall()
                except Exception as exc:
                    failures.append(f"api.{vname}: {exc}")
        self.assertEqual(failures, [], "api.* views unreadable by vega_read:\n" + "\n".join(failures))

        # Every non-IMMUTABLE function invoked by an api.* view that queries core/agg/ops tables
        # must be executable by vega_read AND marked SECURITY DEFINER (prevents agg.match_xpts_v3 42501 bugs).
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
               JOIN pg_namespace pn ON pn.oid = p.pronamespace AND pn.nspname IN ('api', 'agg', 'core', 'ops')
               ORDER BY 1"""
        ).fetchall()

        missing_exec = []
        unsafe_invoker = []
        table_read_re = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE|DELETE\s+FROM)\s+(?:core|agg|ops)\.[a-z_][a-z0-9_]*\b", re.I)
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

        # Every directly callable non-trigger api.* SECURITY DEFINER function must also grant EXECUTE to vega_read.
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
                 FROM pg_index idx
                 JOIN pg_attribute a1 ON a1.attrelid = c.oid AND a1.attnum = idx.indkey[0] AND a1.attname = 'season_id'
                 JOIN pg_attribute a2 ON a2.attrelid = c.oid AND a2.attnum = idx.indkey[1] AND a2.attname = 'match_id'
                 WHERE idx.indrelid = c.oid AND idx.indisvalid
               )
               ORDER BY c.relname"""
        ).fetchall()
        self.assertEqual(
            rows,
            [],
            f"Partitioned core.* match tables missing leading (season_id, match_id) index: {[r[0] for r in rows]}",
        )


if __name__ == "__main__":
    unittest.main()
