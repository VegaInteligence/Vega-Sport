"""Vague 2 Worker & BDD optimisations (#159–#165, #168–#170), written red-before-code.

Failure modes documented in docs/calculs/09-audit-2026-11/FAILURE_MODES_OPTIMISATIONS.md (VAGUE2-1..12).
"""

import base64
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import types
import unittest
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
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
class Vague2WorkerOptimisationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = fresh(DSN)
        cls.x = cls.db.execute

    @classmethod
    def tearDownClass(cls):
        for schema in ("api", "ops", "agg", "core"):
            cls.db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        cls.db.close()

    def _fresh_db(self):
        type(self).db = fresh(DSN, self.db)
        type(self).x = type(self).db.execute

    def test_VAGUE2_1_step_timing_job_lag_emf_and_score_lag_alarm(self):
        from vega import jobs, worker

        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        self.x("DELETE FROM ops.fetch_jobs")
        jid = jobs.enqueue(self.db, "score", "summary", entity_type="match", entity_id=999001, run_after=now - timedelta(seconds=120))
        claimed = jobs.claim(self.db, "score", now=now)
        self.assertEqual(claimed["id"], jid)
        self.assertIn("run_after", claimed, "jobs.claim must return run_after for JobLagSeconds")
        self.assertEqual(claimed["run_after"], now - timedelta(seconds=120))

        self.assertTrue(hasattr(worker, "emit_metric"), "worker.emit_metric must exist")
        buf = io.StringIO()
        prev = os.environ.get("VEGA_EMF_METRICS")
        os.environ["VEGA_EMF_METRICS"] = "1"
        try:
            with contextlib.redirect_stdout(buf):
                worker.emit_metric("calculate", 42, outcome="ok", lane="score", lag_seconds=120.0, jobs_done=1)
        finally:
            if prev is None:
                os.environ.pop("VEGA_EMF_METRICS", None)
            else:
                os.environ["VEGA_EMF_METRICS"] = prev
        lines = [line.strip() for line in buf.getvalue().splitlines() if line.strip()]
        self.assertTrue(any("step=calculate ms=42 outcome=ok" in line for line in lines), lines)
        emf_lines = [json.loads(line) for line in lines if line.startswith("{")]
        self.assertTrue(emf_lines, f"expected EMF JSON line when VEGA_EMF_METRICS=1, got {lines}")
        emf = emf_lines[0]
        self.assertEqual(emf["_aws"]["CloudWatchMetrics"][0]["Namespace"], "Vega/Worker")
        dims = emf["_aws"]["CloudWatchMetrics"][0]["Dimensions"]
        for dset in dims:
            self.assertTrue(set(dset) <= {"Step", "Lane"}, f"high-cardinality dimension forbidden: {dset}")

        alerts_yaml = (REPO / "infra/aws/alerts.yaml").read_text(encoding="utf-8")
        self.assertIn("ScoreLagAlarm:", alerts_yaml)
        self.assertIn("vega-v2-worker-score-lag", alerts_yaml)
        self.assertIn("JobLagSeconds", alerts_yaml)

    def test_VAGUE2_2_calc_process_selective_dirty_and_skip_locked(self):
        from vega import calculator, worker
        from vega.normalize import EntityRef, NormalizedFamily
        from vega.store import Store

        worker_yaml = (REPO / "infra/aws/worker.yaml").read_text(encoding="utf-8")
        self.assertIn("--calc-work", worker_yaml)
        self.assertIn("--side-work, ecs", worker_yaml)
        self.assertIn("--side-work, once", worker_yaml)
        self.assertIn("StopTimeout: 60", worker_yaml.split("BackfillTask:", 1)[1])
        self.assertTrue(hasattr(worker, "calc_loop"), "worker.calc_loop must exist for dedicated 4th calc process")

        self._fresh_db()
        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_111111", {"name": "Ligue Test", "country_code": "FRA"})
            cs, sid = store.edition(comp, "2026/2027")
            store.entity("team", "t_111111", {"name": "Home FC"})
            store.entity("team", "t_222222", {"name": "Away FC"})
            store.entity("player", "p_111111", {"name": "Player One"})
        summary = NormalizedFamily(
            rows={
                "core.matches": [
                    {
                        "id": "m_111111",
                        "home_team_id": "t_111111",
                        "away_team_id": "t_222222",
                        "home_score": 2,
                        "away_score": 1,
                        "status": "finished",
                        "match_date": "2026-10-01",
                    }
                ]
            }
        )
        mids = store.save_matches(summary, cs, family="summary")
        mid = mids[0]
        kinds_after_summary = {
            r[0] for r in self.x("SELECT scope_kind::text FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,)).fetchall()
        }
        self.assertIn("competition_season", kinds_after_summary)

        # Drain full scope first
        self.assertGreater(calculator.process_dirty(self.db), 0)
        self.x("DELETE FROM ops.dirty_scopes")

        # Detail family must NOT mark competition_season, only team_season / player_season
        pstats = NormalizedFamily(
            rows={
                "core.player_match_stats": [
                    {
                        "team_id": "t_111111",
                        "player_id": "p_111111",
                        "minutes_played": 90,
                        "goals": 1,
                        "assists": 0,
                    }
                ]
            }
        )
        store.save_family(mid, "player_stats", pstats)
        kinds_after_detail = {
            r[0] for r in self.x("SELECT scope_kind::text FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,)).fetchall()
        }
        self.assertNotIn("competition_season", kinds_after_detail, "detail family must not force full competition_season dirty")
        self.assertIn("player_season", kinds_after_detail)
        self.assertIn("team_season", kinds_after_detail)

        # Non-blocking skip when another connection holds advisory lock (92002, cs)
        with psycopg.connect(DSN, autocommit=False) as blocker:
            blocker.execute("SELECT pg_advisory_xact_lock(92002, %s)", (cs,))
            t0 = time.monotonic()
            done_while_locked = calculator.process_dirty(self.db)
            elapsed = time.monotonic() - t0
            self.assertEqual(done_while_locked, 0, "process_dirty must skip already-locked edition immediately")
            self.assertLess(elapsed, 1.5, f"process_dirty blocked on locked edition ({elapsed:.2f}s)")
            blocker.rollback()

        # Incremental pass skips STANDINGS_SQL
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

        done_inc = calculator.process_dirty(Spy())
        self.assertGreater(done_inc, 0)
        self.assertFalse(
            any("INSERT INTO agg.standings" in q for q in sqls),
            "incremental detail pass must skip STANDINGS_SQL",
        )

    def test_VAGUE2_3_previous_year_before_current_and_digest_level_stale(self):
        from vega import actions, breakout, embedding, forecast, inplay, level, models, power, returns, xg

        calls = []
        orig = {
            "elo": power.refresh_elo,
            "players": power.refresh_players,
            "prev": power.previous_year_changed,
            "levels": models.refresh_levels,
            "strength": models.refresh_strength,
            "squad": models.refresh_squad_profiles,
            "forecast": forecast.refresh,
            "inplay": inplay.refresh,
            "xg": xg.refresh,
            "embedding": embedding.refresh,
            "breakout": breakout.refresh,
            "actions": actions.refresh,
            "returns": returns.refresh,
        }
        from vega import team_fit

        orig_tf = team_fit.refresh
        try:
            power.refresh_elo = lambda conn: calls.append(("elo", None))
            power.previous_year_changed = lambda conn, s: True
            power.refresh_players = lambda conn, s: calls.append(("players", s))
            models.refresh_levels = lambda conn, s: None
            models.refresh_strength = lambda conn, s: None
            models.refresh_squad_profiles = lambda conn, s: None
            forecast.refresh = lambda conn, s: None
            inplay.refresh = lambda conn: None
            xg.refresh = lambda conn, s: None
            embedding.refresh = lambda conn, s: None
            team_fit.refresh = lambda conn, s: None
            breakout.refresh = lambda conn, s: None
            actions.refresh = lambda conn, s: None
            returns.refresh = lambda conn, d: None
            models.refresh_daily(self.db, 2025, elo=True)
        finally:
            power.refresh_elo = orig["elo"]
            power.refresh_players = orig["players"]
            power.previous_year_changed = orig["prev"]
            models.refresh_levels = orig["levels"]
            models.refresh_strength = orig["strength"]
            models.refresh_squad_profiles = orig["squad"]
            forecast.refresh = orig["forecast"]
            inplay.refresh = orig["inplay"]
            xg.refresh = orig["xg"]
            embedding.refresh = orig["embedding"]
            team_fit.refresh = orig_tf
            breakout.refresh = orig["breakout"]
            actions.refresh = orig["actions"]
            returns.refresh = orig["returns"]

        self.assertEqual(
            calls,
            [("elo", None), ("players", 2024), ("players", 2025)],
            f"refresh_daily must run elo, then S-1 before S, got {calls}",
        )

        # Content-digest level.stale check
        self._fresh_db()
        from psycopg.types.json import Jsonb
        from vega.store import Store

        with self.db.transaction():
            s24 = Store(self.db).season("2024/2025")
            s25 = Store(self.db).season("2025/2026")
            tid = Store(self.db).entity("team", "t_lvl1", {"name": "Level FC"})
            pid = Store(self.db).entity("player", "p_lvl1", {"name": "Level Player"})
        for s in (s24, s25):
            self.x(
                "INSERT INTO agg.power_runs(kind,season_id,method_version,status,finished_at,players) VALUES('players',%s,%s,'published',now(),1)",
                (s, power.METHOD_VERSION),
            )
        r24 = self.x(
            "INSERT INTO agg.level_runs(season_id,version,status,started_at,finished_at,players,settings) VALUES(%s,%s,'published',now() - interval '2 hours',now() - interval '2 hours',1,%s) RETURNING id",
            (s24, level.LEVEL_VERSION, Jsonb(level.SETTINGS)),
        ).fetchone()[0]
        self.x(
            """INSERT INTO agg.player_level_cells(season_id,player_id,position,team_id,minutes,finishing_minutes,creation_minutes,
                 progression_minutes,defence_minutes,retention_minutes,finishing_sum,creation_sum,progression_sum,defence_sum,retention_sum,
                 keeper_minutes,goals_prevented,run_id)
               VALUES(%s,%s,'centre_back',%s,900,900,900,900,900,900,1,2,3,4,5,0,0,%s)""",
            (s24, pid, tid, r24),
        )
        digest24 = self.x("SELECT agg.level_cells_digest(%s::smallint, %s)", (s24, level.LEVEL_VERSION)).fetchone()[0]
        self.assertTrue(digest24)
        self.x(
            "INSERT INTO agg.level_runs(season_id,version,status,started_at,finished_at,players,settings,prev_digest) VALUES(%s,%s,'published',now() - interval '1 hour',now() - interval '1 hour',1,%s,%s)",
            (s25, level.LEVEL_VERSION, Jsonb(level.SETTINGS), digest24),
        )
        # Recompute 2024 later with IDENTICAL cells -> 2025 must NOT become stale
        self.x("UPDATE agg.level_runs SET started_at = now() WHERE id = %s", (r24,))
        self.assertEqual(level.stale(self.db), [], "unchanged S-1 cells must not cascade staleness to S")
        # Now change 2024 cell -> 2025 MUST become stale
        self.x("UPDATE agg.player_level_cells SET defence_sum = 99 WHERE run_id = %s", (r24,))
        self.assertEqual(level.stale(self.db), [s25], "changed S-1 cells must mark S stale")

    def test_VAGUE2_4_store_caches_bloat_free_assets_single_select_and_batched_family(self):
        from vega.normalize import EntityRef, NormalizedFamily
        from vega.store import Store

        self._fresh_db()
        store = Store(self.db)
        url = "https://cdn.pitchapi.dev/players/p_asset1.webp"
        with self.db.transaction():
            comp = store.entity("competition", "l_a1", {"name": "League A", "country_code": "FRA"})
            cs, _ = store.edition(comp, "2026/2027")
            store.entity("team", "t_a1", {"name": "Club A", "country_code": "FRA"})
            store.entity("team", "t_a2", {"name": "Club B", "country_code": "FRA"})
            for i in range(15):
                store.entity("player", f"p_b{i:04d}", {"name": f"Player {i}", "country_code": "FRA", "image_url": url})
        # Check n_tup_upd on core.assets after repeating same image_url 20 times
        self.x("SELECT pg_stat_clear_snapshot()")
        before_upd = self.x("SELECT n_tup_upd FROM pg_stat_user_tables WHERE schemaname='core' AND relname='assets'").fetchone()[0]
        for _ in range(10):
            with self.db.transaction():
                store.entity("player", "p_b0000", {"name": "Player 0", "country_code": "FRA", "image_url": url})
        self.x("SELECT pg_stat_force_next_flush()")
        time.sleep(0.05)
        self.x("SELECT pg_stat_clear_snapshot()")
        after_upd = self.x("SELECT n_tup_upd FROM pg_stat_user_tables WHERE schemaname='core' AND relname='assets'").fetchone()[0]
        self.assertEqual(after_upd - before_upd, 0, "core.assets upsert must not generate heap UPDATEs on conflict")

        # Savepoint rollback must NOT poison tx cache
        with self.db.transaction():
            with store._tx_cache():
                try:
                    with self.db.transaction():
                        with store._tx_cache():
                            store.entity("player", "p_rolled", {"name": "Rolled Back"})
                            raise RuntimeError("abort savepoint")
                except RuntimeError:
                    pass
                self.assertFalse(store.has("player", "p_rolled"), "rolled-back entity must not remain in tx cache")

        # Batched save_family + tx resolve cache
        mid = store.save_matches(
            NormalizedFamily(
                rows={
                    "core.matches": [
                        {
                            "id": "m_batch1",
                            "home_team_id": "t_a1",
                            "away_team_id": "t_a2",
                            "home_score": 1,
                            "away_score": 0,
                            "status": "finished",
                            "match_date": "2026-10-02",
                        }
                    ]
                }
            ),
            cs,
            family="summary",
        )[0]
        batch = NormalizedFamily(
            rows={
                "core.player_match_stats": [
                    {"team_id": "t_a1", "player_id": f"p_b{i:04d}", "minutes_played": 90, "goals": 0, "assists": 0}
                    for i in range(15)
                ]
            },
            references=[EntityRef("team", "t_a1", fields={"name": "Club A", "country_code": "FRA"})]
            + [EntityRef("player", f"p_b{i:04d}", fields={"name": f"Player {i}", "country_code": "FRA", "image_url": url}) for i in range(15)],
        )
        queries = []
        real = self.db

        class CountingCur:
            def __init__(self, cur):
                self._cur = cur

            def __enter__(self):
                self._cur.__enter__()
                return self

            def __exit__(self, *a):
                return self._cur.__exit__(*a)

            def executemany(self, q, seq):
                queries.append(("executemany", str(q), len(seq)))
                return self._cur.executemany(q, seq)

            def __getattr__(self, n):
                return getattr(self._cur, n)

        class CountingConn:
            def __getattr__(self, name):
                return getattr(real, name)

            def transaction(self):
                return real.transaction()

            def cursor(self, *a, **kw):
                return CountingCur(real.cursor(*a, **kw))

            def execute(self, q, params=None, **kw):
                queries.append(("execute", str(q), 1))
                return real.execute(q, params, **kw)

        counted_store = Store(CountingConn())
        counted_store.save_family(mid, "player_stats", batch)
        resolve_selects = [q for kind, q, _ in queries if "FROM core.provider_ids WHERE entity_type=%s" in q]
        # 16 unique entities (1 team + 15 players) resolved in references(), then 0 extra resolves in _row()!
        self.assertLessEqual(len(resolve_selects), 18, f"expected cached resolves in save_family, got {len(resolve_selects)}")
        pms_exec = [q for kind, q, _ in queries if kind == "execute" and "INSERT INTO core.player_match_stats" in q]
        pms_many = [n for kind, q, n in queries if kind == "executemany" and "player_match_stats" in q]
        self.assertEqual(len(pms_exec), 0, "save_family must batch inserts instead of row-by-row execute()")
        self.assertEqual(sum(pms_many), 15, f"expected executemany batch of 15 rows, got {pms_many}")

        # Existing Opta entity: <= 1 SELECT on core.players and no redundant queue_first_seen
        pid0 = store.resolve("player", "p_b0000")
        self.x("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES('player','opta','opta_p0',%s,true)", (pid0,))
        queries.clear()
        with self.db.transaction():
            counted_store.entity("player", "p_b0000", {"name": "Player 0", "country_code": "FRA"})
        player_selects = [q for _, q, _ in queries if "FROM core.players WHERE id=%s" in q]
        ref_state_inserts = [q for _, q, _ in queries if "ops.reference_state" in q]
        self.assertLessEqual(len(player_selects), 1, f"expected <=1 SELECT on core.players, got {len(player_selects)}")
        self.assertEqual(len(ref_state_inserts), 0, "already-known entity must not re-run queue_first_seen")

    def test_VAGUE2_5_shared_rate_bucket_and_retry_jitter(self):
        from vega.pitchapi import DbPacer, PitchClient

        self._fresh_db()
        t0 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
        w1 = self.x("SELECT ops.acquire_rate_slot('pitchapi', 500, %s)", (t0,)).fetchone()[0]
        w2 = self.x("SELECT ops.acquire_rate_slot('pitchapi', 500, %s)", (t0,)).fetchone()[0]
        w3 = self.x("SELECT ops.acquire_rate_slot('pitchapi', 500, %s)", (t0,)).fetchone()[0]
        self.assertAlmostEqual(w1, 0.0, places=3)
        self.assertAlmostEqual(w2, 0.5, places=3)
        self.assertAlmostEqual(w3, 1.0, places=3)
        self.x("SELECT ops.slow_rate_bucket('pitchapi', 1000, 600, %s)", (t0,))
        w4 = self.x("SELECT ops.acquire_rate_slot('pitchapi', 500, %s)", (t0 + timedelta(seconds=2),)).fetchone()[0]
        w5 = self.x("SELECT ops.acquire_rate_slot('pitchapi', 500, %s)", (t0 + timedelta(seconds=2),)).fetchone()[0]
        self.assertAlmostEqual(w4, 0.0, places=3)
        self.assertAlmostEqual(w5, 1.0, places=3, msg="shared 429 cooldown must slow all processes to 1.0s")

        # Jitter in [0%, +50%] on exponential backoff, capped Retry-After at 30s, exact Retry-After: 2 preserved
        waits = []
        seq = iter([(500, {}, b""), (429, {"Retry-After": "3600"}, b'{"error":{"code":"RATE_LIMIT_EXCEEDED"}}'), (200, {}, b'{"data":[]}')])
        c = PitchClient("pk_test_1234", interval=0, retries=3, transport=lambda *_: next(seq), sleep=waits.append, jitter=lambda base: base * 1.25)
        self.assertEqual(c.fetch("/leagues").data, [])
        self.assertAlmostEqual(waits[0], 0.625, places=4)
        self.assertEqual(waits[1], 30.0, "Retry-After must be capped at 30s")

        # DbPacer integration
        pacer = DbPacer(self.db, bucket="test_pacer", clock=lambda: t0 + timedelta(seconds=10))
        p_waits = []
        c2 = PitchClient("pk_test_1234", interval=0.5, pacer=pacer, transport=lambda *_: (200, {}, b'{"data":[]}'), sleep=p_waits.append)
        c2.fetch("/leagues")
        c2.fetch("/leagues")
        self.assertTrue(any(abs(w - 0.5) < 0.05 for w in p_waits), f"expected 0.5s shared wait, got {p_waits}")

    def test_VAGUE2_6_urllib3_pooling_and_requirements(self):
        import urllib3
        from vega import media
        from vega.pitchapi import PitchClient
        from vega.sources import http as source_http

        reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        m = re.search(r"(?m)^urllib3==(\d+)\.(\d+)\.(\d+)\s*$", reqs)
        self.assertIsNotNone(m, "requirements.txt must pin urllib3==x.y.z")
        ver = tuple(int(p) for p in m.groups())
        # GH #374: Dependabot CVE-2026-97687, CVE-2026-97688, CVE-2026-97689 patched in urllib3 >= 2.8.0.
        self.assertGreaterEqual(ver, (2, 8, 0), f"urllib3 must be >= 2.8.0 to patch CVE-2026-97687/88/89, found {ver}")

        c = PitchClient("pk_test_1234")
        self.assertIsInstance(getattr(c, "_pool", None), urllib3.PoolManager)
        getter = source_http.json_getter()
        self.assertIsInstance(getattr(getter, "pool", None), urllib3.PoolManager)
        dl = media.downloader()
        self.assertIsInstance(getattr(dl, "pool", None), urllib3.PoolManager)

    def test_VAGUE2_7_daily_steps_persisted_across_restart(self):
        from vega import award, lineup
        from vega.store import Store
        from vega.worker import RETRY_DAILY_AFTER, Worker

        self._fresh_db()
        now = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
        calls = []

        def make_worker(ts):
            w = Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: ts, cohort_delay=0)
            real = w.calc_conn

            class Spy:
                def __getattr__(self, name):
                    return getattr(real, name)

                def execute(self, q, *a, **kw):
                    s = str(q)
                    if "analyze_partitioned" in s:
                        calls.append("analyze")
                    elif "refresh_archive_seasons" in s:
                        calls.append("archives")
                    elif "purge_old_fetch_log" in s:
                        calls.append("purge")
                    return real.execute(q, *a, **kw)

            w.calc_conn = Spy()
            return w

        orig_due = award.due
        orig_lineup = lineup.refresh
        award.due = lambda conn: []
        lineup.refresh = lambda conn: None
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                make_worker(now).daily()
            self.assertEqual(calls, ["analyze", "purge", "archives"])
            steps_in_db = {r[0] for r in self.x("SELECT step FROM ops.daily_steps WHERE last_success_on=%s", (now.date(),)).fetchall()}
            self.assertTrue({"scope", "archive twins", "analyze", "fetch log purge", "archives", "lineups", "award due"} <= steps_in_db, steps_in_db)

            # Brand-new Worker on same UTC day must NOT replay completed daily steps
            calls.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                make_worker(now + timedelta(minutes=5)).daily()
            self.assertEqual(calls, [], f"fresh Worker replayed daily steps after restart: {calls}")

            # Persisted retry_at survives restart
            w_fail = Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: now, cohort_delay=0)
            with contextlib.redirect_stdout(io.StringIO()):
                ok, _ = w_fail._daily_step(("season", 2026), now, lambda: (_ for _ in ()).throw(RuntimeError("boom")))
            self.assertFalse(ok)
            w_restarted = Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: now + timedelta(minutes=10), cohort_delay=0)
            ran = []
            ok2, _ = w_restarted._daily_step(("season", 2026), now + timedelta(minutes=10), lambda: ran.append(1))
            self.assertFalse(ok2)
            self.assertEqual(ran, [], "restarted Worker must respect persisted retry_at")
            ok3, _ = w_restarted._daily_step(("season", 2026), now + RETRY_DAILY_AFTER + timedelta(seconds=1), lambda: ran.append(1))
            self.assertTrue(ok3)
            self.assertEqual(ran, [1])
        finally:
            award.due = orig_due
            lineup.refresh = orig_lineup

    def test_VAGUE2_8_side_daily_spacing_and_global_models_once_per_pass(self):
        from vega import inplay, models, power, returns, worker
        from vega.store import Store

        self.assertEqual(worker.SIDE_DAILY_EVERY, 300)
        self._fresh_db()
        inplay_calls, returns_calls = [], []
        orig_inplay, orig_returns = inplay.refresh, returns.refresh
        orig_due, orig_elo = worker.due_seasons, power.refresh_elo
        orig_refresh = models.refresh_daily
        orig_stale = power.stale_rankings
        try:
            inplay.refresh = lambda conn: inplay_calls.append(1)
            returns.refresh = lambda conn, d: returns_calls.append(d)
            worker.due_seasons = lambda conn, now: [2025, 2026]
            power.refresh_elo = lambda conn: None
            power.stale_rankings = lambda conn: []
            seen_flags = []

            def spy_daily(conn, season, *, elo=True, global_models=True):
                seen_flags.append((season, elo, global_models))

            models.refresh_daily = spy_daily
            now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
            w = worker.Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: now, cohort_delay=0)
            with contextlib.redirect_stdout(io.StringIO()):
                w.daily()
        finally:
            inplay.refresh, returns.refresh = orig_inplay, orig_returns
            worker.due_seasons, power.refresh_elo = orig_due, orig_elo
            models.refresh_daily = orig_refresh
            power.stale_rankings = orig_stale

        self.assertEqual(seen_flags, [(2026, False, False), (2025, False, False)])
        self.assertEqual(len(inplay_calls), 1, f"inplay.refresh must run once per pass, got {len(inplay_calls)}")
        self.assertEqual(len(returns_calls), 1, f"returns.refresh must run once per pass, got {len(returns_calls)}")

    def test_VAGUE2_9_sigterm_fast_shutdown_and_onlogn_copy_ranks(self):
        from vega import models, power, team_fit, worker
        from vega.pitchapi import PitchClient, PitchError

        # M7: worker.run() skips calculate() when stop() is True
        calc_called = []
        w = worker.Worker.__new__(worker.Worker)
        w.backfill = None
        w.conn = types.SimpleNamespace(closed=False)
        w.calc_conn = types.SimpleNamespace(closed=False)
        w.calc_process = None
        w.calc_enabled = True
        w.side_process = None
        w.reader_process = None
        w.done = 0
        w.calculate = lambda *a, **kw: calc_called.append(1) or 0
        w.publish = lambda *a, **kw: None
        w.run(stop=lambda: True)
        self.assertEqual(calc_called, [], "worker.run() must skip final calculate() when stopped by SIGTERM")

        # M7: PitchClient aborts retry sleep immediately when stop() is True
        c = PitchClient("pk_test_1234", interval=0, retries=2, transport=lambda *_: (500, {}, b""), stop=lambda: True)
        with self.assertRaises(PitchError) as err:
            c.fetch("/leagues")
        self.assertEqual(err.exception.code, "STOPPED")

        # M9: O(n log n) exact parity + COPY in models.py
        models_src = (ROOT / "vega/models.py").read_text(encoding="utf-8")
        self.assertIn("COPY agg.player_role_scores", models_src)
        self.assertIn("COPY agg.team_index", models_src)
        self.assertNotIn("sum(1 for v in values if v > value)", models_src)

        # Parity + speed on 2000 players for team_fit.cohort_centiles
        rows = [("central_midfielder" if i % 2 == 0 else "centre_back", float((i * 17) % 100)) for i in range(2000)]
        t0 = time.monotonic()
        res = team_fit.cohort_centiles(rows)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, f"cohort_centiles too slow on 2000 rows: {elapsed:.2f}s")
        cm_vals = [v for r, v in rows if r == "central_midfielder"]
        for i in (0, 2, 100, 1998):
            self.assertEqual(res[i], team_fit.centile(cm_vals, rows[i][1]))

    def test_VAGUE2_10_rounds_noop_lock92006_media_head_and_h2h_skip(self):
        from vega import jobs, media, planner, rounds
        from vega.store import Store

        self._fresh_db()
        # B2: lock class 92006
        fn_def = self.x("SELECT pg_get_functiondef('ops.ensure_fetch_log_partition(timestamptz)'::regprocedure)").fetchone()[0]
        self.assertIn("92006", fn_def)
        self.assertNotIn("92002", fn_def)

        # B4: media.s3_writer uses ChecksumSHA256 and skips get_object on matching head_object
        body = b"\x89PNG\r\n\x1a\n" + b"payload"
        b64 = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
        calls = []

        class FakeS3:
            def __init__(self):
                self.stored = {}

            def head_object(self, **kw):
                calls.append(("head", kw))
                if kw["Key"] not in self.stored:
                    raise Exception("404")
                return {"ChecksumSHA256": b64, "ContentLength": len(body)}

            def put_object(self, **kw):
                calls.append(("put", kw))
                self.stored[kw["Key"]] = kw["Body"]
                return {"ETag": f'"{hashlib.md5(kw["Body"]).hexdigest()}"'}

            def get_object(self, **kw):
                calls.append(("get", kw))
                return {"Body": io.BytesIO(self.stored[kw["Key"]])}

        s3 = FakeS3()
        writer = media.s3_writer("bucket", client=s3)
        key = "sources/v2/images/test.png"
        writer(key, body, "image/png")
        self.assertEqual(calls[-1][1].get("ChecksumAlgorithm"), "SHA256")
        self.assertEqual(calls[-1][1].get("ChecksumSHA256"), b64)
        calls.clear()
        writer(key, body, "image/png")
        self.assertFalse(any(op == "get" for op, _ in calls), f"existing S3 key with matching ChecksumSHA256 must skip get_object: {calls}")

        # B1: rounds.refresh 0 writes on unchanged open round
        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_r1", {"name": "Ligue R", "country_code": "FRA"})
            cs, sid = store.edition(comp, "2026/2027")
            t1 = store.entity("team", "t_r1", {"name": "R1"})
            t2 = store.entity("team", "t_r2", {"name": "R2"})
            r1 = store.round(cs, "Round 1")
        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        self.x(
            "INSERT INTO core.matches(competition_season_id,season_id,round_id,source,status,home_team_id,away_team_id,kickoff_at,match_date) VALUES(%s,%s,%s,'pitchapi','not_started',%s,%s,%s,'2026-11-30')",
            (cs, sid, r1, t1, t2, now + timedelta(days=1)),
        )
        rounds.refresh(self.db, sid, now)
        writes = []
        real = self.db

        class WriteSpy:
            def __getattr__(self, name):
                return getattr(real, name)

            def transaction(self):
                return real.transaction()

            def execute(self, q, *a, **kw):
                s = str(q).strip().upper()
                if s.startswith(("INSERT", "UPDATE", "DELETE")):
                    writes.append(s[:60])
                return real.execute(q, *a, **kw)

        rounds.refresh(WriteSpy(), sid, now + timedelta(minutes=1))
        self.assertEqual(writes, [], f"unchanged open round must perform 0 writes, got {writes}")

        # B5: h2h skipped when already ok in ops.family_state, kept when absent
        mid = self.x("SELECT id FROM core.matches LIMIT 1").fetchone()[0]
        self.x("DELETE FROM ops.fetch_jobs")
        res_without = jobs.after_finished(self.db, mid, now)
        self.assertEqual(len(res_without["details"]), len(jobs.DETAIL_FAMILIES))
        self.x("DELETE FROM ops.fetch_jobs")
        self.x("INSERT INTO ops.family_state(match_id,family,status,last_success_at) VALUES(%s,'h2h','ok',now())", (mid,))
        res_with = jobs.after_finished(self.db, mid, now)
        self.assertEqual(len(res_with["details"]), len(jobs.DETAIL_FAMILIES) - 1)
        fams = {r[0] for r in self.x("SELECT family::text FROM ops.fetch_jobs WHERE entity_id=%s AND lane='details'", (mid,)).fetchall()}
        self.assertNotIn("h2h", fams)

        self.x("DELETE FROM ops.fetch_jobs")
        self.x("INSERT INTO ops.match_watch(match_id,state) VALUES(%s,'final') ON CONFLICT(match_id) DO UPDATE SET state='final'", (mid,))
        planner.after_summary(self.db, mid, kickoff_at=now - timedelta(hours=3), status="finished", now=now, summary_changed=True)
        fams_corr = {r[0] for r in self.x("SELECT family::text FROM ops.fetch_jobs WHERE entity_id=%s AND lane='details'", (mid,)).fetchall()}
        self.assertNotIn("h2h", fams_corr, "after_summary correction must skip already-ok h2h")

    def test_VAGUE2_11_wikidata_prepare_outside_tx_and_batched_bridge(self):
        import psycopg.pq
        from vega import sources
        from vega.sources import wikidata
        from vega.store import Store

        self._fresh_db()
        self.assertTrue(hasattr(wikidata, "prepare"), "wikidata adapter must implement prepare() outside transaction")
        bridge_src = (ROOT / "sources/bridge.mjs").read_text(encoding="utf-8")
        self.assertIn('command === "clubs"', bridge_src)
        self.assertIn('command === "stadiums"', bridge_src)

        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_wk1", {"name": "Wikidata League", "country_code": "FRA"})
            cs, _ = store.edition(comp, "2026/2027")
            tid = store.entity("team", "t_wk1", {"name": "Wikidata FC", "country_code": "FRA"})
        self.x("UPDATE core.competition_seasons SET is_current=true WHERE id=%s", (cs,))
        self.x("INSERT INTO core.team_seasons(team_id,competition_season_id) VALUES(%s,%s)", (tid, cs))
        self.x("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id,is_current) VALUES('team','uefa','50001',%s,true)", (tid,))

        tx_states = []

        def fake_bridge(cmd, *args):
            tx_states.append((cmd, self.db.info.transaction_status))
            if cmd == "club":
                return {"qid": "Q999", "label": "Wikidata FC", "founded": 1970}
            return None

        orig_bridge = wikidata.bridge
        wikidata.bridge = fake_bridge
        try:
            outcomes = sources.run_due(self.db, lambda *a, **kw: {}, now=datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc), names={"wikidata"})
        finally:
            wikidata.bridge = orig_bridge
        self.assertEqual(outcomes.get(("wikidata", "clubs")), "ok")
        self.assertTrue(tx_states, "expected wikidata bridge call")
        for cmd, st in tx_states:
            self.assertEqual(st, psycopg.pq.TransactionStatus.IDLE, f"bridge({cmd}) ran inside open transaction!")

    def test_VAGUE2_12_live_settled_unavailable_abandoned_single_scan_and_player_cache(self):
        from vega.live import handoff, ingestor, link, model as live_model
        from vega.live.store import MemoryStore
        from vega.store import Store

        self._fresh_db()
        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_lv1", {"name": "Live League", "country_code": "FRA"})
            cs, sid = store.edition(comp, "2026/2027")
            t1 = store.entity("team", "t_lv1", {"name": "Live Home"})
            t2 = store.entity("team", "t_lv2", {"name": "Live Away"})
            store.entity("player", "p_lv1", {"name": "Live Scorer"})
        kickoff = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        mid = self.x(
            "INSERT INTO core.matches(competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,kickoff_at,match_date) VALUES(%s,%s,'pitchapi','finished',%s,%s,1,0,%s,'2026-11-29') RETURNING id",
            (cs, sid, t1, t2, kickoff),
        ).fetchone()[0]
        self.x("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES('match','pitchapi','m_lv1',%s)", (mid,))
        self.x("INSERT INTO core.match_coverage(season_id,match_id,events,team_stats) VALUES(%s,%s,'ok','unavailable')", (sid, mid))

        view = handoff.core_view(self.db, mid)
        self.assertEqual(handoff.families(view), ["score", "events"], "core_families must keep only ok families")
        self.assertTrue(handoff.is_settled(view), "unavailable team_stats must still mark handoff settled")

        # Single scan + unavailable settles core_complete_at & busy=False
        mem = MemoryStore()
        scan_count = [0]
        orig_states = mem.states

        def counting_states():
            scan_count[0] += 1
            return orig_states()

        mem.states = counting_states
        mem.put_state(
            {
                "match": "m_lv1",
                "match_id": mid,
                "provider": "pitchapi",
                "provider_match": "m_lv1",
                "home_name": "Live Home",
                "away_name": "Live Away",
                "home_team": "t_lv1",
                "away_team": "t_lv2",
                "status": "finished",
                "kickoff_at": kickoff.isoformat().replace("+00:00", "Z"),
                "expires_at": int((kickoff + timedelta(hours=72)).timestamp()),
                "core_families": [],
                "home_score": 1,
                "away_score": 0,
                "revision": 1,
            }
        )

        class DummyAdapter:
            name = "pitchapi"
            provider = "pitchapi"

            def fixtures(self, start, end):
                return []

            def poll(self, fixture):
                raise AssertionError("should not fetch finished match")

        class DummyPub:
            def publish(self, *a, **kw):
                pass

        ing = ingestor.Ingestor(self.db, DummyAdapter(), mem, DummyPub(), clock=lambda: kickoff + timedelta(hours=2))
        busy = ing.step()
        self.assertFalse(busy, "settled unavailable match must not keep --until-idle busy for 72h")
        self.assertEqual(scan_count[0], 1, f"step() must scan states() once, got {scan_count[0]}")
        st = mem.get_state("m_lv1")
        self.assertIsNotNone(st.get("core_complete_at"))
        self.assertEqual(st.get("core_families"), ["score", "events"])

        # Canceled / abandoned match settles too
        self.x("UPDATE core.matches SET status='canceled' WHERE id=%s", (mid,))
        view_ab = handoff.core_view(self.db, mid)
        self.assertTrue(handoff.is_settled(view_ab, "abandoned"))

        # Cached player() lookups across consecutive follow() polls
        snap = live_model.Snapshot(
            status="in_play",
            minute=25,
            home_score=1,
            away_score=0,
            events=(
                live_model.Event(
                    provider_event_id="e1",
                    event_type="goal",
                    minute=20,
                    minute_added=0,
                    side="home",
                    player_key="p_lv1",
                    related_player_key=None,
                    player_name="Live Scorer",
                ),
            ),
            stats=(),
        )
        player_lookups = [0]
        real_player = link.player

        def spy_player(conn, provider, key):
            if key is not None:
                player_lookups[0] += 1
            return real_player(conn, provider, key)

        orig_ing_player = ingestor.player
        ingestor.player = spy_player
        try:
            mem2 = MemoryStore()
            mem2.put_state(
                {
                    "match": "m_live2",
                    "match_id": mid,
                    "provider": "pitchapi",
                    "provider_match": "m_lv1",
                    "home_name": "Live Home",
                    "away_name": "Live Away",
                    "home_team": "t_lv1",
                    "away_team": "t_lv2",
                    "status": "in_play",
                    "kickoff_at": kickoff.isoformat().replace("+00:00", "Z"),
                    "expires_at": int((kickoff + timedelta(hours=72)).timestamp()),
                    "revision": 0,
                }
            )

            class LiveAdapter:
                name = "pitchapi"
                provider = "pitchapi"

                def fixtures(self, start, end):
                    return []

                def poll(self, fixture):
                    return snap

            ing2 = ingestor.Ingestor(self.db, LiveAdapter(), mem2, DummyPub(), clock=lambda: kickoff + timedelta(minutes=25))
            ing2.follow(mem2.get_state("m_live2"), kickoff + timedelta(minutes=25))
            first = player_lookups[0]
            ing2.follow(mem2.get_state("m_live2"), kickoff + timedelta(minutes=25, seconds=3))
            second = player_lookups[0] - first
        finally:
            ingestor.player = orig_ing_player
        self.assertEqual(first, 1)
        self.assertEqual(second, 0, f"unchanged/cached player must trigger 0 DB lookups on poll 2, got {second}")

    def test_VAGUE2_13_stopped_shutdown_releases_job_and_preserves_watch(self):
        from vega import jobs, worker
        from vega.normalize import NormalizedFamily
        from vega.pitchapi import PitchError
        from vega.store import Store

        self._fresh_db()
        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_stp1", {"name": "Stop League"})
            cs, _ = store.edition(comp, "2026/2027")
            store.entity("team", "t_stp1", {"name": "Stop A"})
            store.entity("team", "t_stp2", {"name": "Stop B"})
        mid = store.save_matches(
            NormalizedFamily(
                rows={
                    "core.matches": [
                        {
                            "id": "m_stp001",
                            "home_team_id": "t_stp1",
                            "away_team_id": "t_stp2",
                            "status": "in_play",
                            "match_date": "2026-11-29",
                            "kickoff_at": now - timedelta(hours=2),
                        }
                    ]
                }
            ),
            cs,
            family="calendar",
        )[0]
        self.x(
            "INSERT INTO ops.match_watch(match_id, state, next_check_at) VALUES(%s, 'waiting_final', %s)",
            (mid, now),
        )
        jid = jobs.enqueue(self.db, "score", "summary", entity_type="match", entity_id=mid, run_after=now)

        class StoppingAPI:
            def fetch(self, endpoint, params=None):
                raise PitchError("STOPPED")

        w = worker.Worker(store, StoppingAPI(), lanes=("score",), clock=lambda: now)
        worked = w.step()
        self.assertFalse(worked, "STOPPED cancellation must return False so the loop exits cleanly")
        state, attempts, err, token = self.x(
            "SELECT state::text, attempts, last_error_code, lease_token FROM ops.fetch_jobs WHERE id=%s",
            (jid,),
        ).fetchone()
        self.assertEqual(state, "pending", "STOPPED job must return to pending, never failed")
        self.assertEqual(attempts, 0, "STOPPED cancellation must not consume an attempt")
        self.assertIsNone(err)
        self.assertIsNone(token)
        failures = self.x("SELECT count(*) FROM ops.parse_failures WHERE entity_id=%s", (mid,)).fetchone()[0]
        self.assertEqual(failures, 0, "STOPPED cancellation must not record a parse failure")
        watch_state = self.x("SELECT state::text FROM ops.match_watch WHERE match_id=%s", (mid,)).fetchone()[0]
        self.assertEqual(watch_state, "waiting_final", "STOPPED cancellation must not stop the match watch")

    def test_VAGUE2_14_concurrent_asset_insert_retries_lookup(self):
        import threading
        from vega.store import Store

        self._fresh_db()
        url = "https://cdn.pitchapi.dev/players/p_concurrent_race.webp"
        c1 = psycopg.connect(DSN, autocommit=False)
        c2 = psycopg.connect(DSN, autocommit=True)
        outcome = {}
        try:
            aid1 = c1.execute(
                "INSERT INTO core.assets(kind, source_url) VALUES('photo', %s) RETURNING id",
                (url,),
            ).fetchone()[0]

            def run_other():
                try:
                    st2 = Store(c2)
                    with c2.transaction():
                        outcome["pid"] = st2.entity("player", "p_race1", {"name": "Race Player", "image_url": url})
                except BaseException as exc:
                    outcome["err"] = exc

            t = threading.Thread(target=run_other)
            t.start()
            time.sleep(0.15)
            c1.commit()
            t.join(timeout=10)
            self.assertFalse(t.is_alive(), "concurrent asset lookup thread hung")
            self.assertNotIn("err", outcome, f"concurrent asset insert failed: {outcome.get('err')!r}")
            aid2 = c2.execute("SELECT photo_asset_id FROM core.players WHERE id=%s", (outcome["pid"],)).fetchone()[0]
            self.assertEqual(aid2, aid1)
        finally:
            c1.close()
            c2.close()

    def test_VAGUE2_15_award_watermark_deferred_until_due_years_complete(self):
        from vega import award, worker
        from vega.store import Store

        self._fresh_db()
        now = [datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)]
        due_calls = []
        reread_calls = []
        done_years = set()
        fail_2026 = [True]

        orig_due = award.due
        orig_reread = award.reread

        def fake_due(conn):
            due_calls.append(now[0])
            return [y for y in (2025, 2026) if y not in done_years]

        def fake_reread(conn, season):
            reread_calls.append((season, now[0]))
            if season == 2026 and fail_2026[0]:
                fail_2026[0] = False
                raise RuntimeError("transient award failure")
            done_years.add(season)
            return 10

        award.due = fake_due
        award.reread = fake_reread
        try:
            # Mark all other daily steps as already done today so only award runs.
            for step in ("scope", "archive twins", "analyze", "fetch log purge", "archives", "probable lineups", "lineups"):
                self.x(
                    "INSERT INTO ops.daily_steps(step, last_success_on, last_success_at) VALUES(%s, %s, %s)",
                    (step, now[0].date(), now[0]),
                )
            w1 = worker.Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: now[0])
            with contextlib.redirect_stdout(io.StringIO()):
                w1.daily()
            self.assertEqual(len(due_calls), 1)
            self.assertEqual([s for s, _ in reread_calls], [2025, 2026])
            # 2026 failed -> "award due" must NOT be marked succeeded yet in ops.daily_steps.
            persisted = self.x(
                "SELECT last_success_on FROM ops.daily_steps WHERE step='award due'"
            ).fetchone()
            self.assertTrue(
                persisted is None or persisted[0] != now[0].date(),
                "award due watermark must not be persisted while pending award years remain",
            )
            # Simulate ECS restart 5 minutes later: due() re-runs, 2026 still waits for persisted retry_at.
            now[0] += timedelta(minutes=5)
            w2 = worker.Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: now[0])
            with contextlib.redirect_stdout(io.StringIO()):
                w2.daily()
            self.assertEqual(len(due_calls), 2, "restarted worker must reconstruct pending award years")
            self.assertEqual([s for s, _ in reread_calls], [2025, 2026], "2026 retry must still be held back")
            # Advance past RETRY_DAILY_AFTER -> 2026 succeeds and NOW persists "award due".
            now[0] += worker.RETRY_DAILY_AFTER + timedelta(minutes=1)
            with contextlib.redirect_stdout(io.StringIO()):
                w2.daily()
            self.assertEqual([s for s, _ in reread_calls], [2025, 2026, 2026])
            persisted2 = self.x(
                "SELECT last_success_on FROM ops.daily_steps WHERE step='award due'"
            ).fetchone()
            self.assertIsNotNone(persisted2)
            self.assertEqual(persisted2[0], now[0].date())
            # Restart after completion: w3 skips award.due() for the rest of the day.
            now[0] += timedelta(minutes=5)
            w3 = worker.Worker(Store(self.db), types.SimpleNamespace(), clock=lambda: now[0])
            with contextlib.redirect_stdout(io.StringIO()):
                w3.daily()
            self.assertEqual(len(due_calls), 2, "completed award day must be skipped after restart")
        finally:
            award.due = orig_due
            award.reread = orig_reread

    def test_VAGUE2_16_edition_wide_zero_support_expands_player_refresh(self):
        from vega import calculator
        from vega.normalize import EntityRef, NormalizedFamily
        from vega.store import Store

        self._fresh_db()
        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_zr1", {"name": "Zero League"})
            cs, _ = store.edition(comp, "2026/2027")
            for k, n in (("t_z1", "Z1"), ("t_z2", "Z2"), ("t_z3", "Z3"), ("t_z4", "Z4")):
                store.entity("team", k, {"name": n})
            for k, n in (("p_z1", "PZ1"), ("p_z2", "PZ2"), ("p_z3", "PZ3"), ("p_z4", "PZ4")):
                store.entity("player", k, {"name": n})
        m1, m2 = store.save_matches(
            NormalizedFamily(
                rows={
                    "core.matches": [
                        {
                            "id": "m_zr01",
                            "home_team_id": "t_z1",
                            "away_team_id": "t_z2",
                            "home_score": 1,
                            "away_score": 0,
                            "status": "finished",
                            "match_date": "2026-10-01",
                        },
                        {
                            "id": "m_zr02",
                            "home_team_id": "t_z3",
                            "away_team_id": "t_z4",
                            "home_score": 2,
                            "away_score": 1,
                            "status": "finished",
                            "match_date": "2026-10-02",
                        },
                    ]
                }
            ),
            cs,
            family="summary",
        )
        # Match 1 player_stats without big_chances_created (edition support = false).
        store.save_family(
            m1,
            "player_stats",
            NormalizedFamily(
                rows={
                    "core.player_match_stats": [
                        {"team_id": "t_z1", "player_id": "p_z1", "minutes_played": 90, "touches": 50, "goals": 1},
                        {"team_id": "t_z2", "player_id": "p_z2", "minutes_played": 90, "touches": 40, "goals": 0},
                    ]
                },
                references=[EntityRef("player", "p_z1", fields={"name": "PZ1"}), EntityRef("player", "p_z2", fields={"name": "PZ2"})],
            ),
        )
        calculator.process_dirty(self.db)
        p1_id = store.resolve("player", "p_z1")
        bcc_before = self.x(
            "SELECT big_chances_created_sum FROM agg.player_season_stats WHERE player_id=%s AND competition_season_id=%s",
            (p1_id, cs),
        ).fetchone()[0]
        self.assertIsNone(bcc_before)

        # Match 2 (disjoint teams!) introduces big_chances_created via save_family (edition_wide=False).
        store.save_family(
            m2,
            "player_stats",
            NormalizedFamily(
                rows={
                    "core.player_match_stats": [
                        {
                            "team_id": "t_z3",
                            "player_id": "p_z3",
                            "minutes_played": 90,
                            "touches": 55,
                            "goals": 2,
                            "big_chances_created": 1,
                        },
                        {"team_id": "t_z4", "player_id": "p_z4", "minutes_played": 90, "touches": 45, "goals": 1},
                    ]
                },
                references=[EntityRef("player", "p_z3", fields={"name": "PZ3"}), EntityRef("player", "p_z4", fields={"name": "PZ4"})],
            ),
        )
        calculator.process_dirty(self.db)
        bcc_after, bcc_n = self.x(
            "SELECT big_chances_created_sum, big_chances_created_n FROM agg.player_season_stats WHERE player_id=%s AND competition_season_id=%s",
            (p1_id, cs),
        ).fetchone()
        self.assertEqual(bcc_after, 0, "edition-wide zero support flip must refresh earlier matches' players")
        self.assertEqual(bcc_n, 1)

    def test_VAGUE2_17_wikidata_chunks_preserve_partial_progress_on_timeout(self):
        import subprocess
        from vega.sources import wikidata
        from vega.store import Store

        self._fresh_db()
        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        store = Store(self.db)
        team_ids = []
        with self.db.transaction():
            comp = store.entity("competition", "l_wc1", {"name": "Chunk League"})
            cs, _ = store.edition(comp, "2026/2027")
            self.x("UPDATE core.competition_seasons SET is_current=true WHERE id=%s", (cs,))
            for i in range(7):
                tid = store.entity("team", f"t_wc{i:03d}", {"name": f"Chunk FC {i}", "country_code": "FRA"})
                self.x("INSERT INTO core.team_seasons(team_id, competition_season_id) VALUES(%s, %s)", (tid, cs))
                team_ids.append(tid)

        chunk_sizes = []
        orig_run = wikidata.subprocess.run

        def fake_subprocess_run(cmd, **kw):
            payload = json.loads(cmd[3])
            chunk_sizes.append(len(payload))
            if len(chunk_sizes) == 2:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 120))
            out = [{"team": item["team"], "club": None} for item in payload]
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(out), stderr="")

        wikidata.subprocess.run = fake_subprocess_run
        try:
            self.assertIs(wikidata.bridge, wikidata.node_bridge)
            prepared = wikidata.prepare(self.db, None, "clubs", now)
            with contextlib.redirect_stdout(io.StringIO()):
                wikidata.run(self.db, None, "clubs", now, prepared=prepared)
        finally:
            wikidata.subprocess.run = orig_run

        self.assertEqual(chunk_sizes, [5, 2], f"expected chunked node_bridge calls [5, 2], got {chunk_sizes}")
        fetched = self.x("SELECT count(*) FROM core.teams WHERE wikidata_fetched_at IS NOT NULL").fetchone()[0]
        self.assertEqual(fetched, 5, "completed chunk 1 (5 clubs) must be persisted despite chunk 2 timeout")

    def test_VAGUE2_18_keepalive_pool_closes_unread_redirect_and_error_bodies(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        from urllib.parse import urlparse as real_urlparse, urlsplit as real_urlsplit
        from vega import media
        from vega.sources import http as src_http

        flaky_hits = [0]

        class KeepAliveHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                return

            def do_GET(self):
                if self.path == "/redir":
                    body = b"R" * 256
                    self.send_response(302)
                    self.send_header("Location", "/img")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    time.sleep(0.03)
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass
                elif self.path == "/img":
                    body = b"OKAY"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/flaky":
                    flaky_hits[0] += 1
                    if flaky_hits[0] == 1:
                        body = b"E" * 256
                        self.send_response(500)
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Connection", "keep-alive")
                        self.end_headers()
                        time.sleep(0.03)
                        try:
                            self.wfile.write(body)
                        except OSError:
                            pass
                    else:
                        body = b'{"ok":true}'
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Connection", "keep-alive")
                        self.end_headers()
                        self.wfile.write(body)
                elif self.path == "/big":
                    body = b"B" * 4096
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), KeepAliveHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        orig_allowed = media.allowed
        orig_urlsplit = media.urlsplit
        orig_urlparse = src_http.urlparse
        try:
            # Force scheme check to accept our local HTTP/1.1 keep-alive test server without altering pool URLs.
            media.allowed = lambda u: True
            media.urlsplit = lambda u: real_urlsplit(u)._replace(scheme="https")
            src_http.urlparse = lambda u: real_urlparse(u)._replace(scheme="https")

            dl = media.downloader(timeout=5)
            # Single connection per host guarantees any unclosed response corrupts the very next request.
            dl.pool.connection_pool_kw["maxsize"] = 1
            self.assertEqual(dl(f"http://127.0.0.1:{port}/redir"), b"OKAY")

            getter = src_http.json_getter(interval=0, retries=1, timeout=5, sleep=lambda _: None)
            getter.pool.connection_pool_kw["maxsize"] = 1
            self.assertEqual(getter(f"http://127.0.0.1:{port}/flaky"), {"ok": True})
            with self.assertRaises(src_http.SourceError):
                getter(f"http://127.0.0.1:{port}/big", as_bytes=True, max_bytes=128)
            self.assertEqual(getter(f"http://127.0.0.1:{port}/img", as_bytes=True), b"OKAY")
        finally:
            media.allowed = orig_allowed
            media.urlsplit = orig_urlsplit
            src_http.urlparse = orig_urlparse
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
