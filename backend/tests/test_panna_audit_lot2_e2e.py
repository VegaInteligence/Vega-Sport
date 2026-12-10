"""End-to-end PostgreSQL 18.3 regression tests for Lot 2 PannaData Hardening PN-94..PN-98 (GH #384 / VI-202).

Written FIRST (RED before implementation) per AGENTS.md testing discipline:
  - PN-94: Opta substitution polarity (`player_id = player_off_id`, `related_player_id = player_on_id`),
    non-substitution `related_player_id IS NULL` (goal `assist_player_id` never rendered as `sub_in_player`),
    `_map_event_type("second_yellow") -> "second_yellow"`, ET/NULL `period` via `infer_opta_shot_period`,
    aligned `PN-92B` substitution-on demotion in `load_events` & `repair_opta_over11_starters`,
    and idempotent `--mode repair-opta-events` (`repair_opta_events`) backfill.
  - PN-95: `merge_reep_zero_fact_stubs` cleans ALL `agg.player_*` tables dynamically before clearing
    `_ownership_agg_pending` and uses `FOR UPDATE` during player merge.
  - PN-96: Lazy `calc_conn` in `panna/__main__.py` (zero `calc_conn` opened on `--dry-run` or no-agg runs)
    and no persistent idle `calc_conn` in `worker.py` `WorkerTask` (`--side-work ecs --calc-work process`).
  - PN-97: `deploy.yml` `PANNA_SCHEDULE_STATE` passthrough & `ci.yml` pyarrow regex covering all panna/reep E2E suites.
  - PN-98: `PN-87` Case B surviving-PMS orphan protection, `PN-86`/`PN-87` post-purge `dirty_scopes` ordering,
    `repair_phase3_cleanup` advisory lock, `OP-04` `awarded`/`canceled` forward transitions,
    `PN-88` Upgrade B `matches.revision` bump on actions-only separation, and `identity._merge` `calc_conn` passthrough.

Run against disposable PG 18.3:
  VEGA_V2_PANNADATA_E2E_DSN=postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_panna_lot2_test \\
    PYTHONPATH=backend:backend/tests python3 -m unittest -v test_panna_audit_lot2_e2e
"""

from datetime import date, datetime, timezone
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import psycopg
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    psycopg = None
    pa = None
    pq = None

from template_base import fresh, is_disposable_local_dsn  # noqa: E402

DSN = os.environ.get("VEGA_V2_PANNADATA_E2E_DSN") or os.environ.get("VEGA_V2_PANNA_TEST_DSN")


def _write_parquet(path: Path, columns: dict) -> Path:
    table = pa.table(columns)
    pq.write_table(table, path)
    return path


