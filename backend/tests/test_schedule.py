"""Unit tests for regional ~03:00 local night-window scheduling (vega/schedule.py)."""

import contextlib
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import re
import types
import unittest
from unittest.mock import patch

from vega import forecast, rounds, schedule, worker as worker_mod
from vega.store import Store

ROOT = Path(__file__).resolve().parents[2]
WORKER_YAML = ROOT / "infra/aws/worker.yaml"


def _resource_block(text: str, name: str) -> str:
    m = re.search(rf"\n  {name}:\n((?:    [^\n]*\n|\n)+)", text)
    assert m, f"Resource {name} missing from worker.yaml"
    return m.group(1)


class ScheduleModuleTest(unittest.TestCase):
    def test_regional_windows_are_disjoint_and_leave_european_daytime_and_evening_quiet(self):
        by_hour = {}
        for hour in range(24):
            t = datetime(2026, 12, 8, hour, 30, tzinfo=timezone.utc)
            active = schedule.active_regions(t)
            self.assertLessEqual(len(active), 1, f"overlapping regions at {hour:02d}:00 UTC: {active}")
            by_hour[hour] = active

        # European peak daytime (11:00-17:00 UTC = 12h-18h CET / 13h-19h CEST): ZERO scheduled heavy runs.
        for hour in range(11, 17):
            t = datetime(2026, 12, 8, hour, 0, tzinfo=timezone.utc)
            self.assertFalse(schedule.in_global_night_window(t), f"global active at {hour:02d}:00 UTC")
            self.assertEqual(by_hour[hour], frozenset(), f"regional active at {hour:02d}:00 UTC")

        # European match prime time (20:00-22:00 UTC = 21h-23h CET / 22h-00h CEST): ZERO scheduled heavy runs.
        for hour in (20, 21):
            t = datetime(2026, 12, 8, hour, 15, tzinfo=timezone.utc)
            self.assertFalse(schedule.in_global_night_window(t))
            self.assertEqual(by_hour[hour], frozenset())

        # Exact active hours per region (~03:00 local sleep windows).
        self.assertEqual({h for h, r in by_hour.items() if "europe_africa" in r}, {1, 2, 3, 4})
        self.assertEqual({h for h, r in by_hour.items() if "americas_east" in r}, {5, 6, 7})
        self.assertEqual({h for h, r in by_hour.items() if "americas_west" in r}, {8, 9, 10})
        self.assertEqual({h for h, r in by_hour.items() if "asia_oceania" in r}, {17, 18, 19})
        self.assertEqual({h for h, r in by_hour.items() if "middle_east" in r}, {22, 23, 0})

        # Global heavy pass aligns with Europe's deep night (01:00-05:00 UTC).
        global_hours = {h for h in range(24) if schedule.in_global_night_window(datetime(2026, 12, 8, h, 0, tzinfo=timezone.utc))}
        self.assertEqual(global_hours, {1, 2, 3, 4})

    def test_timezone_conversion_and_country_mapping(self):
        paris_winter = timezone(timedelta(hours=1))
        # 03:00 Paris winter == 02:00 UTC -> europe_africa + global
        t_night = datetime(2026, 12, 8, 3, 0, tzinfo=paris_winter)
        self.assertTrue(schedule.in_global_night_window(t_night))
        self.assertTrue(schedule.is_country_in_night_window("FRA", t_night))
        self.assertFalse(schedule.is_country_in_night_window("BRA", t_night))

        # 12:30 Paris winter == 11:30 UTC -> quiet
        t_noon = datetime(2026, 12, 8, 12, 30, tzinfo=paris_winter)
        self.assertFalse(schedule.in_global_night_window(t_noon))
        self.assertFalse(schedule.is_country_in_night_window("FRA", t_noon))
        self.assertFalse(schedule.is_country_in_night_window("BRA", t_noon))

        cases = {
            "FRA": "europe_africa", "ENG": "europe_africa", "ESP": "europe_africa",
            "GER": "europe_africa", "DEU": "europe_africa", "ITA": "europe_africa",
            "POR": "europe_africa", "NED": "europe_africa", "BEL": "europe_africa",
            "SCO": "europe_africa", "TUR": "europe_africa", "EGY": "europe_africa",
            "RSA": "europe_africa", "UEFA": "europe_africa", "INT": "europe_africa",
            "INT-2": "europe_africa", None: "europe_africa", "": "europe_africa",
            "BRA": "americas_east", "ARG": "americas_east", "COL": "americas_east",
            "CHI": "americas_east", "CHL": "americas_east", "URU": "americas_east",
            "USA": "americas_east", "CAN": "americas_east", "CONMEBOL": "americas_east",
            "MEX": "americas_west", "CRC": "americas_west", "CONCACAF": "americas_west",
            "JPN": "asia_oceania", "KOR": "asia_oceania", "AUS": "asia_oceania",
            "CHN": "asia_oceania", "IND": "asia_oceania", "AFC": "asia_oceania",
            "KSA": "middle_east", "SAU": "middle_east", "QAT": "middle_east",
            "UAE": "middle_east", "ARE": "middle_east",
        }
        for code, expected in cases.items():
            self.assertEqual(schedule.region_of(code), expected, f"country={code!r}")

    def test_enabled_from_env(self):
        for truthy in ("1", "true", "TRUE", "yes", "on", " 1 "):
            self.assertTrue(schedule.enabled_from_env({"VEGA_SCHEDULE_WINDOWS": truthy}))
        for falsy in ("", "0", "false", "no", "off"):
            self.assertFalse(schedule.enabled_from_env({"VEGA_SCHEDULE_WINDOWS": falsy}))
        self.assertFalse(schedule.enabled_from_env({}))