class Lot2StaticContractTest(unittest.TestCase):
    """Non-DB contract checks for PN-94 (_map_event_type), PN-96 (lazy calc_conn), PN-97 (deploy/ci), PN-98 (OP-04)."""

    def test_pn94_map_event_type_second_yellow(self):
        from vega.panna.ingest import _map_event_type

        for raw in ("second_yellow", "Second_Yellow", "second yellow", "Second Yellow Card", "2nd_yellow"):
            ev, og, pen = _map_event_type(raw)
            self.assertEqual((ev, og, pen), ("second_yellow", False, False), f"PN-94: {raw!r} -> {ev!r}")
        self.assertEqual(_map_event_type("yellow_card"), ("yellow_card", False, False))
        self.assertEqual(_map_event_type("red_card"), ("red_card", False, False))
        self.assertEqual(_map_event_type("substitution"), ("substitution", False, False))
        self.assertEqual(_map_event_type("penalty_goal"), ("goal", False, True))
        self.assertEqual(_map_event_type("own_goal"), ("goal", True, False))

    def test_pn96_panna_cli_lazy_calc_conn_not_opened_on_dry_run(self):
        """PN-96: panna/__main__.py must expose _LazyCalcConn and NOT open calc_conn during --dry-run."""
        from vega.panna import __main__ as panna_main

        self.assertTrue(hasattr(panna_main, "_LazyCalcConn"), "PN-96: panna.__main__ must provide _LazyCalcConn")
        opened = []

        def _fake_connect(url, **kw):
            opened.append(url)
            raise AssertionError("PN-96: _LazyCalcConn must NOT connect before an actual agg access!")

        lazy = panna_main._LazyCalcConn("postgresql://fake/calc", connect_fn=_fake_connect)
        try:
            self.assertFalse(lazy.is_open)
            self.assertEqual(opened, [])
        finally:
            lazy.close()

    def test_pn96_worker_ecs_process_does_not_hold_persistent_parent_calc_conn(self):
        """PN-96: WorkerTask parent (--side-work ecs --calc-work process) opens 0 persistent calc_conn and uses transient _scoped_calc_conn()."""
        from vega import worker as worker_mod

        opened = []
        closed = []

        class FakeCur:
            def fetchone(self):
                return (0,)

            def fetchall(self):
                return []

            def __iter__(self):
                return iter(())

        class FakeConn:
            def __init__(self, dsn):
                self.dsn = dsn
                self.closed = False

            def execute(self, sql, params=None):
                return FakeCur()

            def close(self):
                if not self.closed:
                    self.closed = True
                    closed.append(self.dsn)

        class FakeSideProcess:
            def __init__(self, command, **kw):
                self.command = list(command)
                self.process = None

            def tick(self):
                pass

        env_ecs_proc = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
            "PITCHAPI_API_KEY": "pk_test_synthetic",
            "VEGA_DAILY_CLUSTER": "vega-v2",
            "VEGA_DAILY_TASK_DEFINITION": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-daily:1",
            "VEGA_DAILY_SUBNETS": "subnet-1",
            "VEGA_DAILY_SECURITY_GROUPS": "sg-1",
        }
        captured = []

        def fake_run(self_w, **kw):
            captured.append(self_w)
            # Parent has NOT opened V2_CALC_DATABASE_URL at startup!
            self.assertEqual(opened, [env_ecs_proc["V2_DATABASE_URL"]])
            # Using _scoped_calc_conn opens and closes a transient calc connection!
            with self_w._scoped_calc_conn() as cc:
                self.assertEqual(cc.dsn, env_ecs_proc["V2_CALC_DATABASE_URL"])
                self.assertFalse(cc.closed)
            self.assertIn(env_ecs_proc["V2_CALC_DATABASE_URL"], closed)
            return 0

        with patch.dict(os.environ, env_ecs_proc, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: (opened.append(d), FakeConn(d))[1]), \
             patch.object(worker_mod, "SideProcess", FakeSideProcess), \
             patch.object(worker_mod.Worker, "run", fake_run):
            rc = worker_mod.main(["--side-work", "ecs", "--calc-work", "process"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(captured), 1)
        self.assertIsNone(captured[0]._calc_conn)
        self.assertEqual(captured[0]._calc_dsn, env_ecs_proc["V2_CALC_DATABASE_URL"])

    def test_pn97_deploy_yml_panna_schedule_and_ci_yml_pyarrow_regex(self):
        deploy_yml = (REPO / ".github" / "workflows" / "deploy.yml").read_text()
        self.assertIn("panna_schedule_state", deploy_yml, "PN-97: deploy.yml must expose panna_schedule_state input")
        # R1 P0: 'keep' MUST map to empty '' (never literal 'keep' when vars unset, and never non-empty breaking partial/auto deploys)
        self.assertIn(
            "PANNA_SCHEDULE_STATE: ${{ inputs.panna_schedule_state != 'keep' && inputs.panna_schedule_state || '' }}",
            deploy_yml,
            "PN-97 R1 P0: PANNA_SCHEDULE_STATE must map 'keep' -> '' so deploy.sh preserves existing stack schedule",
        )

        ci_yml = (REPO / ".github" / "workflows" / "ci.yml").read_text()
        self.assertRegex(
            ci_yml,
            r"name:\s*PannaData dependencies\s+if:\s*startsWith\(matrix\.part,\s*'panna-'\)\s+run:\s*pip install -r backend/panna/requirements\.txt",
            "PN-97 / GH #461: ci.yml must install backend/panna/requirements.txt on every panna-* shard",
        )
        sys.path.insert(0, str(REPO / "backend/ci"))
        import changed_suites as _cs
        for mod in (
            "test_panna_hotfix_pn84_pn85_e2e",
            "test_panna_residuals_pn86_pn88_e2e",
            "test_panna_tricky_closure_pn89_e2e",
            "test_panna_audit_lot2_e2e",
            "test_panna_phase4_future",
            "test_reep_bridge_e2e",
        ):
            self.assertTrue(_cs.is_panna_module(mod), f"PN-97: is_panna_module() misses {mod}")

    def test_pn96_r1_ecs_daily_dispatcher_transient_53300_does_not_crash_worker(self):
        """PN-96 R1 P1: transient OperationalError on _scoped_calc_conn() (e.g. 53300) while worker.conn is healthy must back off, not kill WorkerTask."""
        from contextlib import contextmanager
        from vega import worker as worker_mod

        class FakeCur:
            def fetchone(self):
                return (1,)

        class FakeHealthyConn:
            closed = False

            def execute(self, _sql, _params=None):
                return FakeCur()

        class FakeWorker:
            conn = FakeHealthyConn()
            _calc_conn = None
            source_get = None

            def clock(self):
                return datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

            @contextmanager
            def _scoped_calc_conn(self):
                raise psycopg.OperationalError('FATAL: too many connections for role "vega_v2_calc"')
                yield  # pragma: no cover

        t_now = [1000.0]
        disp = worker_mod.EcsDailyDispatcher(
            cluster="vega-v2",
            task_definition="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-daily:1",
            subnets=("subnet-1",),
            security_groups=("sg-1",),
            clock=lambda: t_now[0],
        )
        outcome = disp.tick(FakeWorker())
        self.assertEqual(outcome, "error", "Transient 53300 on scoped calc_conn must return 'error' with backoff, not raise!")
        self.assertGreater(disp._next_retry, t_now[0])

    def test_pn98_op04_lifecycle_forward_includes_awarded_and_canceled(self):
        from vega.store import _LIFECYCLE_FORWARD

        for src in ("not_started", "in_play", "postponed", "suspended"):
            self.assertIn((src, "awarded"), _LIFECYCLE_FORWARD, f"PN-98 OP-04: missing ({src}, awarded)")
            self.assertIn((src, "canceled"), _LIFECYCLE_FORWARD, f"PN-98 OP-04: missing ({src}, canceled)")


@unittest.skipUnless(
    DSN and psycopg is not None and pa is not None,
    "Set VEGA_V2_PANNADATA_E2E_DSN with psycopg+pyarrow installed to run Lot 2 PG 18.3 E2E",
)
class Lot2PannaDataPostgresE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not is_disposable_local_dsn(DSN):
            raise RuntimeError(f"Refusing non-disposable DSN: {DSN}")
        cls.db = fresh(DSN)
        cls.calc_db = psycopg.connect(DSN, autocommit=True)
        cls.calc_db.execute("SET ROLE vega_calc")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.calc_db.close()
        except Exception:
            pass
        try:
            cls.db.execute("RESET ROLE")
            cls.db.execute("DROP SCHEMA IF EXISTS api, ops, agg, core CASCADE")
            cls.db.close()
        except Exception:
            pass

    def _reset(self):
        self.db.execute("RESET ROLE")
        self.db.execute(
            """TRUNCATE
                 core.match_events, core.shots, core.match_actions,
                 core.lineup_players, core.opta_lineup_details,
                 core.player_match_stats, core.opta_player_match_extra,
                 core.opta_player_xmetrics, core.opta_shot_aggregates,
                 core.player_match_advanced, core.player_match_half_stats,
                 core.matches, core.competition_seasons, core.competitions,
                 core.teams, core.players, core.provider_ids, core.entity_names,
                 ops.family_provenance, ops.dirty_scopes, ops.resource_versions,
                 ops.panna_sync_state, ops.identity_review,
                 agg.player_match_grades, agg.player_grade_exclusions, agg.player_grade_editions,
                 agg.player_season_stats, agg.player_power, agg.power_runs
               RESTART IDENTITY CASCADE"""
        )
        self.db.execute("INSERT INTO core.countries(code) VALUES ('FRA') ON CONFLICT DO NOTHING")
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2025, '2025/2026') ON CONFLICT DO NOTHING")
        self.db.execute("SELECT core.ensure_season_partitions(2025)")

    def _seed_comp_teams_match(self, *, omid="om_ev1", has_et=False, pitch_key=None):
        cid = self.db.execute(
            "INSERT INTO core.competitions(name, country_code, kind) VALUES ('Test League', 'FRA', 'league') RETURNING id"
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('competition', 'opta', 'Ligue_1', %s, true)",
            (cid,),
        )
        ed = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id, is_current) VALUES (%s, 2025, true) RETURNING id",
            (cid,),
        ).fetchone()[0]
        th = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Home FC', 'FRA') RETURNING id").fetchone()[0]
        ta = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Away FC', 'FRA') RETURNING id").fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('team','opta','ot_h',%s,true),('team','opta','ot_a',%s,true)",
            (th, ta),
        )
        mid = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date,
                                        status, source, home_score, away_score, home_score_et, away_score_et)
               VALUES (%s, 2025, %s, %s, %s, 'finished', 'opta', 2, 1, %s, %s) RETURNING id""",
            (ed, th, ta, date(2025, 11, 10), 2 if has_et else None, 1 if has_et else None),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta',%s,%s,true)",
            (omid, mid),
        )
        if pitch_key:
            self.db.execute(
                "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','pitchapi',%s,%s,true)",
                (pitch_key, mid),
            )
        return cid, ed, th, ta, mid

    def _mk_player(self, name, okey=None, pitch_key=None, tm_key=None, dob=date(1998, 5, 10), country="FRA"):
        pid = self.db.execute(
            "INSERT INTO core.players(name, birth_date, country_code) VALUES (%s, %s, %s) RETURNING id",
            (name, dob, country),
        ).fetchone()[0]
        for prov, key in (("opta", okey), ("pitchapi", pitch_key), ("transfermarkt", tm_key)):
            if key:
                self.db.execute(
                    "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('player',%s,%s,%s,true)",
                    (prov, key, pid),
                )
        return pid

    def test_pn94_load_events_polarity_second_yellow_et_period_and_repair_backfill(self):
        """PN-94: load_events & repair_opta_events store player_id=off, related_player_id=on, goal related=None, second_yellow, ET/NULL period, and PN-92B flips subbed-on starter."""
        from vega.panna.ingest import load_events, repair_opta_events

        self._reset()
        _, ed, th, ta, mid = self._seed_comp_teams_match(omid="om_et94", has_et=True)
        # Seed 11 starters + 1 extra starter who actually came ON as sub (`p_on`)!
        starters = [self._mk_player(f"Starter {i}", okey=f"op_st_{i}") for i in range(11)]
        p_off = starters[0]
        p_on = self._mk_player("Super Sub", okey="op_sub_on")
        p_assist = self._mk_player("Play Maker", okey="op_assist")
        for idx, sp in enumerate(starters):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
                (mid, th, sp),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, formation_place, opta_player_key) VALUES (2025, %s, %s, %s, 90, %s, %s)",
                (mid, th, sp, idx + 1, f"op_st_{idx}"),
            )
        # p_on mistakenly marked is_starter=true with NULL formation_place (>11 starters)
        self.db.execute(
            "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
            (mid, th, p_on),
        )
        self.db.execute(
            "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, formation_place, opta_player_key) VALUES (2025, %s, %s, %s, 20, NULL, 'op_sub_on')",
            (mid, th, p_on),
        )

        with tempfile.TemporaryDirectory() as td:
            ev_path = _write_parquet(
                Path(td) / "opta_events.parquet",
                {
                    "match_id": ["om_et94"] * 4,
                    "team_id": ["ot_h"] * 4,
                    "event_id": ["e1", "e2", "e3", "e4"],
                    "event_type": ["goal", "substitution", "second_yellow", "yellow_card"],
                    "minute": [30.0, 70.0, 105.0, None],
                    "second": [0.0, 0.0, 0.0, 0.0],
                    "player_id": ["op_st_1", None, "op_st_2", "op_st_3"],
                    "assist_player_id": ["op_assist", None, None, None],
                    "player_on_id": [None, "op_sub_on", None, None],
                    "player_off_id": [None, "op_st_0", None, None],
                },
            )
            load_events(self.db, ev_path)
            rows = self.db.execute(
                """SELECT event_type::text, minute, period::text, player_id, related_player_id
                   FROM core.match_events WHERE season_id=2025 AND match_id=%s ORDER BY seq""",
                (mid,),
            ).fetchall()
            by_type = {r[0]: r for r in rows}
            # 1) Goal: related_player_id MUST be NULL (assist_player_id never leaks as sub_in_player!)
            self.assertEqual(by_type["goal"], ("goal", 30, "first_half", starters[1], None))
            # 2) Substitution: player_id = player_off_id (p_off), related_player_id = player_on_id (p_on)!
            self.assertEqual(by_type["substitution"], ("substitution", 70, "second_half", p_off, p_on))
            # 3) Second yellow in ET (105'): event_type = 'second_yellow', period = 'extra_time'!
            self.assertIn("second_yellow", by_type, f"PN-94: second_yellow missing from {rows}")
            self.assertEqual(by_type["second_yellow"], ("second_yellow", 105, "extra_time", starters[2], None))
            # 4) NULL minute yellow card: period MUST be NULL (not 'first_half')!
            self.assertEqual(by_type["yellow_card"], ("yellow_card", None, None, starters[3], None))
            # 5) PN-92B preventive guard in load_events: p_on (subbed ON) flipped to is_starter=FALSE, p_off stays TRUE!
            st_map = dict(
                self.db.execute(
                    "SELECT player_id, is_starter FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id = ANY(%s)",
                    (mid, [p_off, p_on]),
                ).fetchall()
            )
            self.assertTrue(st_map[p_off], "PN-94: subbed-OFF starter must remain is_starter=True")
            self.assertFalse(st_map[p_on], "PN-94: subbed-ON player (related_player_id) must flip to is_starter=False")

            # 6) Corrupt DB rows to legacy broken format (inverted sub, yellow_card at 105' second_half, goal assist in related, NULL min first_half)
            #    and verify repair_opta_events dry-run -> apply -> idempotent 2nd run!
            self.db.execute("DELETE FROM core.match_events WHERE season_id=2025 AND match_id=%s", (mid,))
            self.db.execute(
                """INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, period, player_id, related_player_id, is_own_goal, is_penalty)
                   VALUES
                     (2025, %s, %s, 1, 'goal', 30, 'first_half', %s, %s, false, false),
                     (2025, %s, %s, 2, 'substitution', 70, 'second_half', %s, %s, false, false),
                     (2025, %s, %s, 3, 'yellow_card', 105, 'second_half', %s, NULL, false, false),
                     (2025, %s, %s, 4, 'yellow_card', NULL, 'first_half', %s, NULL, false, false)""",
                (mid, th, starters[1], p_assist, mid, th, p_on, p_off, mid, th, starters[2], mid, th, starters[3]),
            )
            dry = repair_opta_events(self.db, ev_path, dry_run=True)
            self.assertEqual(dry["matches_needing_repair"], 1, dry)
            rev_before = self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (mid,)).fetchone()[0]
            applied = repair_opta_events(self.db, ev_path, dry_run=False)
            self.assertEqual(applied["matches_repaired"], 1, applied)
            rev_after = self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (mid,)).fetchone()[0]
            self.assertGreater(rev_after, rev_before)
            repaired_rows = self.db.execute(
                "SELECT event_type::text, minute, period::text, player_id, related_player_id FROM core.match_events WHERE season_id=2025 AND match_id=%s ORDER BY seq",
                (mid,),
            ).fetchall()
            self.assertEqual({r[0]: r for r in repaired_rows}, by_type)
            # Idempotent second run: 0 matches repaired, revision unchanged!
            second = repair_opta_events(self.db, ev_path, dry_run=False)
            self.assertEqual(second["matches_repaired"], 0, second)
            self.assertEqual(self.db.execute("SELECT revision FROM core.matches WHERE id=%s", (mid,)).fetchone()[0], rev_after)

    def test_pn95_merge_reep_zero_fact_stubs_cleans_all_agg_player_tables(self):
        """PN-95: merge_reep_zero_fact_stubs must delete loser rows from ALL agg.player_* tables (incl. player_power, player_style, player_form) before clearing journal."""
        from vega.panna import ownership

        self._reset()
        _, ed, th, _ta, _mid = self._seed_comp_teams_match(omid="om_stub95")
        p_opta = self._mk_player("Kylian Stub", okey="op_stub_1", dob=date(1998, 12, 20), country="FRA")
        p_stub = self._mk_player("Kylian Stub", pitch_key="p_stub01", tm_key="tm_stub01", dob=date(1998, 12, 20), country="FRA")

        # Seed loser rows in agg tables previously omitted by merge_reep_zero_fact_stubs
        run_id = self.calc_db.execute(
            "INSERT INTO agg.power_runs(kind, season_id, method_version, status) VALUES ('players', 2025, 'test-v1', 'published') RETURNING id"
        ).fetchone()[0]
        self.calc_db.execute(
            """INSERT INTO agg.player_power(season_id, player_id, role, team_id, matches, minutes, total, rate, eligible, score, run_id)
               VALUES (2025, %s, 'FW', %s, 10, 900, 1.0, 0.5, true, 75.0, %s)""",
            (p_opta, th, run_id),
        )
        self.calc_db.execute(
            "INSERT INTO agg.player_grade_editions(season_id, competition_season_id, player_id, grade_count, grade_minutes, zm_sum) VALUES (2025, %s, %s, 5, 450, 1.5)",
            (ed, p_opta),
        )

        class FakeReepIndex:
            def resolve_1to1_detailed(self, et, src_prov, src_key, dst_prov):
                if et == "player" and src_prov == "opta" and src_key == "op_stub_1" and dst_prov == "transfermarkt":
                    return ("reep_95", "tm_stub01", None)
                return (None, None, "miss")

        res = ownership.merge_reep_zero_fact_stubs(
            self.db, reep_index=FakeReepIndex(), calc_conn=self.calc_db, dry_run=False,
        )
        self.assertEqual(res["merged"], 1, res)
        self.assertEqual(
            self.calc_db.execute("SELECT count(*) FROM agg.player_power WHERE player_id=%s", (p_opta,)).fetchone()[0],
            0,
            "PN-95: agg.player_power loser row must be purged by merge_reep_zero_fact_stubs",
        )
        self.assertEqual(
            self.calc_db.execute("SELECT count(*) FROM agg.player_grade_editions WHERE player_id=%s", (p_opta,)).fetchone()[0],
            0,
            "PN-95: agg.player_grade_editions loser row must be purged by merge_reep_zero_fact_stubs",
        )
        # Also verify source code uses FOR UPDATE (not FOR NO KEY UPDATE) on core.players inside merge_reep_zero_fact_stubs
        own_src = (ROOT / "vega" / "panna" / "ownership.py").read_text()
        fn_start = own_src.index("def merge_reep_zero_fact_stubs(")
        fn_end = own_src.index("\ndef ", fn_start + 1)
        fn_body = own_src[fn_start:fn_end]
        self.assertIn("FROM core.players WHERE id = ANY(%s) ORDER BY id FOR UPDATE", fn_body)

    def test_pn98_case_b_surviving_pms_guard_and_phase3_advisory_lock(self):
        """PN-98: PN-87 Case B must demote (not delete) lineup_players when surviving PMS cannot be purged; repair_phase3_cleanup must respect vega_v2_panna_sync lock."""
        from vega.panna import reconcile

        self._reset()
        _, ed, th, ta, mid = self._seed_comp_teams_match(omid="om_pn98b", pitch_key="m_pn98b")
        starters = [self._mk_player(f"S98 {i}", okey=f"op_s98_{i}") for i in range(11)]
        p_ghost = self._mk_player("Ghost With Pitch PMS", okey="op_ghost98", pitch_key="p_gh98")
        for idx, sp in enumerate(starters):
            self.db.execute(
                "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
                (mid, th, sp),
            )
            self.db.execute(
                "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, formation_place, opta_player_key) VALUES (2025, %s, %s, %s, 90, %s, %s)",
                (mid, th, sp, idx + 1, f"op_s98_{idx}"),
            )
        # Ghost starter has an opta_lineup_details row AND a PitchAPI-owned player_match_stats row (`player_stats` owned by pitchapi -> can_purge_pms=False!)
        self.db.execute(
            "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, %s, %s, %s, true)",
            (mid, th, p_ghost),
        )
        self.db.execute(
            "INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, minutes_played, formation_place, opta_player_key) VALUES (2025, %s, %s, %s, 0, NULL, 'op_ghost98')",
            (mid, th, p_ghost),
        )
        self.db.execute(
            "INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, minutes_played) VALUES (2025, %s, %s, %s, 15)",
            (mid, th, p_ghost),
        )
        self.db.execute(
            "INSERT INTO ops.family_provenance(match_id, family, provider) VALUES (%s, 'lineups', 'opta'), (%s, 'player_stats', 'pitchapi')",
            (mid, mid),
        )

        with tempfile.TemporaryDirectory() as td:
            lu_path = _write_parquet(
                Path(td) / "opta_lineups.parquet",
                {
                    "match_id": ["om_pn98b"] * 11,
                    "team_id": ["ot_h"] * 11,
                    "player_id": [f"op_s98_{i}" for i in range(11)],
                    "position": ["Defender"] * 11,
                    "formation_place": list(range(1, 12)),
                    "minutes_played": [90.0] * 11,
                    "sub_on_minute": [None] * 11,
                },
            )
            ps_path = _write_parquet(
                Path(td) / "opta_player_stats.parquet",
                {
                    "match_id": ["om_pn98b"] * 11,
                    "team_id": ["ot_h"] * 11,
                    "player_id": [f"op_s98_{i}" for i in range(11)],
                    "minsPlayed": [90.0] * 11,
                    "touches": [40.0] * 11,
                },
            )
            out = reconcile.repair_opta_over11_starters(
                self.db, opta_lineups_path=lu_path, opta_player_stats_path=ps_path, calc_conn=self.calc_db, dry_run=False,
            )
            # Surviving PitchAPI PMS exists and cannot be purged -> MUST NOT orphan PMS by deleting lineup_players!
            lp_row = self.db.execute(
                "SELECT is_starter FROM core.lineup_players WHERE season_id=2025 AND match_id=%s AND player_id=%s",
                (mid, p_ghost),
            ).fetchone()
            self.assertIsNotNone(lp_row, f"PN-98: Case B must preserve lineup_players (demoting is_starter=False) when surviving PMS cannot be purged: {out}")
            self.assertFalse(lp_row[0], "PN-98: Case B surviving-PMS player must be demoted to is_starter=False")

        # Verify repair_phase3_cleanup respects vega_v2_panna_sync advisory lock when held by another session
        with psycopg.connect(DSN, autocommit=True) as locker:
            self.assertTrue(locker.execute("SELECT pg_try_advisory_lock(hashtextextended('vega_v2_panna_sync', 0))").fetchone()[0])
            try:
                locked_out = reconcile.repair_phase3_cleanup(self.db, calc_conn=self.calc_db, dry_run=False, run_phantom_pms=False)
                self.assertEqual(locked_out.get("status"), "skipped_locked", f"PN-98: repair_phase3_cleanup must skip when vega_v2_panna_sync lock is held: {locked_out}")
            finally:
                locker.execute("SELECT pg_advisory_unlock(hashtextextended('vega_v2_panna_sync', 0))")

    def test_r1_p0_p1_repair_opta_events_download_guards_schema_and_old_player_versions(self):
        """R1 P0/P1/P2: repair_opta_events without path uses catalog+sync (no .github_release), protects retired PitchAPI & archive matches, validates schema, marks provenance, bumps old assist player version."""
        from vega.panna import catalog as panna_catalog
        from vega.panna import ingest

        self._reset()
        cid, ed, th, ta, mid_opta = self._seed_comp_teams_match(omid="om_ok_r1")
        # 1) Retired PitchAPI match (no family_provenance, source='pitchapi', is_current=false pitchapi key) -> MUST be skipped!
        mid_ret_pitch = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source, home_score, away_score)
               VALUES (%s, 2025, %s, %s, %s, 'finished', 'pitchapi', 1, 0) RETURNING id""",
            (ed, th, ta, date(2025, 11, 11)),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_ret_pitch',%s,true), ('match','pitchapi','m_ret_pitch',%s,false)",
            (mid_ret_pitch, mid_ret_pitch),
        )
        # 2) Archive / open_matchday match linked to Opta key without PitchAPI key -> MUST be skipped!
        mid_arch = self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, home_team_id, away_team_id, match_date, status, source, home_score, away_score)
               VALUES (%s, 2025, %s, %s, %s, 'finished', 'open_matchday', 1, 0) RETURNING id""",
            (ed, th, ta, date(2025, 11, 12)),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id, is_current) VALUES ('match','opta','om_arch_r1',%s,true)",
            (mid_arch, ),
        )
        p1 = self._mk_player("Scorer R1", okey="op_sc_r1")
        p_assist = self._mk_player("Old Assist R1", okey="op_as_r1")
        # Seed legacy Opta goal with leaked assist_player_id on mid_opta AND existing PitchAPI/archive events on protected matches
        self.db.execute(
            """INSERT INTO core.match_events(season_id, match_id, team_id, seq, event_type, minute, period, player_id, related_player_id, is_own_goal, is_penalty)
               VALUES
                 (2025, %s, %s, 1, 'goal', 15, 'first_half', %s, %s, false, false),
                 (2025, %s, %s, 1, 'goal', 20, 'first_half', %s, NULL, false, false),
                 (2025, %s, %s, 1, 'goal', 25, 'first_half', %s, NULL, false, false)""",
            (mid_opta, th, p1, p_assist, mid_ret_pitch, th, p1, mid_arch, th, p1),
        )
        with tempfile.TemporaryDirectory() as td:
            good_pq = _write_parquet(
                Path(td) / "opta_events.parquet",
                {
                    "match_id": ["om_ok_r1", "om_ret_pitch", "om_arch_r1"],
                    "team_id": ["ot_h", "ot_h", "ot_h"],
                    "event_id": ["e1", "e2", "e3"],
                    "event_type": ["goal", "goal", "goal"],
                    "minute": [15.0, 99.0, 88.0],
                    "second": [0.0, 0.0, 0.0],
                    "player_id": ["op_sc_r1", "op_sc_r1", "op_sc_r1"],
                    "player_off_id": [None, None, None],
                    "player_on_id": [None, None, None],
                },
            )
            # P0: calling repair_opta_events with opta_events_path=None MUST NOT import non-existent .github_release
            # AND must correctly unpack real _materialize_ephemeral's 4-tuple (local_p, should_delete, sha256, size)!
            fake_assets = [{"release_tag": "opta-latest", "name": "opta_events.parquet", "path": str(good_pq)}]
            with patch.object(panna_catalog, "discover_github_assets", return_value=fake_assets):
                res = ingest.repair_opta_events(self.db, None, dry_run=False)
            self.assertEqual(res["matches_repaired"], 1, res)
            self.assertGreaterEqual(res["skipped_non_opta"], 2, res)
            # Protected PitchAPI & archive matches kept their original minute (20, 25), NOT overwritten with 99/88!
            self.assertEqual(
                self.db.execute("SELECT minute FROM core.match_events WHERE season_id=2025 AND match_id=%s", (mid_ret_pitch,)).fetchone()[0],
                20,
            )
            self.assertEqual(
                self.db.execute("SELECT minute FROM core.match_events WHERE season_id=2025 AND match_id=%s", (mid_arch,)).fetchone()[0],
                25,
            )
            # Provenance recorded on repaired Opta match!
            self.assertEqual(
                self.db.execute("SELECT provider::text FROM ops.family_provenance WHERE match_id=%s AND family='events'", (mid_opta,)).fetchone(),
                ("opta",),
            )
            # Old assist player got its ops.resource_versions bumped!
            self.assertIsNotNone(
                self.db.execute("SELECT version FROM ops.resource_versions WHERE resource_kind='player' AND resource_id=%s", (p_assist,)).fetchone(),
                "PN-94 R1 P2: stripped old assist_player_id must get ops.resource_versions bumped",
            )
            # P1: missing required column (player_off_id) raises ValueError instead of silently wiping sub actors
            bad_pq = _write_parquet(
                Path(td) / "bad_events.parquet",
                {"match_id": ["om_ok_r1"], "team_id": ["ot_h"], "event_type": ["substitution"], "minute": [60.0], "second": [0.0], "player_id": [None]},
            )
            with self.assertRaises(ValueError):
                ingest.repair_opta_events(self.db, bad_pq, dry_run=True)

    def test_r1_p0_identity_merge_4tuple_and_post_commit_agg_purge_outside_bisect(self):
        """R1 P0/P1: identity._merge must unpack 4-tuples with row[0], pass calc_conn to merge_teams, and run post-commit agg purge outside bisection try."""
        from vega.sources import identity as id_mod

        self._reset()
        _, ed, t_keep, t_drop, _mid = self._seed_comp_teams_match(omid="om_id98")
        # Seed agg.team_season_stats on t_drop
        self.calc_db.execute(
            """INSERT INTO agg.team_season_stats(
                   season_id, competition_season_id, team_id, matches,
                   won, drawn, lost, goals_for, goals_against, points, clean_sheets
               ) VALUES (2025, %s, %s, 5, 2, 1, 2, 6, 5, 7, 1)""",
            (ed, t_drop),
        )
        found = [(t_drop, t_keep, "opta", "Away FC")]
        cols = id_mod.team_columns(self.db, [t_drop])
        merged = id_mod._merge(self.db, found, cols, calc_conn=self.calc_db)
        self.assertEqual(merged, 1)
        self.assertEqual(
            self.calc_db.execute("SELECT count(*) FROM agg.team_season_stats WHERE team_id=%s", (t_drop,)).fetchone()[0],
            0,
            "R1 P0: identity._merge must purge agg.* rows for 4-tuple loser team_id without ValueError",
        )
        # Also verify post-commit purge error does NOT trigger bisection re-merge!
        t_drop2 = self.db.execute("INSERT INTO core.teams(name, country_code) VALUES ('Dup2 FC', 'FRA') RETURNING id").fetchone()[0]
        found2 = [(t_drop2, t_keep, "opta", "Dup2 FC")]
        cols2 = id_mod.team_columns(self.db, [t_drop2])
        with patch("vega.panna.reconcile.purge_merged_team_agg", side_effect=psycopg.errors.DeadlockDetected("agg deadlock")):
            with self.assertRaises(psycopg.errors.DeadlockDetected):
                id_mod._merge(self.db, found2, cols2, calc_conn=self.calc_db)
        self.assertEqual(
            self.db.execute("SELECT merged_into FROM core.teams WHERE id=%s", (t_drop2,)).fetchone()[0],
            t_keep,
        )

    def test_r1_p1_stub_merge_probable_lineups_cascade_and_unprivileged_incomplete(self):
        """R1 P1: merge_reep_zero_fact_stubs deletes parent agg.match_probable_lineups (no 10-man side, incl. replaces_player_id) and marks status='incomplete' when unprivileged."""
        from vega.panna import ownership

        self._reset()
        _, _ed, th, _ta, mid = self._seed_comp_teams_match(omid="om_mpl95")
        p_opta = self._mk_player("Prob Loser", okey="op_mpl_1", dob=date(1999, 1, 5), country="FRA")
        p_stub = self._mk_player("Prob Loser", pitch_key="p_mpl01", tm_key="tm_mpl01", dob=date(1999, 1, 5), country="FRA")
        p_mate = self._mk_player("Prob Mate", okey="op_mpl_2", dob=date(1999, 2, 5), country="FRA")
        # Seed probable lineup with p_mate replacing p_opta (`replaces_player_id = p_opta`)!
        self.calc_db.execute(
            """INSERT INTO agg.match_probable_lineups(match_id, season_id, team_id, side, method, computed_at, basis_lineups, basis_from, basis_to, formation)
               VALUES (%s, 2025, %s, 'home', 'probable-v1', now(), 5, %s, %s, '4-3-3')""",
            (mid, th, date(2025, 10, 1), date(2025, 11, 1)),
        )
        self.calc_db.execute(
            """INSERT INTO agg.match_probable_lineup_players(match_id, team_id, player_id, role, ord, share, replaces_player_id)
               VALUES (%s, %s, %s, 'starter', 1, 0.8, %s)""",
            (mid, th, p_mate, p_opta),
        )

        class FakeReepIndex:
            def resolve_1to1_detailed(self, et, src_prov, src_key, dst_prov):
                if et == "player" and src_prov == "opta" and src_key == "op_mpl_1" and dst_prov == "transfermarkt":
                    return ("reep_mpl", "tm_mpl01", None)
                return (None, None, "miss")

        res = ownership.merge_reep_zero_fact_stubs(self.db, reep_index=FakeReepIndex(), calc_conn=self.calc_db, dry_run=False)
        self.assertEqual(res["merged"], 1, res)
        self.assertEqual(
            self.calc_db.execute("SELECT count(*) FROM agg.match_probable_lineups WHERE match_id=%s AND team_id=%s", (mid, th)).fetchone()[0],
            0,
            "R1 P1: parent agg.match_probable_lineups must be cascade-deleted when loser is referenced via replaces_player_id or player_id",
        )
        # Unprivileged call (vega_collect role, no calc_conn) must return status='incomplete'!
        p_opta2 = self._mk_player("NoPriv Loser", okey="op_np_1", dob=date(1999, 3, 5), country="FRA")
        p_stub2 = self._mk_player("NoPriv Loser", pitch_key="p_np01", tm_key="tm_np01", dob=date(1999, 3, 5), country="FRA")

        class FakeReepIndex2:
            def resolve_1to1_detailed(self, et, src_prov, src_key, dst_prov):
                if et == "player" and src_prov == "opta" and src_key == "op_np_1" and dst_prov == "transfermarkt":
                    return ("reep_np", "tm_np01", None)
                return (None, None, "miss")

        with psycopg.connect(DSN, autocommit=True) as collect_conn:
            collect_conn.execute("SET ROLE vega_collect")
            res_np = ownership.merge_reep_zero_fact_stubs(collect_conn, reep_index=FakeReepIndex2(), calc_conn=None, dry_run=False)
        self.assertEqual(res_np["status"], "incomplete", f"R1 P1: unprivileged merge_reep_zero_fact_stubs must return incomplete: {res_np}")

    def test_r1_p1_lazy_calc_conn_not_opened_on_repair_duplicate_entities_dry_run(self):
        """R1 P1: repair_duplicate_entities(..., dry_run=True) must NOT eagerly activate _LazyCalcConn."""
        from vega.panna import __main__ as panna_main
        from vega.panna import reconcile

        self._reset()
        opened = []
        lazy = panna_main._LazyCalcConn("postgresql://fake/calc", connect_fn=lambda u, **k: opened.append(u))
        try:
            reconcile.repair_duplicate_entities(self.db, calc_conn=lazy, dry_run=True)
            self.assertFalse(lazy.is_open, "R1 P1: repair_duplicate_entities(dry_run=True) must NOT open _LazyCalcConn")
            self.assertEqual(opened, [])
        finally:
            lazy.close()


if __name__ == "__main__":
    unittest.main()