class WorkerNightWindowGatingTest(unittest.TestCase):
    def _make_fake_conn(self, *, now, editions, match_rows, stale_proj_rows, daily_steps):
        queries = []

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                s = str(sql)
                queries.append((s, params))
                if "ops.daily_steps" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(daily_steps))
                if "SELECT DISTINCT season_id FROM core.matches" in s:
                    return types.SimpleNamespace(fetchall=lambda: [(2026,)])
                if "SELECT cs.id, c.country_code" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(editions))
                if "FROM core.matches m" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(match_rows))
                if "FROM agg.power_runs" in s:
                    return types.SimpleNamespace(fetchall=lambda: [(2026, now - timedelta(hours=1))])
                if "FROM agg.league_rounds WHERE season_id" in s:
                    return types.SimpleNamespace(fetchall=lambda: [])
                if "FROM agg.league_round_matches" in s:
                    return types.SimpleNamespace(fetchall=lambda: [])
                if "FROM agg.season_projections" in s:
                    if "c.country_code" in s:
                        return types.SimpleNamespace(fetchall=lambda: list(stale_proj_rows))
                    return types.SimpleNamespace(fetchall=lambda: [(r[0],) for r in stale_proj_rows])
                return types.SimpleNamespace(fetchall=lambda: [])

        return FakeConn(), queries

    def test_daytime_and_evening_quiet_windows_return_empty_with_zero_queries(self):
        for hour in (11, 12, 15, 20, 21):
            t = datetime(2026, 12, 8, hour, 15, tzinfo=timezone.utc)
            conn, queries = self._make_fake_conn(
                now=t, editions=[(10, "FRA")], match_rows=[], stale_proj_rows=[(2026, 10, "FRA")], daily_steps=[],
            )
            self.assertEqual(
                worker_mod.daily_work_due(conn, conn, t, check_sources=False, schedule_windows=True),
                [],
                f"expected quiet window at {hour:02d}:15 UTC",
            )
            self.assertEqual(queries, [], f"expected zero DB queries during quiet hour {hour:02d}:15 UTC")

    def test_americas_east_window_runs_only_americas_rounds_and_projections_never_global(self):
        # 06:00 UTC = 03:00 Sao Paulo (americas_east), NOT global night window.
        now = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)
        kickoff = now - timedelta(hours=10)
        editions = [(10, "FRA"), (20, "BRA"), (30, "KSA")]

        # 1. Only FRA has a finished round & stale projection -> americas_east window sees nothing due!
        fra_match = [(10, 1001, 501, "J15", "finished", kickoff, 1, 2)]
        conn_fra, _ = self._make_fake_conn(
            now=now, editions=editions, match_rows=fra_match, stale_proj_rows=[(2026, 10, "FRA")], daily_steps=[],
        )
        with patch.object(worker_mod, "due_seasons", return_value=[2026]) as mock_due, \
             patch.object(worker_mod, "elo_due", return_value=True) as mock_elo:
            reasons = worker_mod.daily_work_due(conn_fra, conn_fra, now, check_sources=False, schedule_windows=True)
        self.assertEqual(reasons, [])
        mock_due.assert_not_called()
        mock_elo.assert_not_called()

        # 2. BRA has a finished round & stale projection -> americas_east triggers ONLY rounds + projections!
        bra_match = [(20, 2001, 601, "R38", "finished", kickoff, 3, 4)]
        conn_bra, _ = self._make_fake_conn(
            now=now, editions=editions, match_rows=bra_match, stale_proj_rows=[(2026, 20, "BRA")], daily_steps=[],
        )
        with patch.object(worker_mod, "due_seasons", return_value=[2026]), \
             patch.object(worker_mod, "elo_due", return_value=True):
            reasons = worker_mod.daily_work_due(conn_bra, conn_bra, now, check_sources=False, schedule_windows=True)
        self.assertEqual(reasons, ["rounds", "projections"])

        # 3. Legacy default (schedule_windows=False) stays 100% backwards-compatible at midday.
        noon = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        conn_legacy, _ = self._make_fake_conn(
            now=noon, editions=editions, match_rows=fra_match, stale_proj_rows=[(2026, 10, "FRA")], daily_steps=[],
        )
        with patch.object(worker_mod, "due_seasons", return_value=[2026]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.award.due", return_value=[]), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.stale_rankings", return_value=[]):
            legacy = worker_mod.daily_work_due(conn_legacy, conn_legacy, noon, check_sources=False)
        self.assertIn("due_seasons", legacy)
        self.assertIn("rounds", legacy)
        self.assertIn("projections", legacy)

    def test_middle_east_midnight_wrap_window(self):
        # 23:15 UTC = 02:15 Riyadh (middle_east), wraps past 00:00 UTC into 00:30 UTC.
        for t in (datetime(2026, 12, 8, 23, 15, tzinfo=timezone.utc), datetime(2026, 12, 9, 0, 30, tzinfo=timezone.utc)):
            kickoff = t - timedelta(hours=10)
            editions = [(10, "FRA"), (30, "KSA")]
            ksa_match = [(30, 3001, 701, "R12", "finished", kickoff, 5, 6)]
            conn, _ = self._make_fake_conn(
                now=t, editions=editions, match_rows=ksa_match, stale_proj_rows=[(2026, 30, "KSA")], daily_steps=[],
            )
            self.assertEqual(
                worker_mod.daily_work_due(conn, conn, t, check_sources=False, schedule_windows=True),
                ["rounds", "projections"],
            )

    def test_europe_global_night_window_includes_global_and_europe_only(self):
        # 02:00 UTC = 03:00 Paris winter -> global night window + europe_africa regional window.
        now = datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc)
        kickoff = now - timedelta(hours=10)
        editions = [(10, "FRA"), (20, "BRA")]
        # Only BRA has a closing round -> europe_africa must NOT report rounds/projections, only global work.
        bra_match = [(20, 2001, 601, "R38", "finished", kickoff, 3, 4)]
        daily_steps = [(step, now.date(), now, None) for step in (*worker_mod.DAILY_ONCE_STEPS, "award due")]
        conn, _ = self._make_fake_conn(
            now=now, editions=editions, match_rows=bra_match, stale_proj_rows=[(2026, 20, "BRA")], daily_steps=daily_steps,
        )
        with patch.object(worker_mod, "due_seasons", return_value=[2026]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.stale_rankings", return_value=[]):
            reasons = worker_mod.daily_work_due(conn, conn, now, check_sources=False, schedule_windows=True)
        self.assertEqual(reasons, ["due_seasons"])


class WorkerDailyRegionalExecutionTest(unittest.TestCase):
    def _dummy_conn(self, editions):
        class DummyCur:
            def fetchone(self):
                return (0,)

            def fetchall(self):
                return []

            def __iter__(self):
                return iter(())

        class DummyConn:
            closed = False

            def execute(self, sql, params=None):
                s = str(sql)
                if "SELECT DISTINCT season_id FROM core.matches" in s:
                    return types.SimpleNamespace(fetchall=lambda: [(2026,)])
                if "SELECT cs.id, c.country_code" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(editions))
                return DummyCur()

            @contextlib.contextmanager
            def transaction(self):
                yield

        return DummyConn()

    def test_worker_daily_skips_completely_during_european_daytime(self):
        noon = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        conn = self._dummy_conn([(10, "FRA"), (20, "BRA")])
        client = types.SimpleNamespace(wait_seconds=lambda: 0.0, cooldown_seconds=lambda: 0.0)
        w = worker_mod.Worker(Store(conn), client, clock=lambda: noon, source_get=None, schedule_windows=True)

        out = io.StringIO()
        with patch.object(worker_mod, "due_seasons") as mock_due, \
             patch("vega.rounds.refresh") as mock_rounds, \
             patch("vega.forecast.refresh") as mock_forecast, \
             patch("vega.scope.purge") as mock_scope, \
             contextlib.redirect_stdout(out):
            res = w.daily()
        self.assertEqual(res, [])
        self.assertIn("daily skipped=outside_window", out.getvalue())
        mock_due.assert_not_called()
        mock_rounds.assert_not_called()
        mock_forecast.assert_not_called()
        mock_scope.assert_not_called()

    def test_worker_daily_in_americas_east_window_runs_only_americas_editions(self):
        americas_night = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)
        conn = self._dummy_conn([(10, "FRA"), (20, "BRA"), (21, "ARG"), (30, "KSA")])
        client = types.SimpleNamespace(wait_seconds=lambda: 0.0, cooldown_seconds=lambda: 0.0)
        w = worker_mod.Worker(Store(conn), client, clock=lambda: americas_night, source_get=None, schedule_windows=True)

        rounds_calls = []
        forecast_calls = []
        with patch.object(worker_mod, "due_seasons") as mock_due, \
             patch("vega.scope.purge") as mock_scope, \
             patch("vega.power.refresh_elo") as mock_elo, \
             patch("vega.power.stale_rankings") as mock_stale, \
             patch("vega.rounds.refresh", side_effect=lambda _c, s, _n, editions=None: rounds_calls.append((s, editions)) or {20}), \
             patch("vega.forecast.refresh", side_effect=lambda _c, s, editions=None: forecast_calls.append((s, editions)) or (5, 1)), \
             patch.object(worker_mod, "projections_due_by_edition", return_value={2026: {20, 21}}), \
             contextlib.redirect_stdout(io.StringIO()):
            w.daily()

        mock_due.assert_not_called()
        mock_scope.assert_not_called()
        mock_elo.assert_not_called()
        mock_stale.assert_not_called()
        # Only americas_east editions (20 BRA, 21 ARG) are passed to rounds.refresh (never 10 FRA or 30 KSA).
        self.assertEqual(rounds_calls, [(2026, frozenset({20, 21}))])
        # First closed edition {20} is refreshed, then remaining stale edition {21} without duplicating {20}.
        self.assertEqual(forecast_calls, [(2026, frozenset({20})), (2026, frozenset({21}))])


class ScopedRefreshAndDispatcherTest(unittest.TestCase):
    def test_forecast_refresh_editions_scopes_deletes_and_empty_short_circuits(self):
        class EmptyConn:
            def execute(self, *_a, **_kw):
                raise AssertionError("empty editions must short-circuit without querying DB")

        self.assertEqual(forecast.refresh(EmptyConn(), 2026, editions=set()), (0, 0))
        self.assertEqual(rounds.refresh(EmptyConn(), 2026, editions=set()), set())

        executed = []

        class RecordingConn:
            @contextlib.contextmanager
            def transaction(self):
                yield

            def execute(self, sql, params=None):
                s = str(sql)
                executed.append((s, params))
                if "SELECT now()" in s:
                    return types.SimpleNamespace(fetchone=lambda: (datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc),))
                return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

        with patch("vega.sources.identity.pairs", return_value=([], [])), \
             patch("vega.rounds.open_league_matches", return_value=frozenset()):
            res = forecast.refresh(RecordingConn(), 2026, editions={20, 21})
        self.assertEqual(res, (0, 0))

        deletes = [(sql, params) for sql, params in executed if "DELETE FROM agg." in sql]
        # Must NEVER execute unscoped season-wide DELETEs when editions are provided!
        self.assertFalse(any("DELETE FROM agg.match_forecasts WHERE season_id = %s" in sql for sql, _ in deletes))
        self.assertFalse(any("DELETE FROM agg.season_projections WHERE season_id = %s" in sql and "ANY" not in sql for sql, _ in deletes))
        # Must execute edition-scoped DELETEs with [20, 21].
        self.assertTrue(
            any("DELETE FROM agg.match_forecasts" in sql and "competition_season_id = ANY(%s)" in sql and params == (2026, [20, 21]) for sql, params in deletes)
        )
        self.assertTrue(
            any("DELETE FROM agg.season_projections WHERE season_id = %s AND competition_season_id = ANY(%s)" in sql and params == (2026, [20, 21]) for sql, params in deletes)
        )

    def test_ecs_dispatcher_quiet_window_skips_calc_conn_and_wakes_on_window_transition(self):
        now_mono = [1000.0]
        now_utc = [datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)]  # quiet European daytime
        calc_opens = []

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                return types.SimpleNamespace(fetchone=lambda: (42,))

        @contextlib.contextmanager
        def scoped_calc():
            calc_opens.append(now_utc[0])
            yield FakeConn()

        fake_worker = types.SimpleNamespace(
            conn=FakeConn(),
            _calc_conn=None,
            _scoped_calc_conn=scoped_calc,
            clock=lambda: now_utc[0],
            source_get=None,
        )

        class FakeEcs:
            def __init__(self):
                self.calls = 0

            def list_tasks(self, **_kw):
                self.calls += 1
                return {"taskArns": []}

            def run_task(self, **_kw):
                self.calls += 1
                return {"tasks": [{"taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/xyz"}], "failures": []}

        ecs = FakeEcs()
        disp = worker_mod.EcsDailyDispatcher(
            cluster="vega-v2",
            task_definition="arn:aws:ecs:us-east-2:123:task-definition/vega-v2-daily:1",
            subnets=("subnet-1",),
            security_groups=("sg-1",),
            daily_every=300,
            idle_max=600,
            clock=lambda: now_mono[0],
            ecs_client=ecs,
            schedule_windows=True,
        )

        # 1. During quiet daytime window: idle with ZERO transient calc_conn opens and ZERO ECS calls!
        self.assertEqual(disp.tick(fake_worker), "idle")
        self.assertEqual(calc_opens, [])
        self.assertEqual(ecs.calls, 0)

        # 2. Still quiet 300s later with same DB version -> throttled (under idle_max=600).
        now_mono[0] += 300
        now_utc[0] = datetime(2026, 12, 8, 12, 5, tzinfo=timezone.utc)
        self.assertEqual(disp.tick(fake_worker), "throttled")
        self.assertEqual(calc_opens, [])

        # 3. Window opens at 01:00 UTC next morning with same DB version and only 300s elapsed (< idle_max):
        #    window_signature change breaks idle throttle immediately and checks due work!
        now_mono[0] += 300
        now_utc[0] = datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)
        with patch.object(worker_mod, "daily_work_due", return_value=["due_seasons"]) as mock_due:
            disp.due_check = mock_due
            # Note: since due_check is now a mock, it goes through _scoped_calc_conn and launches.
            self.assertEqual(disp.tick(fake_worker), "launched")
        self.assertEqual(len(calc_opens), 1)
        mock_due.assert_called_once()
        self.assertTrue(mock_due.call_args.kwargs.get("schedule_windows"))

    def test_worker_yaml_enables_schedule_windows_on_worker_and_daily_tasks(self):
        text = WORKER_YAML.read_text(encoding="utf-8")
        wtask = _resource_block(text, "WorkerTask")
        dtask = _resource_block(text, "DailyTask")
        btask = _resource_block(text, "BackfillTask")
        self.assertIn("{Name: VEGA_SCHEDULE_WINDOWS, Value: '1'}", wtask)
        self.assertIn("{Name: VEGA_SCHEDULE_WINDOWS, Value: '1'}", dtask)
        self.assertNotIn("VEGA_SCHEDULE_WINDOWS", btask)

    def test_main_passes_schedule_windows_from_env_and_cli_override(self):
        seen = []

        class FakeCur:
            def __init__(self, sql):
                self._sql = str(sql)

            def fetchone(self):
                return (True,) if "pg_try_advisory_lock" in self._sql else (None,)

            def fetchall(self):
                return []

            def __iter__(self):
                return iter(())

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                return FakeCur(sql)

            def close(self):
                self.closed = True

        def fake_run_once(worker, *, stop=None, lock_held=False):
            seen.append(worker.schedule_windows)
            return "ok"

        base_env = {"V2_DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/vega_v2"}
        with patch.dict(os.environ, {**base_env, "VEGA_SCHEDULE_WINDOWS": "1"}, clear=True), \
             patch.object(worker_mod, "connect", return_value=FakeConn()), \
             patch.object(worker_mod, "run_daily_once", side_effect=fake_run_once):
            self.assertEqual(worker_mod.main(["--side-work", "once", "--calc-work", "off"]), 0)
            self.assertEqual(worker_mod.main(["--side-work", "once", "--calc-work", "off", "--no-schedule-windows"]), 0)
        with patch.dict(os.environ, base_env, clear=True), \
             patch.object(worker_mod, "connect", return_value=FakeConn()), \
             patch.object(worker_mod, "run_daily_once", side_effect=fake_run_once):
            self.assertEqual(worker_mod.main(["--side-work", "once", "--calc-work", "off"]), 0)
            self.assertEqual(worker_mod.main(["--side-work", "once", "--calc-work", "off", "--schedule-windows"]), 0)
        self.assertEqual(seen, [True, False, False, True])


if __name__ == "__main__":
    unittest.main()
