"""Worker loop end to end against an in-memory PitchAPI: plan, collect, calculate."""

import contextlib
import io
import re
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import types
import unittest
from urllib.parse import urlparse

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from vega import calculator, models, planner, scope
from vega.jobs import DETAIL_FAMILIES, claim, enqueue, enqueue_or_revive
from vega.pitchapi import PitchClient
from vega.store import Store, StoreError, connect_local
from vega.worker import (HEALTHY_AFTER, PUBLISH_EVERY, RECOMPUTE_AFTER, RECOMPUTE_PAST_AFTER, RECONNECT_FOR, RETRY_DAILY_AFTER, SideProcess, Worker, connect,
                            due_seasons, error_code, keep_running, main, prefer_as_oom_victim, publish, report, side_loop)
from template_base import fresh

DSN = os.environ.get("VEGA_V2_WORKER_TEST_DSN")
HOME = {"id": "t_aaaaaa", "name": "Home FC"}
AWAY = {"id": "t_bbbbbb", "name": "Away FC"}
LIGUE1 = {"id": "l_aaaaaa", "name": "Ligue 1", "country_code": "FRA"}
PLAYER = {"id": "p_aaaaaa", "name": "Synthetic Player"}


def iso(value):
    return value.isoformat().replace("+00:00", "Z")


def match(key, kickoff, status, score=None, season="2025/2026", home=HOME, away=AWAY):
    item = {
        "id": key,
        "home_team": home,
        "away_team": away,
        "league": LIGUE1,
        "season": season,
        "status": status,
        "date": kickoff.date().isoformat(),
        "time_utc": iso(kickoff),
        "round": "Matchday 12",
    }
    if season is None:
        del item["season"]
    if score:
        item.update(score_home=score[0], score_away=score[1])
    return item


def details(key, goals=2):
    """The 12 detail families of one finished match (shapes from the pilot fixture)."""
    base = "/matches/" + key
    return {
        base + "/lineups": {
            "home_team": HOME,
            "away_team": AWAY,
            "home": {"starters": [{"player_id": PLAYER["id"], "pitch_x": 0.5, "pitch_y": 0.5}], "subs": []},
            "away": {"starters": [], "subs": []},
        },
        base + "/players": [
            {
                "player": PLAYER,
                "team_id": HOME["id"],
                "stats": [
                    {
                        "stats": {
                            "g": {"key": "goals", "stat": {"type": "integer", "value": goals}},
                            "m": {"key": "minutes_played", "stat": {"type": "integer", "value": 90}},
                        }
                    }
                ],
            }
        ],
        base + "/stats": {
            "home_team": HOME,
            "away_team": AWAY,
            "periods": [
                {
                    "period": "All",
                    "groups": [{"items": [{"key": "expected_goals", "home": "1.25", "away": "0.5", "format_type": "double"}]}],
                }
            ],
        },
        base + "/shots": {"periods": []},
        base + "/events": {"events": []},
        base + "/momentum": {"points": [{"minute": 1, "value": 0.5}]},
        base + "/players/halves": {"players": []},
        base + "/advanced": {"teams": []},
        base + "/advanced/players": {"players": []},
        base + "/advanced/network": {"networks": []},
        base + "/heatmaps": {"grid": {"length": 16, "width": 12, "frame": "acting_ltr"}, "teams": [], "players": []},
        base + "/h2h": {"home_wins": 1, "draws": 0, "away_wins": 0, "total_matches": 1},
    }


class FakeApi:
    def __init__(self):
        self.routes = {}
        self.errors = {}
        self.calls = []

    def __call__(self, request, timeout):
        path = urlparse(request.full_url).path.removeprefix("/v1")
        self.calls.append(path)
        if path in self.errors:
            status, code = self.errors[path]
            return status, {}, json.dumps({"error": {"code": code}}).encode()
        if path.startswith("/date/") and path not in self.routes:
            return 200, {}, json.dumps({"data": {"date": path[6:], "matches": []}}).encode()
        if path not in self.routes:
            return 404, {}, json.dumps({"error": {"code": "RESOURCE_NOT_FOUND"}}).encode()
        return 200, {}, json.dumps({"data": self.routes[path]}).encode()


class ConnectTest(unittest.TestCase):
    def test_remote_needs_tls_and_a_v2_database(self):
        for dsn in (
            "postgresql://u:p@db.example.com/vega_v2",
            "postgresql://u:p@db.example.com/statarena?sslmode=require",
        ):
            with self.assertRaises(StoreError):
                connect(dsn)


class KeepRunningTest(unittest.TestCase):
    """A database restart ends a session; the task opens another one (worker.keep_running)."""

    def play(self, sessions, *, stop_after=None):
        """sessions: (seconds it holds, True when it loses the database) per call."""
        clock, left = [0.0], list(sessions)

        def session():
            held, lost = left.pop(0)
            clock[0] += held
            if lost:
                raise psycopg.OperationalError("connection lost")

        def sleep(seconds):
            clock[0] += seconds

        def stop():
            return stop_after is not None and clock[0] >= stop_after

        marks = []

        def watched():
            marks.append(clock[0])
            return session()

        self.log = io.StringIO()
        with contextlib.redirect_stdout(self.log):
            ended = keep_running(watched, stop=stop, sleep=sleep, clock=lambda: clock[0])
        # The wait before each new session: its start minus the end of the one before.
        ends = [marks[i] + sessions[i][0] for i in range(len(marks) - 1)]
        waits = [marks[i + 1] - ends[i] for i in range(len(ends))]
        return ended, waits, left

    def test_a_lost_database_opens_a_new_session(self):
        ended, waits, left = self.play([(40, True), (0, True), (0, True), (7200, False)])
        self.assertTrue(ended)
        self.assertEqual(waits, [5, 10, 20])
        self.assertEqual(left, [])
        # One line per loss, a code and never the server's message.
        self.assertEqual(self.log.getvalue().splitlines()[0], "database lost error=DATABASE_ERROR retry_in=5")

    def test_the_wait_is_capped_and_the_task_gives_up(self):
        ended, waits, left = self.play([(0, True)] * 60)
        self.assertFalse(ended)
        self.assertEqual(waits[:6], [5, 10, 20, 40, 60, 60])
        # It tried for RECONNECT_FOR seconds, not for ever.
        self.assertGreaterEqual(sum(waits), RECONNECT_FOR - 60)
        self.assertLess(sum(waits), RECONNECT_FOR + 60)
        self.assertTrue(left)
        self.assertTrue(self.log.getvalue().endswith("outcome=gave_up\n"))

    def test_a_session_that_held_starts_the_count_again(self):
        ended, waits, _ = self.play([(0, True), (0, True), (HEALTHY_AFTER, True), (0, False)])
        self.assertTrue(ended)
        self.assertEqual(waits, [5, 10, 5])

    def test_a_stopping_task_does_not_reconnect(self):
        ended, waits, left = self.play([(0, True), (0, True), (0, False)], stop_after=3)
        self.assertFalse(ended)
        self.assertEqual(len(left), 1)


class SideProcessTest(unittest.TestCase):
    """The daily pass and the image copies in a process of their own."""

    def test_the_transfermarkt_reader_is_for_the_long_running_worker(self):
        # A backfill task or a run that ends never starts the reader.
        for argv in (["--transfermarkt", "process", "--lanes", "backfill"], ["--transfermarkt", "only", "--until-idle"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                __import__("vega.worker", fromlist=["main"]).main(argv)

    def test_the_child_is_started_watched_and_started_again_after_the_wait(self):
        now, started = [0.0], []

        class Child:
            pid = 4242

            def __init__(self):
                self.code, self.signals = None, []

            def poll(self):
                return self.code

            def terminate(self):
                self.signals.append("terminate")
                self.code = -15

            def wait(self, timeout=None):
                return self.code

        def popen(command):
            self.assertEqual(command, ["side", "command"])
            started.append(Child())
            return started[-1]

        side = SideProcess(["side", "command"], retry_after=3600, clock=lambda: now[0], popen=popen)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            side.tick()
            side.tick()
            self.assertEqual(len(started), 1)  # running: a round only looks
            started[0].code = -9  # killed by the kernel
            now[0] += 60
            side.tick()
            now[0] += 3599
            side.tick()
            self.assertEqual(len(started), 1)  # not at the next round: after the wait
            now[0] += 1
            side.tick()
            self.assertEqual(len(started), 2)
            side.stop()
        self.assertEqual(started[1].signals, ["terminate"])
        self.assertEqual(out.getvalue().count("side process exit=-9 restart_in=3600"), 1)

    def test_a_real_child_that_ends_or_hangs(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ended = SideProcess([sys.executable, "-c", "raise SystemExit(7)"])
            ended.tick()
            ended.process.wait(timeout=30)
            ended.tick()
            ended.tick()
            self.assertIsNone(ended.process)
            # A command that cannot start waits like a child that ended.
            missing = SideProcess([str(Path(tempfile.gettempdir()) / "vega-v2-no-such-command")])
            missing.tick()
            self.assertIsNone(missing.process)
            # stop() ends a child that is still working.
            busy = SideProcess([sys.executable, "-c", "import time; time.sleep(120)"])
            busy.tick()
            child = busy.process
            busy.stop(wait=20)
            self.assertIsNotNone(child.poll())
        self.assertEqual(out.getvalue().count("side process exit=7 restart_in=3600"), 1)
        self.assertIn("side process error=WORKER_FILENOTFOUNDERROR", out.getvalue())

    def test_the_side_loop_keeps_its_rhythms_and_ends_with_the_database(self):
        calls, now = [], [0.0]
        conn = lambda: types.SimpleNamespace(closed=False)
        worker = types.SimpleNamespace(conn=conn(), calc_conn=conn(), daily=lambda: calls.append("daily"), mirror=lambda: calls.append("mirror"))

        def sleep(seconds):
            now[0] += seconds

        side_loop(worker, stop=lambda: now[0] > 300, daily_every=60, sleep=sleep, clock=lambda: now[0])
        # Five minutes at 60 s cadence: a daily pass each minute, image copies at start and end.
        self.assertEqual((calls.count("daily"), calls.count("mirror")), (6, 2))
        calls.clear()
        now[0] = 0.0
        side_loop(worker, stop=lambda: now[0] > 300, sleep=sleep, clock=lambda: now[0])
        # Default SIDE_DAILY_EVERY=300 s (#165): two daily passes in 300 s (0 s and 300 s).
        self.assertEqual((calls.count("daily"), calls.count("mirror")), (2, 2))
        worker.calc_conn.closed = True
        with self.assertRaises(psycopg.OperationalError):
            side_loop(worker, stop=lambda: False, sleep=sleep, clock=lambda: now[0])

    def test_the_child_asks_to_be_the_first_killed_for_memory(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "oom_score_adj"
            self.assertTrue(prefer_as_oom_victim(str(path)))
            self.assertEqual(path.read_text(), "1000")
            self.assertFalse(prefer_as_oom_victim(str(Path(folder) / "missing" / "oom_score_adj")))

    def test_the_side_process_is_for_the_long_running_worker(self):
        for extra in (["--until-idle"], ["--max-jobs", "1"], ["--lanes", "backfill"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                main(["--side-work", "process", *extra])


@unittest.skipUnless(DSN, "requires dedicated local vega_v2_worker_test DB")
class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = urlparse(DSN)
        if target.hostname not in ("localhost", "127.0.0.1", "::1") or not (
            target.path == "/vega_v2_worker_test" or target.path.startswith("/vega_v2_ta_")
        ):
            raise RuntimeError("dedicated local worker DB required")
        cls.db = connect_local(DSN)

    @classmethod
    def tearDownClass(cls):
        cls.db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
        cls.db.close()

    def setUp(self):
        type(self).db = fresh(DSN, self.db)
        # Leases are checked against the database clock: the fake clock only moves forward.
        self.now = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
        self.api = FakeApi()
        self.api.routes.update(
            {
                "/leagues": {"leagues": [dict(LIGUE1, seasons=["2025/2026"])]},
                "/leagues/" + LIGUE1["id"]: dict(LIGUE1, season="2025/2026"),
                "/teams/" + HOME["id"]: HOME,
                "/teams/" + AWAY["id"]: AWAY,
                "/players/" + PLAYER["id"]: PLAYER,
            }
        )
        client = PitchClient("pk_test_synthetic", interval=0, retries=0, transport=self.api, sleep=lambda _: None)
        self.worker = Worker(Store(self.db), client, clock=lambda: self.now, cohort_delay=0)

    def at(self, value):
        self.now = value
        return planner.plan(self.db, value)

    def test_connections_see_a_dead_database_within_a_minute(self):
        got = self.db.info.get_parameters()
        self.assertEqual(
            {k: got.get(k) for k in ("keepalives_idle", "keepalives_interval", "keepalives_count", "tcp_user_timeout", "connect_timeout")},
            {"keepalives_idle": "30", "keepalives_interval": "10", "keepalives_count": "3", "tcp_user_timeout": "60000", "connect_timeout": "10"},
        )

    def test_a_lost_connection_ends_the_run(self):
        lost = connect_local(DSN)
        worker = Worker(Store(lost), self.worker.client, clock=lambda: self.now, cohort_delay=0)
        lost.close()
        with self.assertRaises(psycopg.OperationalError):
            worker.run(max_jobs=1)
        # The calculator's connection alone is enough.
        calc = connect_local(DSN)
        worker = Worker(Store(self.db), self.worker.client, clock=lambda: self.now, cohort_delay=0, calc_conn=calc)
        calc.close()
        with self.assertRaises(psycopg.OperationalError):
            worker.run(max_jobs=1)

    def test_publication_advances_on_its_rhythm(self):
        x = self.db.execute
        generation = lambda: x("SELECT generation FROM api.publication").fetchone()[0]
        start = generation()
        self.assertIsNone(publish(self.db, self.now, force=True))  # nothing changed
        # A team's version (a match's names its match since 152, FAILURE_MODES.md §35).
        x("INSERT INTO ops.resource_versions(resource_kind, resource_id, version) VALUES ('team', 990, 3)")
        self.assertEqual(publish(self.db, self.now, force=True), start + 3)
        # A write a minute later waits for the rhythm: reads keep their generation meanwhile.
        x("UPDATE ops.resource_versions SET version = version + 1 WHERE resource_id = 990")
        self.assertIsNone(publish(self.db, self.now + timedelta(minutes=1)))
        self.assertEqual(generation(), start + 3)
        self.assertEqual(publish(self.db, self.now + PUBLISH_EVERY), start + 4)
        self.assertEqual(generation(), start + 4)

    def test_daily_models_follow_a_backfilled_season(self):
        x = self.db.execute
        with self.db.transaction():
            season = Store(self.db).season("2019/2020")
        x("INSERT INTO core.competitions(id,name) VALUES (900,'Old League')")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES (900,900,%s,'2019/2020')", (season,))
        x("INSERT INTO core.teams(id,name) VALUES (900,'A'),(901,'B')")
        old = self.now - timedelta(days=2000)
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at,updated_at)
             VALUES (900,900,%s,'pitchapi','finished',900,901,1,0,%s,%s,%s)""", (season, old.date(), old, self.now - timedelta(hours=3)))
        self.assertEqual(due_seasons(self.db, self.now), [season])  # never computed
        x("INSERT INTO agg.calc_runs(kind,model_version,cohort_definition,status,started_at,finished_at) VALUES ('levels','m',%s,'published',%s,%s)",
          (f"season:{season}", self.now - timedelta(hours=2), self.now - timedelta(hours=2)))
        self.assertEqual(due_seasons(self.db, self.now), [])  # computed after its last change
        # The backfill went on after the computation. The season is long over: it waits RECOMPUTE_PAST_AFTER,
        # not RECOMPUTE_AFTER (each pass of a season being backfilled is its whole ranking again).
        computed = lambda ago: x("UPDATE agg.calc_runs SET started_at=%(t)s, finished_at=%(t)s WHERE cohort_definition=%(c)s",
                                 {"t": self.now - ago, "c": f"season:{season}"})
        x("UPDATE core.matches SET updated_at=%s WHERE id=900", (self.now - timedelta(minutes=30),))
        self.assertEqual(due_seasons(self.db, self.now), [])
        computed(RECOMPUTE_PAST_AFTER - timedelta(minutes=10))
        self.assertEqual(due_seasons(self.db, self.now), [])
        computed(RECOMPUTE_PAST_AFTER + timedelta(minutes=10))
        self.assertEqual(due_seasons(self.db, self.now), [season])
        # A season with a match in the last 30 days follows its matches within RECOMPUTE_AFTER
        # (read at noon, so that "once a UTC day" does not make it due by itself).
        noon = self.now.replace(hour=12, minute=0)
        played = noon - timedelta(days=3)
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at,updated_at)
             VALUES (902,900,%s,'pitchapi','finished',901,900,0,0,%s,%s,%s)""", (season, played.date(), played, noon - timedelta(minutes=5)))
        at = lambda ago: x("UPDATE agg.calc_runs SET started_at=%(t)s, finished_at=%(t)s WHERE cohort_definition=%(c)s", {"t": noon - ago, "c": f"season:{season}"})
        at(RECOMPUTE_AFTER + timedelta(minutes=10))
        self.assertEqual(due_seasons(self.db, noon), [season])
        # Changed after a computation under RECOMPUTE_AFTER old: it waits.
        at(RECOMPUTE_AFTER - timedelta(minutes=10))
        self.assertEqual(due_seasons(self.db, noon), [])
        x("DELETE FROM core.matches WHERE id=902")
        computed(timedelta(0))  # computed now: nothing is due for what follows
        # An archive season imported now is never due: the models read PitchAPI editions only.
        with self.db.transaction():
            archive = Store(self.db).season("1970/1971")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label,archive_key) VALUES (901,900,%s,'1970/1971','test:1970')", (archive,))
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
             VALUES (901,901,%s,'vega','finished',900,901,2,2,'1971-01-01')""", (archive,))
        self.assertEqual(due_seasons(self.db, self.now), [])

    def test_a_new_ranking_method_recomputes_the_season_in_progress(self):
        from vega.breakout import MODEL_VERSION as BREAKOUT_VERSION
        from vega.power import METHOD_VERSION

        x = self.db.execute
        noon = self.now.replace(hour=12, minute=0)
        with self.db.transaction():
            season, older = Store(self.db).season("2019/2020"), Store(self.db).season("2018/2019")
        x("INSERT INTO core.competitions(id,name) VALUES (900,'League')")
        x("INSERT INTO core.teams(id,name) VALUES (900,'A'),(901,'B')")
        for edition, s, played in ((900, season, noon - timedelta(days=3)), (901, older, noon - timedelta(days=500))):
            x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES (%s,900,%s,'x')", (edition, s))
            x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at,updated_at)
                 VALUES (%s,%s,%s,'pitchapi','finished',900,901,1,0,%s,%s,%s)""", (edition, edition, s, played.date(), played, played))
            x("INSERT INTO agg.calc_runs(kind,model_version,cohort_definition,status,started_at,finished_at) VALUES ('levels','m',%s,'published',%s,%s)",
              (f"season:{s}", noon - RECOMPUTE_AFTER - timedelta(minutes=10), noon - RECOMPUTE_AFTER - timedelta(minutes=10)))
            x("INSERT INTO agg.power_runs(kind,season_id,method_version,status,linked_leagues) VALUES ('players',%s,%s,'published',0)", (s, METHOD_VERSION))
            # Its breakouts were looked for with that ranking (088): the season is not due for them either.
            x("INSERT INTO agg.breakout_runs(season_id,version,candidates,flagged) VALUES (%s,%s,0,0)", (s, BREAKOUT_VERSION))
        self.assertEqual(due_seasons(self.db, noon), [])  # computed today, by the method of today
        # Both rankings come from another version: the season in progress is due, the one long over waits for its matches to change.
        x("UPDATE agg.power_runs SET method_version='power-ranking-v0' WHERE kind='players'")
        self.assertEqual(due_seasons(self.db, noon), [season])
        # A superseded run is not the ranking; and a computation under RECOMPUTE_AFTER old waits.
        x("UPDATE agg.power_runs SET status='superseded' WHERE season_id=%s", (season,))
        self.assertEqual(due_seasons(self.db, noon), [])
        x("UPDATE agg.power_runs SET status='published' WHERE season_id=%s", (season,))
        x("UPDATE agg.calc_runs SET started_at=%(t)s, finished_at=%(t)s WHERE cohort_definition=%(c)s",
          {"t": noon - RECOMPUTE_AFTER + timedelta(minutes=10), "c": f"season:{season}"})
        self.assertEqual(due_seasons(self.db, noon), [])
        # The same when a league has joined the common scale since the ranking was computed
        # (the ranking read none on it; there is one now): the recent season follows, the old one does not.
        x("UPDATE agg.power_runs SET method_version=%s WHERE kind='players'", (METHOD_VERSION,))
        x("UPDATE agg.calc_runs SET started_at=%(t)s, finished_at=%(t)s WHERE cohort_definition=%(c)s", {"t": noon - RECOMPUTE_AFTER - timedelta(minutes=10), "c": f"season:{season}"})
        self.assertEqual(due_seasons(self.db, noon), [])
        run = x("INSERT INTO agg.power_runs(kind,method_version,status) VALUES ('elo',%s,'published') RETURNING id", (METHOD_VERSION,)).fetchone()[0]
        x("INSERT INTO agg.league_levels(competition_id,entry_level,level,teams,links,linked,run_id) VALUES (900,1500,1500,2,12,true,%s)", (run,))
        self.assertEqual(due_seasons(self.db, noon), [season])
        x("UPDATE agg.power_runs SET linked_leagues=1 WHERE kind='players' AND season_id=%s", (season,))
        self.assertEqual(due_seasons(self.db, noon), [])
        # A match still to play and no forecast of the season's matches: due; forecast, it is not.
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,match_date,kickoff_at,updated_at)
             VALUES (910,900,%s,'pitchapi','not_started',900,901,%s,%s,%s)""", (season, (noon + timedelta(days=5)).date(), noon + timedelta(days=5), noon - timedelta(days=9)))
        self.assertEqual(due_seasons(self.db, noon), [season])
        model = x("""INSERT INTO agg.forecast_models(version,matches,home_base,home_slope,away_base,away_slope,rho,strength_spread,simulations)
                     VALUES ('forecast-v1',1000,0.2,0.9,0.3,0.9,0,90,1000) RETURNING id""").fetchone()[0]
        x("""INSERT INTO agg.match_forecasts(match_id,season_id,home_win,draw,away_win,home_goals,away_goals,likely_home,likely_away,home_elo,away_elo,model_id)
             VALUES (910,%s,0.5,0.25,0.25,1.5,1.1,1,1,1500,1500,%s)""", (season, model))
        self.assertEqual(due_seasons(self.db, noon), [])
        # Shots without Vega expected goals: due once a model exists (or could be fitted), not after.
        x("INSERT INTO core.shots(season_id,match_id,shot_no,x,y,outcome) SELECT season_id, id, 1, 95, 34, 'miss' FROM core.matches WHERE id=910")
        self.assertEqual(due_seasons(self.db, noon), [])  # one shot is no base to fit a model on
        terms = "intercept,angle,distance,distance_sq,angle_distance,header,other_body,from_corner,set_piece,fast_break,free_kick,throw_in,individual_play,header_distance"
        fitted = x(f"INSERT INTO agg.xg_models(version,shots,goals,{terms}) VALUES ('xg-v1',1000,100,{','.join(['0'] * 14)}) RETURNING id").fetchone()[0]
        self.assertEqual(due_seasons(self.db, noon), [season])
        x("INSERT INTO agg.shot_xg(season_id,match_id,shot_no,xg,model_id) VALUES (%s,910,1,0.1,%s)", (season, fitted))
        self.assertEqual(due_seasons(self.db, noon), [])
        # Enough players for the profile axes and no vector yet: due; with the season's model row, not.
        from vega import embedding

        x("INSERT INTO core.players(id,name) SELECT 8000 + g, 'P' || g FROM generate_series(1, 3) g")
        x("""INSERT INTO agg.player_season_stats(player_id,team_id,competition_season_id,season_id,appearances,starts,minutes)
             SELECT 8000 + g, 900, 900, %s, 10, 10, 900 FROM generate_series(1, 3) g""", (season,))
        self.assertEqual(due_seasons(self.db, noon), [])  # three players are no base to learn axes from
        minimum, embedding.MIN_PLAYERS = embedding.MIN_PLAYERS, 3
        try:
            self.assertEqual(due_seasons(self.db, noon), [season])
            # The vectors of an older definition (VI-23 B8): due as if there were none.
            x("INSERT INTO agg.embedding_models(season_id,version,players,statistics,variance_kept) VALUES (%s,'profile-embedding-v0',3,12,0.8)", (season,))
            self.assertEqual(due_seasons(self.db, noon), [season])
            x("UPDATE agg.embedding_models SET version=%s WHERE season_id=%s", (embedding.MODEL_VERSION, season))
            self.assertEqual(due_seasons(self.db, noon), [])
        finally:
            embedding.MIN_PLAYERS = minimum
        # No in-play model yet, a forecast model and goal events to fit one on: a season being played is due.
        from vega import inplay

        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at,updated_at)
             VALUES (911,900,%s,'pitchapi','finished',900,901,1,0,%s,%s,%s)""", (season, (noon - timedelta(days=3)).date(), noon - timedelta(days=3), noon - timedelta(days=9)))
        x("INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,minute) VALUES (%s,911,900,1,'goal',30)", (season,))
        self.assertEqual(due_seasons(self.db, noon), [])  # one goal event is no base to fit on
        floor, inplay.MIN_FIT = inplay.MIN_FIT, 0
        try:
            self.assertEqual(due_seasons(self.db, noon), [season])
            x("""INSERT INTO agg.inplay_models(version,matches,goals,red_matches,q1,q2,q3,q4,q5,q6,after_90,down,up)
                 VALUES ('inplay-v1',600,1500,90,0.13,0.14,0.18,0.16,0.16,0.16,0.07,0.6,1.7)""")
            self.assertEqual(due_seasons(self.db, noon), [])
        finally:
            inplay.MIN_FIT = floor
        # A published player ranking and no breakout run of the present rule: due; with its run, not.
        x("UPDATE agg.breakout_runs SET version='breakout-v0' WHERE season_id=%s", (season,))
        self.assertEqual(due_seasons(self.db, noon), [season])
        x("UPDATE agg.breakout_runs SET version=%s WHERE season_id=%s", (BREAKOUT_VERSION, season))
        self.assertEqual(due_seasons(self.db, noon), [])
        # No return curve yet in a base with appearances enough to learn one: due; with a curve, not.
        from vega import worker as worker_module

        x("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played) VALUES (%s,911,900,8001,90)", (season,))
        self.assertEqual(due_seasons(self.db, noon), [])  # one appearance is no base to learn a curve from
        appearances, worker_module.RETURNS_MIN_APPEARANCES = worker_module.RETURNS_MIN_APPEARANCES, 0
        try:
            self.assertEqual(due_seasons(self.db, noon), [season])
            x("INSERT INTO agg.return_curves(bucket,match_no,returns,minutes,usual_minutes,version) VALUES ('30_59',1,100,37,54,'returns-v1')")
            self.assertEqual(due_seasons(self.db, noon), [])
        finally:
            worker_module.RETURNS_MIN_APPEARANCES = appearances

    def due_season(self):
        """A season with a finished match and no models yet: due at once."""
        x = self.db.execute
        with self.db.transaction():
            season = Store(self.db).season("2019/2020")
        x("INSERT INTO core.competitions(id,name) VALUES (900,'Old League')")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES (900,900,%s,'2019/2020')", (season,))
        x("INSERT INTO core.teams(id,name) VALUES (900,'A'),(901,'B')")
        old = self.now - timedelta(days=2000)
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,kickoff_at)
             VALUES (900,900,%s,'pitchapi','finished',900,901,1,0,%s,%s)""", (season, old.date(), old))
        return season

    def broken(self, module, name):
        """Replace module.name by a function that fails on a bug of ours (no database error); returns its calls."""
        calls = []

        def fail(*args, **kwargs):
            calls.append(args[1:])
            return 1 / 0

        self.addCleanup(setattr, module, name, getattr(module, name))
        setattr(module, name, fail)
        return calls

    def test_a_failing_model_waits_an_hour_instead_of_every_round(self):
        season = self.due_season()
        calls = self.broken(models, "refresh_daily")
        elo = lambda: self.db.execute("SELECT count(*) FROM agg.power_runs WHERE kind='elo'").fetchone()[0]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.daily(), [season])  # the failure is logged, the pass returns
        self.assertEqual((calls, elo()), ([(season,)], 1))
        # The log names the error's class and where it was raised, never its text.
        self.assertRegex(out.getvalue(), rf"daily step=season {season} error=WORKER_ZERODIVISIONERROR@test_worker\.py:\d+ retry_at=")
        self.assertNotIn("division by zero", out.getvalue())
        # No models were published, so the season stays due: the next rounds leave it alone
        # (each of them ran the Elo of every match again before failing at the same place).
        self.now += timedelta(minutes=1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.daily(), [])
        self.assertEqual((calls, elo()), ([(season,)], 1))
        self.now += RETRY_DAILY_AFTER
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.daily(), [season])
        self.assertEqual((calls, elo()), ([(season,)] * 2, 2))
        # Once it works again it is no longer held back.
        setattr(models, "refresh_daily", lambda conn, season, elo=True, global_models=True: None)
        self.now += RETRY_DAILY_AFTER
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.daily(), [season])
        self.assertEqual(self.worker._retry_at, {})

    def test_a_ranked_season_gets_its_action_values_without_a_whole_pass(self):
        # 089: a season with a published player ranking and no reading of the present version is
        # read by one light step; the season's models are not run for it.
        from vega import actions

        x = self.db.execute
        with self.db.transaction():
            season = Store(self.db).season("2019/2020")
        x("INSERT INTO agg.power_runs(kind,season_id,method_version,status) VALUES ('players',%s,'test','published')", (season,))
        passes = self.broken(models, "refresh_daily")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.daily(), [])  # no season is due for its models
        self.assertEqual(passes, [])
        self.assertIn(f"action values season={season} players=0 placed=0", out.getvalue())
        self.assertEqual(x("SELECT season_id, version, players FROM agg.action_value_runs").fetchall(), [(season, actions.MODEL_VERSION, 0)])
        # Read once, the season is left alone at the next rounds.
        self.now += timedelta(minutes=1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.daily(), [])
        self.assertNotIn("action values", out.getvalue())
        # A reading that fails is logged and waits like any step; the rest of the pass is not held back.
        x("DELETE FROM agg.action_value_runs")
        failed = self.broken(actions, "refresh")
        self.now += timedelta(minutes=1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.now += timedelta(minutes=1)
            self.worker.daily()
        self.assertEqual(failed, [(season,)])
        self.assertRegex(out.getvalue(), rf"daily step=actions {season} error=WORKER_ZERODIVISIONERROR@test_worker\.py:\d+ retry_at=")

    def test_the_line_up_model_is_looked_at_once_a_day(self):
        # 090: lineup.refresh decides by itself whether a fit is due; the daily pass asks it once a UTC day.
        from vega import lineup

        answers, calls = [None, 28524], []

        def refresh(conn):
            calls.append(conn is self.worker.calc_conn)
            return answers.pop(0)

        self.addCleanup(setattr, lineup, "refresh", lineup.refresh)
        lineup.refresh = refresh
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.now += timedelta(minutes=1)
            self.worker.daily()
        self.assertEqual(calls, [True])  # asked once; nothing was due, nothing is logged
        self.assertNotIn("lineup model", out.getvalue())
        self.now += timedelta(days=1)
        with contextlib.redirect_stdout(out):
            self.worker.daily()
        self.assertEqual(calls, [True, True])
        self.assertIn("lineup model matches=28524", out.getvalue())
        # A look that fails is logged and tried again after the usual wait, the same day.
        lineup.refresh = lambda conn: 1 / 0
        self.now += timedelta(days=1)
        with contextlib.redirect_stdout(out):
            self.worker.daily()
        self.assertRegex(out.getvalue(), r"daily step=lineups error=WORKER_ZERODIVISIONERROR@test_worker\.py:\d+ retry_at=")
        self.assertNotEqual(self.worker._lineups, self.now.date())

    def test_61m_the_probable_elevens_every_fifteen_minutes(self):
        # FAILURE_MODES §61, 61m: the side work computes our probable elevens (probable.refresh, on the calculation
        # connection) at most every PROBABLE_EVERY (15 minutes) of the daily pass that runs about every minute; a run
        # that fails is logged without its text, waits RETRY_DAILY_AFTER, and the other steps run meanwhile.
        from vega import lineup, probable

        calls, failing = [], []

        def refresh(conn, now):
            if failing:
                failing.pop(0)
                raise RuntimeError("a player's name")
            calls.append((conn is self.worker.calc_conn, now))
            return {"matches": 12, "sides": 23, "deleted": 2}

        self.addCleanup(setattr, probable, "refresh", probable.refresh)
        self.addCleanup(setattr, lineup, "usuals_due", lineup.usuals_due)
        probable.refresh = refresh
        usuals = []
        lineup.usuals_due = lambda conn, today: (usuals.append(today), [])[1]
        self.assertEqual(probable.EVERY, timedelta(minutes=15))
        start = self.now
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for minute in range(16):
                self.now = start + timedelta(minutes=minute)
                self.worker.daily()
        self.assertEqual(calls, [(True, start), (True, start + timedelta(minutes=15))])
        self.assertEqual(out.getvalue().count("probable lineups matches=12 sides=23 deleted=2"), 2)
        failing.append(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.now = start + timedelta(minutes=30)
            self.worker.daily()
            self.now += timedelta(minutes=15)
            self.worker.daily()  # still waiting after the failure
            self.now = start + timedelta(minutes=30) + RETRY_DAILY_AFTER
            self.worker.daily()
        self.assertEqual(len(calls), 3)
        self.assertRegex(out.getvalue(), r"daily step=probable lineups error=WORKER_RUNTIMEERROR@test_worker\.py:\d+ retry_at=")
        self.assertNotIn("a player's name", out.getvalue())
        self.assertEqual(len(usuals), 19)  # the other steps ran at every pass

    def test_the_usual_line_ups_follow_the_ranking_and_the_matches_about_to_start_are_forecast_again(self):
        # 091: the side work writes the award year's usual line-ups when lineup.usuals_due names it; the
        # collection's own round reads the matches about to start (lineup.forecast_matches).
        from vega import lineup

        years, matches, calls = [[2026], []], [2, 0], []
        for name in ("usuals_due", "refresh_usuals", "forecast_matches", "refresh"):
            self.addCleanup(setattr, lineup, name, getattr(lineup, name))
        lineup.refresh = lambda conn: None
        lineup.usuals_due = lambda conn, today: (calls.append(("due", today)), years.pop(0))[1]
        lineup.refresh_usuals = lambda conn, year: (calls.append(("usuals", year)), 310)[1]
        lineup.forecast_matches = lambda conn, now, seen: (calls.append(("matches", seen is self.worker._lineup_seen)), matches.pop(0))[1]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.worker.daily()
        self.assertEqual(calls, [("due", self.now.date()), ("usuals", 2026), ("due", self.now.date())])
        self.assertEqual(out.getvalue().count("usual lineups year=2026 clubs=310"), 1)
        # The collection's round: once per planning round, with the worker's own memory of the matches seen.
        del calls[:]
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.lineup_forecasts(), 2)
            self.assertEqual(self.worker.lineup_forecasts(), 0)
        self.assertEqual(calls, [("matches", True), ("matches", True)])
        self.assertEqual(out.getvalue().count("lineup forecasts matches=2"), 1)
        # Whatever fails there is logged; the collection goes on.
        lineup.forecast_matches = lambda conn, now, seen: 1 / 0
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.lineup_forecasts(), 0)
            self.worker.run(max_jobs=1)
        self.assertEqual(len(re.findall(r"lineup forecasts error=WORKER_ZERODIVISIONERROR@test_worker\.py:\d+", out.getvalue())), 2)

    def test_69m_a_planning_round_grades_the_matches_whose_statistics_arrived(self):
        # FAILURE_MODES § 69: the collection's own round (the side process can be an hour into a season) grades the
        # matches whose player statistics came after their year's run (arrival_grades.refresh), with the worker's clock.
        from vega import arrival_grades

        calls = []
        self.addCleanup(setattr, arrival_grades, "refresh", arrival_grades.refresh)
        arrival_grades.refresh = lambda conn, now: (calls.append((conn is self.worker.calc_conn, now)), {"matches": 1, "players": 24})[1]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.match_grades(), 1)
        self.assertEqual(calls, [(True, self.now)])
        self.assertEqual(out.getvalue().count("match grades matches=1 players=24"), 1)
        # A pass that grades nothing says nothing.
        arrival_grades.refresh = lambda conn, now: (calls.append((conn is self.worker.calc_conn, now)), {"matches": 0, "players": 0})[1]
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.match_grades(), 0)
        self.assertEqual(out.getvalue().count("match grades"), 1)
        # Whatever fails there is logged with its code; the collection goes on, and its planning round calls the step.
        arrival_grades.refresh = lambda conn, now: 1 / 0
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.match_grades(), 0)
            self.worker.run(max_jobs=1)
        self.assertEqual(len(re.findall(r"match grades error=WORKER_ZERODIVISIONERROR@test_worker\.py:\d+", out.getvalue())), 2)

    def test_the_collection_goes_on_whatever_fails_around_it(self):
        # The daily pass, the calculator and the planner all fail on a bug: the worker
        # still takes its job. Before, the first of them ended the process, and the task
        # started again only to fail at the same place before its first job.
        self.due_season()
        failed = [self.broken(models, "refresh_daily"), self.broken(calculator, "process_dirty"), self.broken(planner, "plan")]
        enqueue(self.db, "reference", "league", global_key="catalogue", run_after=self.now)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.worker.run(max_jobs=1), 1)
        self.assertTrue(all(failed))
        for step in ("planner", "daily step=season", "calculator"):
            self.assertIn(step, out.getvalue())
        self.assertEqual(self.db.execute("SELECT state::text FROM ops.fetch_jobs WHERE family='league'").fetchall(), [("done",)])

    def test_with_a_side_process_the_loop_leaves_the_side_work_to_it(self):
        self.due_season()
        rounds = []
        self.worker.side_process = types.SimpleNamespace(tick=lambda: rounds.append("tick"))
        self.worker.daily = lambda: self.fail("the daily pass ran in the loop")
        self.worker.mirror = lambda: self.fail("the image copies ran in the loop")
        self.worker.media_io = (None, None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.worker.run(max_jobs=1), 1)
        self.assertEqual(rounds, ["tick"])

    def test_a_bounded_run_ends_once_nothing_is_due(self):
        # The pilot's loop (pilot.yml): 700 jobs at most, and an end when the calendars
        # give fewer. Without until_idle it waited for a 700th job that never came.
        import time

        enqueue(self.db, "reference", "league", global_key="catalogue", run_after=self.now)
        deadline = time.monotonic() + 60
        with contextlib.redirect_stdout(io.StringIO()):
            done = self.worker.run(max_jobs=700, until_idle=True, idle_sleep=0, stop=lambda: time.monotonic() > deadline)
        self.assertLess(time.monotonic(), deadline, "the run did not end by itself")
        self.assertTrue(0 < done < 700, done)
        due = self.db.execute("SELECT count(*) FROM ops.fetch_jobs WHERE state='pending' AND run_after <= %s", (self.now,)).fetchone()[0]
        self.assertEqual(due, 0)

    def test_an_error_code_never_carries_the_error_s_text(self):
        try:
            {}["a player's name"]
        except KeyError as error:
            self.assertRegex(error_code(error), r"^WORKER_KEYERROR@test_worker\.py:\d+$")
        self.assertEqual(error_code(StoreError("LEASE_LOST")), "LEASE_LOST")

    def test_60x_the_award_race_is_read_again_once_a_utc_day(self):
        # FAILURE_MODES §60, 60x: the pass runs about every 60 s; award.due is asked once a UTC day, the day marked
        # when it succeeds, and each year it lists is read again once. A reread that fails waits RETRY_DAILY_AFTER and
        # is tried again that day, without asking award.due again.
        from vega import award
        from vega.worker import RETRY_DAILY_AFTER

        listed, asked, reread = [[2025], [], [2025], [2025]], [], []
        failing = []

        def due(conn):
            asked.append(self.now)
            return listed.pop(0)

        def again(conn, season):
            if failing:
                failing.pop(0)
                raise RuntimeError("a player's name")
            reread.append((self.now, season))
            return 88

        for name in ("due", "reread"):
            self.addCleanup(setattr, award, name, getattr(award, name))
        award.due, award.reread = due, again
        self.now = self.now.replace(hour=10, minute=0)  # the passes below never cross midnight
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.now += timedelta(minutes=1)  # a match updated between the two passes: due would list the year again
            self.worker.daily()
        self.assertEqual((len(asked), len(reread)), (1, 1))
        self.assertEqual(out.getvalue().count(f"award race season=2025 version={award.AWARD_VERSION} players=88"), 1)
        # The next UTC day: asked again; nothing changed after the race, nothing read.
        self.now += timedelta(days=1)
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.now += timedelta(minutes=1)
            self.worker.daily()
        self.assertEqual((len(asked), len(reread)), (2, 1))
        # The day after, the year listed: read again once.
        self.now += timedelta(days=1)
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.now += timedelta(minutes=1)
            self.worker.daily()
        self.assertEqual((len(asked), len(reread)), (3, 2))
        # A reread that fails: logged without its text, tried again after the wait the same day, due not asked again.
        self.now = self.now.replace(hour=1) + timedelta(days=1)
        failing.append(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.worker.daily()
            self.now += timedelta(minutes=1)
            self.worker.daily()
            self.assertEqual(len(reread), 2)
            self.now += RETRY_DAILY_AFTER
            self.worker.daily()
            self.now += timedelta(minutes=1)
            self.worker.daily()
        self.assertEqual((len(asked), len(reread)), (4, 3))
        self.assertRegex(out.getvalue(), r"daily step=award 2025 error=WORKER_RUNTIMEERROR@test_worker\.py:\d+ retry_at=")
        self.assertNotIn("a player's name", out.getvalue())

    def test_partitioned_tables_are_analysed_once_a_day(self):
        calls = []
        real = self.worker.calc_conn

        class Spy:
            def __getattr__(self, name):
                return getattr(real, name)

            def execute(self, sql, *args, **kwargs):
                if "analyze_partitioned" in str(sql):
                    calls.append(sql)
                return real.execute(sql, *args, **kwargs)

        self.worker.calc_conn = Spy()
        self.worker.daily()
        self.worker.daily()
        self.assertEqual(len(calls), 1)
        self.now += timedelta(days=1)
        self.worker.daily()
        self.assertEqual(len(calls), 2)

    def test_archive_seasons_are_counted_once_a_day(self):
        x = self.db.execute
        with self.db.transaction():
            archive = Store(self.db).season("1970/1971")
        x("INSERT INTO core.competitions(id,name) VALUES (900,'Old League')")
        x("INSERT INTO core.teams(id,name) VALUES (900,'A'),(901,'B')")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label,archive_key) VALUES (901,900,%s,'1970/1971','test:1970')", (archive,))
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date,archive_key)
             VALUES (901,901,%s,'vega','finished',900,901,2,1,'1971-01-01','r:test:0'),
                    (902,901,%s,'vega','canceled',901,900,NULL,NULL,'1971-01-08','r:test:1')""", (archive, archive))
        counts = "SELECT result_competitions,result_matches,results,unplayed,goal_matches,goal_events FROM agg.archive_seasons WHERE season_id=%s"
        self.worker.daily()
        self.assertEqual(x(counts, (archive,)).fetchone(), (1, 2, 1, 1, 0, 0))
        # The same day the counts stay; the next day's pass sees the goals a match received.
        x("""INSERT INTO core.match_events(season_id,match_id,seq,event_type,minute,team_id)
             VALUES (%s,901,1,'goal',10,900),(%s,901,2,'goal',50,901),(%s,901,3,'goal',80,900)""", (archive, archive, archive))
        self.worker.daily()
        self.assertEqual(x(counts, (archive,)).fetchone(), (1, 2, 1, 1, 0, 0))
        self.now += timedelta(days=1)
        self.worker.daily()
        self.assertEqual(x(counts, (archive,)).fetchone(), (1, 2, 1, 1, 1, 3))
        self.assertEqual(x("SELECT season,competitions,events,matches,latest_event::text FROM api.archive_goal_seasons").fetchall(),
                         [("1970/1971", 1, 3, 1, "1971-01-01")])

    def drain(self):
        count = 0
        while self.worker.step():
            count += 1
            self.assertLess(count, 500)
        return count

    def calendar(self, *matches, day=None):
        day = day or self.now.date()
        self.api.routes["/date/" + day.isoformat()] = {"date": day.isoformat(), "matches": list(matches)}

    def mid(self, key):
        return self.db.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider='pitchapi' AND provider_key=%s",
            (key,),
        ).fetchone()[0]

    def watch(self, key):
        return self.db.execute(
            "SELECT state::text, next_check_at, checks FROM ops.match_watch WHERE match_id=%s", (self.mid(key),)
        ).fetchone()

    def jobs(self, key, family=None, state=None):
        return self.db.execute(
            "SELECT family::text, state::text, run_after FROM ops.fetch_jobs WHERE entity_type='match' AND entity_id=%s AND (%s::text IS NULL OR family::text=%s) AND (%s::text IS NULL OR state::text=%s) ORDER BY id",
            (self.mid(key), family, family, state, state),
        ).fetchall()

    def test_match_lifecycle_from_calendar_to_correction(self):
        start = self.now
        a_kick, b_kick = start - timedelta(hours=3), start + timedelta(hours=30)
        self.calendar(
            match("m_aaaaaa", a_kick, "finished", (2, 0)),
            match("m_bbbbbb", b_kick, "not_started", home=AWAY, away=HOME),
            match("m_cccccc", start + timedelta(days=4), "postponed"),
        )
        counts = self.at(start)
        self.assertEqual(counts["calendar"], 9)
        self.assertEqual(counts["reference"], 1)  # the weekly league catalogue
        self.assertEqual(self.at(start).get("calendar", 0), 0)
        self.drain()
        self.assertEqual(self.watch("m_aaaaaa")[:2], ("scheduled", start))
        self.assertEqual(self.watch("m_bbbbbb")[:2], ("scheduled", b_kick + timedelta(minutes=105)))
        self.assertEqual(self.watch("m_cccccc")[:2], ("stopped", None))
        dates = sorted(p for p in self.api.calls if p.startswith("/date/"))
        self.assertEqual(len(dates), 9)
        self.assertEqual(dates[0], "/date/" + (start.date() - timedelta(days=1)).isoformat())

        # Next plan: score check of the finished match, B's lineup forecast and h2h,
        # the active edition's calendar and competition (weekly).
        self.api.routes["/matches/m_aaaaaa"] = match("m_aaaaaa", a_kick, "finished", (2, 0))
        self.api.routes.update(details("m_aaaaaa"))
        self.api.routes["/matches/m_bbbbbb/h2h"] = {"home_wins": 0, "draws": 1, "away_wins": 0, "total_matches": 1}
        self.api.routes["/leagues/l_aaaaaa/matches"] = {
            "league": {"id": "l_aaaaaa", "name": "Ligue 1"},
            "matches": [
                match("m_aaaaaa", a_kick, "finished", (2, 0)),
                match("m_bbbbbb", b_kick, "not_started", home=AWAY, away=HOME),
            ],
        }
        counts = self.at(start)
        self.assertEqual((counts["summary"], counts["lineups"], counts["h2h"], counts["reference"]), (1, 1, 1, 2))
        self.drain()
        state, next_at, checks = self.watch("m_aaaaaa")
        self.assertEqual((state, next_at, checks), ("final", start + timedelta(hours=24), 1))
        self.assertEqual(len(self.jobs("m_aaaaaa", state="done")), 13)  # summary + 12 families
        self.assertEqual([row[1] for row in self.jobs("m_aaaaaa", "summary", "pending")], ["pending"])
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM ops.family_state WHERE match_id=%s AND status IN ('ok','unavailable')",
                (self.mid("m_aaaaaa"),),
            ).fetchone()[0],
            13,
        )
        # The lineup forecast was not published yet: a permanent failure, kept visible.
        self.assertEqual(self.jobs("m_bbbbbb", "lineups")[0][1], "failed")
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.fetch_log").fetchone()[0], len(self.api.calls))

        # Calculator: the dirty scopes of the finished match become season rows.
        self.worker.calculate()
        goals, minutes = self.db.execute(
            "SELECT s.goals_sum, s.appearances FROM agg.player_season_stats s JOIN core.provider_ids p ON p.entity_type='player' AND p.entity_id=s.player_id WHERE p.provider_key=%s",
            (PLAYER["id"],),
        ).fetchone()
        self.assertEqual((goals, minutes), (2, 1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.dirty_scopes").fetchone()[0], 0)

        # A at +24 h: the provider corrected the score, details are fetched once more.
        self.api.routes["/matches/m_aaaaaa"] = match("m_aaaaaa", a_kick, "finished", (2, 1))
        self.at(start + timedelta(hours=24, minutes=1))
        self.worker.lanes = ("score",)
        self.drain()
        self.assertEqual(self.watch("m_aaaaaa")[0], "corrected")
        # #168: pre-match h2h is already collected ('ok') and is not re-fetched on post-match score correction.
        self.assertEqual(len(self.jobs("m_aaaaaa", state="pending")), len(DETAIL_FAMILIES) - 1)
        self.assertEqual(self.jobs("m_aaaaaa", "h2h", "pending"), [])
        self.assertEqual(
            self.db.execute("SELECT away_score FROM core.matches WHERE id=%s", (self.mid("m_aaaaaa"),)).fetchone()[0],
            1,
        )
        self.worker.lanes = ("score", "details", "reference")

        # B at kickoff: the failed forecast is revived, the confirmed lineups arrive.
        self.api.routes.update(details("m_bbbbbb", goals=1))
        self.assertEqual(self.at(b_kick + timedelta(minutes=1))["lineups"], 1)
        self.drain()
        self.assertEqual(self.jobs("m_bbbbbb", "lineups")[0][1], "done")

        # +105: still playing, so checks every 2 minutes; +107: finished.
        self.api.routes["/matches/m_bbbbbb"] = match("m_bbbbbb", b_kick, "in_play", (1, 1))
        self.at(b_kick + timedelta(minutes=105))
        self.drain()
        self.assertEqual(self.watch("m_bbbbbb")[:2], ("waiting_final", b_kick + timedelta(minutes=107)))
        self.api.routes["/matches/m_bbbbbb"] = match("m_bbbbbb", b_kick, "finished", (1, 1))
        self.at(b_kick + timedelta(minutes=107))
        self.drain()
        self.assertEqual(self.watch("m_bbbbbb")[0], "final")
        # lineups at kickoff, h2h before, two score checks, then the 11 remaining families (h2h already collected, #168).
        self.assertEqual(len(self.jobs("m_bbbbbb", state="done")), 1 + 1 + 2 + (len(DETAIL_FAMILIES) - 1))

        # The run report carries measurements only, never names or other provider values.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "worker.md"
            report(self.worker, path, jobs=1, seconds=0)
            text = path.read_text(encoding="utf-8")
        for secret in (HOME["name"], AWAY["name"], PLAYER["name"], "m_aaaaaa", "t_aaaaaa"):
            self.assertNotIn(secret, text)
        self.assertIn("## Watches", text)

    def test_line_ups_are_read_again_shortly_before_kick_off(self):
        # 48 hours before (the forecast), 50 and 25 minutes before (the eleven a club has announced), 10 minutes
        # before while the two elevens are not both confirmed, at kick-off.
        start = self.now
        kick = start + timedelta(hours=30)
        self.calendar(match("m_bbbbbb", kick, "not_started"))
        self.api.routes.update(details("m_bbbbbb", goals=1))
        read = lambda: sum(1 for call in self.api.calls if call == "/matches/m_bbbbbb/lineups")

        def fetch():
            # The store dates an attempt by the database's clock; the test's clock is ahead of it.
            self.drain()
            self.db.execute("UPDATE ops.family_state SET last_attempt_at=%s WHERE family='lineups'", (self.now,))

        self.at(start)
        fetch()
        if not read():  # the calendar's match is watched from the round after
            self.assertEqual(self.at(start + timedelta(minutes=1))["lineups"], 1)
            fetch()
        self.assertEqual(read(), 1)
        steps = [(-51, 0), (-49, 1), (-40, 0), (-24, 1), (-15, 0), (-9, 1), (-5, 0), (1, 1), (3, 0)]
        for minutes, due in steps:
            self.assertEqual(self.at(kick + timedelta(minutes=minutes)).get("lineups", 0), due, minutes)
            fetch()
        self.assertEqual(read(), 5)
        self.assertEqual(self.jobs("m_bbbbbb", "lineups")[0][1], "done")

    def test_two_confirmed_elevens_are_not_read_again_ten_minutes_before(self):
        start = self.now
        kick = start + timedelta(hours=30)
        self.calendar(match("m_bbbbbb", kick, "not_started"))
        self.api.routes.update(details("m_bbbbbb", goals=1))

        def fetch():
            self.drain()
            self.db.execute("UPDATE ops.family_state SET last_attempt_at=%s WHERE family='lineups'", (self.now,))

        self.at(start)
        fetch()
        self.at(start + timedelta(minutes=1))
        fetch()
        self.assertEqual(self.at(kick - timedelta(minutes=24)).get("lineups", 0), 1)
        fetch()
        # Both clubs have confirmed their eleven by then.
        key = self.db.execute("SELECT season_id, id, home_team_id, away_team_id FROM core.matches WHERE id = (SELECT match_id FROM ops.family_state WHERE family='lineups')").fetchone()
        self.db.execute("DELETE FROM core.lineups WHERE match_id = %s", (key[1],))
        self.db.execute(
            "INSERT INTO core.lineups(season_id, match_id, team_id, side, confirmed) VALUES (%s, %s, %s, 'home', true), (%s, %s, %s, 'away', true)",
            (key[0], key[1], key[2], key[0], key[1], key[3]),
        )
        self.assertEqual(self.at(kick - timedelta(minutes=9)).get("lineups", 0), 0)
        self.db.execute("UPDATE core.lineups SET confirmed = false WHERE match_id = %s AND side = 'away'", (key[1],))
        self.assertEqual(self.at(kick - timedelta(minutes=8)).get("lineups", 0), 1)

    def test_rescheduled_and_never_final_watches(self):
        start = self.now
        e_kick = start - timedelta(hours=1)
        self.api.routes["/matches/m_eeeeee"] = match("m_eeeeee", e_kick, "in_play", home=AWAY, away=HOME)
        self.calendar(
            match("m_dddddd", start + timedelta(hours=5), "postponed"),
            match("m_eeeeee", e_kick, "in_play", home=AWAY, away=HOME),
        )
        self.at(start)
        self.drain()
        self.assertEqual(self.watch("m_dddddd")[0], "stopped")
        self.assertEqual(self.watch("m_eeeeee")[:2], ("scheduled", e_kick + timedelta(minutes=105)))
        self.worker.lanes = ("score",)
        self.at(e_kick + timedelta(minutes=105))
        self.drain()
        self.assertEqual(self.watch("m_eeeeee")[:2], ("waiting_final", e_kick + timedelta(minutes=107)))

        # The next day's calendar gives D a new date: the watch restarts on it. The calendar
        # is read once per UTC day, and the check above may already have crossed midnight
        # (a run started after 23:15 UTC): an hour past the same time next day, a day's
        # read is due whatever the hour this runs at.
        new_kick = start + timedelta(days=3)
        self.calendar(match("m_eeeeee", e_kick, "in_play", home=AWAY, away=HOME))
        self.calendar(match("m_dddddd", new_kick, "not_started"), day=new_kick.date())
        self.at(start + timedelta(days=1, hours=1))
        self.drain()
        self.assertEqual(self.watch("m_dddddd")[:2], ("scheduled", new_kick + timedelta(minutes=105)))

        # E never reaches a final status: hourly, then daily, then stopped at +7 days.
        self.at(e_kick + timedelta(days=7, minutes=1))
        self.drain()
        self.assertEqual(self.watch("m_eeeeee")[:2], ("stopped", None))
        self.assertEqual(
            self.db.execute("SELECT kind::text FROM ops.data_warnings WHERE match_id=%s", (self.mid("m_eeeeee"),)).fetchone()[0],
            "score_never_final",
        )

    def test_a_match_left_not_started_after_its_kickoff_is_asked_again_once_a_day(self):
        start = self.now
        old = start - timedelta(days=10)
        self.calendar(
            match("m_gggggg", start + timedelta(days=2), "not_started"),
            match("m_hhhhhh", start + timedelta(days=2), "not_started", home=AWAY, away=HOME),
        )
        self.at(start)
        self.drain()
        # Both were to be played ten days ago and nothing follows them (the base met them after their day).
        ids = [self.mid("m_gggggg"), self.mid("m_hhhhhh")]
        self.db.execute("UPDATE core.matches SET kickoff_at=%s, match_date=%s WHERE id = ANY(%s)", (old, old.date(), ids))
        self.db.execute("DELETE FROM ops.match_watch WHERE match_id = ANY(%s)", (ids,))
        self.db.execute("DELETE FROM ops.fetch_jobs WHERE entity_type='match' AND entity_id = ANY(%s)", (ids,))
        # The provider has given the first a new date and left the second where it was.
        moved = start + timedelta(days=15)
        self.api.routes["/matches/m_gggggg"] = match("m_gggggg", moved, "not_started")
        self.api.routes["/matches/m_hhhhhh"] = match("m_hhhhhh", old, "not_started", home=AWAY, away=HOME)
        self.calendar()
        self.worker.lanes = ("score",)
        self.assertEqual(self.at(start + timedelta(minutes=1))["overdue"], 2)
        self.drain()
        self.assertEqual(self.db.execute("SELECT kickoff_at FROM core.matches WHERE id=%s", (ids[0],)).fetchone()[0], moved)
        self.assertEqual(self.watch("m_gggggg")[:2], ("scheduled", moved + timedelta(minutes=105)))
        self.assertEqual(self.watch("m_hhhhhh")[:2], ("stopped", None))
        self.assertEqual(self.db.execute("SELECT kind::text FROM ops.data_warnings WHERE match_id=%s", (ids[1],)).fetchone()[0], "score_never_final")
        # Once a day: nothing more the same day, the one still overdue the day after.
        self.assertEqual(self.at(start + timedelta(minutes=10))["overdue"], 0)
        self.assertEqual(self.at(start + timedelta(days=1, minutes=10))["overdue"], 1)

    def test_a_match_the_day_calendar_moves_changes_day_too(self):
        # /date/{d} gives a match its kick-off and no day (the provider's real shape). A
        # moved match kept its first day, and the site listed it on that day.
        def listed(key, kickoff):
            item = match(key, kickoff, "not_started")
            del item["date"]
            return item

        start = self.now
        first = start + timedelta(days=2)
        self.calendar(listed("m_dddddd", first), day=first.date())
        self.at(start)
        self.drain()
        stored = "SELECT match_date, kickoff_at FROM core.matches WHERE id=%s"
        self.assertEqual(self.db.execute(stored, (self.mid("m_dddddd"),)).fetchone(), (first.date(), first))
        moved = first + timedelta(days=3)
        self.calendar(day=first.date())
        self.calendar(listed("m_dddddd", moved), day=moved.date())
        self.at(start + timedelta(days=1, hours=1))
        self.drain()
        self.assertEqual(self.db.execute(stored, (self.mid("m_dddddd"),)).fetchone(), (moved.date(), moved))

    def test_failures_retry_then_stop_and_daily_revival(self):
        start = self.now
        kick = start - timedelta(hours=2)
        self.calendar(match("m_ffffff", kick, "finished", (0, 0)))
        self.at(start)
        self.drain()
        self.worker.lanes = ("score",)
        self.api.errors["/matches/m_ffffff"] = (503, "INTERNAL_SERVER_ERROR")
        self.at(start)
        self.drain()
        family, state, run_after = self.jobs("m_ffffff", "summary")[-1]
        self.assertEqual(state, "pending")  # transient: retried with backoff
        self.assertGreater(run_after, start)
        self.assertEqual(self.watch("m_ffffff")[0], "scheduled")
        self.api.errors["/matches/m_ffffff"] = (404, "RESOURCE_NOT_FOUND")
        self.now = run_after
        self.drain()
        self.assertEqual(self.jobs("m_ffffff", "summary")[-1][1], "failed")
        self.assertEqual(self.watch("m_ffffff")[:2], ("stopped", None))
        codes = [r[0] for r in self.db.execute("SELECT error_code FROM ops.parse_failures WHERE family='summary' ORDER BY id")]
        self.assertEqual(codes, ["HTTP_SERVER_ERROR", "RESOURCE_NOT_FOUND"])
        # A permanent failure stays failed; a transient one gets a new try a day later.
        self.db.execute(
            "UPDATE ops.fetch_jobs SET state='failed', last_error_code='HTTP_SERVER_ERROR' WHERE family='calendar' AND target_date=%s",
            (start.date(),),
        )
        self.assertEqual(self.at(start + timedelta(hours=25))["revived"], 1)
        self.assertEqual(self.jobs("m_ffffff", "summary")[-1][1], "failed")

    def test_a_refused_profile_logs_the_provider_s_reason_as_a_category(self):
        # The provider answers 403 with a sentence: the log keeps its category only.
        def refuse(request, timeout):
            return 403, {}, json.dumps({"message": "Access denied for this resource: p_aaaaaa"}).encode()

        self.db.execute("INSERT INTO core.players(id,name) VALUES (901,'Synthetic Player')")
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi','p_aaaaaa',901)")
        enqueue(self.db, "reference", "player", entity_type="player", entity_id=901, run_after=self.now)
        self.worker.client._transport = refuse
        self.worker.lanes = ("reference",)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(self.worker.step())
        self.assertRegex(out.getvalue(), r"family=player job=\d+ error=HTTP_ACCESS_DENIED reason=access_denied\n")
        self.assertNotIn("this resource", out.getvalue())

    def test_a_profile_the_plan_does_not_hold_is_unavailable_not_failed(self):
        # 403 PLAN_UPGRADE_REQUIRED on a player of a league we do not collect: the job ends, nothing is logged as failed.
        def refuse(request, timeout):
            return 403, {}, json.dumps({"error": {"code": "PLAN_UPGRADE_REQUIRED", "message": "this league is on the Pro plan"}}).encode()

        self.db.execute("INSERT INTO core.players(id,name) VALUES (902,'Synthetic Player')")
        self.db.execute("INSERT INTO core.provider_ids(entity_type,provider,provider_key,entity_id) VALUES ('player','pitchapi','p_bbbbbb',902)")
        enqueue(self.db, "reference", "player", entity_type="player", entity_id=902, run_after=self.now)
        self.worker.client._transport = refuse
        self.worker.lanes = ("reference",)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(self.worker.step())
        self.assertNotIn("error=", out.getvalue())
        self.assertEqual(self.db.execute("SELECT state::text, last_error_code FROM ops.fetch_jobs WHERE family='player' AND entity_id=902").fetchone(), ("done", None))
        status, due = self.db.execute("SELECT status::text, next_due - last_attempt_at FROM ops.reference_state WHERE entity_type='player' AND entity_id=902").fetchone()
        self.assertEqual((status, due), ("unavailable", timedelta(days=30)))
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.parse_failures WHERE entity_type='player' AND entity_id=902").fetchone()[0], 0)
        # The same answer for a match is no answer: the plan no longer covers a league we collect.
        from vega.pitchapi import PitchError

        with self.assertRaises(PitchError) as refused:
            self.worker.client.fetch("/matches/m_aaaaaa/lineups")
        self.assertEqual((refused.exception.code, refused.exception.status), ("PLAN_UPGRADE_REQUIRED", 403))

    def test_PL19_daily_quota_and_subscription_suspended_defer_without_burning_attempts_or_watches(self):
        start = self.now
        kick = start - timedelta(hours=2)
        self.calendar(match("m_quot01", kick, "in_play"))
        self.at(start)
        self.drain()
        mid = self.mid("m_quot01")
        self.db.execute("DELETE FROM ops.fetch_jobs")
        enqueue(self.db, "score", "summary", entity_type="match", entity_id=mid, run_after=start)
        watch_before = self.watch("m_quot01")[0]

        # 1. 429 DAILY_QUOTA_EXCEEDED defers summary job to now + Retry-After without burning attempts or stopping watch.
        def quota_exceeded(request, timeout):
            return (
                429,
                {"Retry-After": "7200", "X-Quota-Limit": "15000", "X-Quota-Remaining": "0", "X-Quota-Reset": "7200"},
                json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED", "message": "daily quota exceeded"}}).encode(),
            )

        self.worker.client._transport = quota_exceeded
        self.worker.lanes = ("score",)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(self.worker.step())
        row = self.db.execute(
            "SELECT state::text, attempts, run_after, last_error_code FROM ops.fetch_jobs WHERE family='summary' AND entity_id=%s",
            (mid,),
        ).fetchone()
        self.assertEqual((row[0], row[1], row[3]), ("pending", 0, "DAILY_QUOTA_EXCEEDED"))
        self.assertEqual(row[2], start + timedelta(seconds=7200))
        self.assertEqual(self.watch("m_quot01")[0], watch_before)
        self.assertIn("DAILY_QUOTA_EXCEEDED", out.getvalue())
        self.assertEqual(out.getvalue().count("provider_paused=true"), 1, "emit exactly one provider_paused=true line per pause")
        self.assertIn("release=ok", out.getvalue())

        # 1b. planner.observe() MUST NOT shorten a provider-deferred run_after (P1-18).
        planner.observe(self.db, mid, kickoff_at=kick, status="finished", now=start + timedelta(minutes=1))
        row_after_obs = self.db.execute(
            "SELECT run_after FROM ops.fetch_jobs WHERE family='summary' AND entity_id=%s", (mid,)
        ).fetchone()
        self.assertEqual(row_after_obs[0], start + timedelta(seconds=7200))

        # 1c. Process-wide provider pause blocks claiming another due job until pause_until (Fable P2-5).
        enqueue(self.db, "score", "calendar", target_date=start.date() + timedelta(days=5), run_after=start + timedelta(minutes=5))
        self.now = start + timedelta(minutes=10)
        self.assertIsNone(self.worker.claim_next(), "process-wide pause must block doomed claims until provider reset")
        self.assertFalse(self.worker.step())
        self.db.execute("DELETE FROM ops.fetch_jobs WHERE family='calendar'")

        # 2. 403 SUBSCRIPTION_SUSPENDED defers by 15m without burning attempts or stopping watch, emitting billing log.
        def suspended(request, timeout):
            return 403, {}, json.dumps({"error": {"code": "SUBSCRIPTION_SUSPENDED", "message": "billing issue"}}).encode()

        self.now = start + timedelta(seconds=7200)
        self.worker.client._transport = suspended
        out2 = io.StringIO()
        with contextlib.redirect_stdout(out2):
            self.assertTrue(self.worker.step())
        row2 = self.db.execute(
            "SELECT state::text, attempts, run_after, last_error_code FROM ops.fetch_jobs WHERE family='summary' AND entity_id=%s",
            (mid,),
        ).fetchone()
        self.assertEqual((row2[0], row2[1], row2[3]), ("pending", 0, "SUBSCRIPTION_SUSPENDED"))
        self.assertEqual(row2[2], self.now + timedelta(minutes=15))
        self.assertEqual(self.watch("m_quot01")[0], watch_before)
        self.assertIn("SUBSCRIPTION_SUSPENDED", out2.getvalue())
        self.assertIn("billing_error", out2.getvalue())
        self.assertEqual(out2.getvalue().count("provider_paused=true"), 1)

        # 3. Huge or tiny Retry-After clamps cleanly to [60, 86400] without OverflowError (Fable P2-5).
        self.now = row2[2]
        self.worker.client._transport = lambda *_: (
            429,
            {"Retry-After": "9999999999999999"},
            json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED"}}).encode(),
        )
        self.assertTrue(self.worker.step())
        row3 = self.db.execute(
            "SELECT run_after FROM ops.fetch_jobs WHERE family='summary' AND entity_id=%s", (mid,)
        ).fetchone()
        self.assertEqual(row3[0], self.now + timedelta(seconds=86400))

        self.now = row3[0]
        self.worker.client._transport = lambda *_: (
            429,
            {"Retry-After": "5"},
            json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED"}}).encode(),
        )
        self.assertTrue(self.worker.step())
        row4 = self.db.execute(
            "SELECT run_after FROM ops.fetch_jobs WHERE family='summary' AND entity_id=%s", (mid,)
        ).fetchone()
        self.assertEqual(row4[0], self.now + timedelta(seconds=60))

        # 4. If release() fails (lost lease token), worker logs release failure instead of claiming outcome=deferred (P1-18).
        self.now = row4[0]
        def steal_and_quota(request, timeout):
            self.db.execute("UPDATE ops.fetch_jobs SET lease_token='00000000-0000-0000-0000-000000000001' WHERE family='summary' AND entity_id=%s", (mid,))
            return 429, {"Retry-After": "300"}, json.dumps({"error": {"code": "DAILY_QUOTA_EXCEEDED"}}).encode()

        self.worker.client._transport = steal_and_quota
        out3 = io.StringIO()
        with contextlib.redirect_stdout(out3):
            self.assertTrue(self.worker.step())
        self.assertIn("outcome=release_lease_lost", out3.getvalue())
        self.assertNotIn("outcome=deferred", out3.getvalue())
        self.assertEqual(out3.getvalue().count("provider_paused=true"), 1, "provider_paused=true MUST still fire when release loses lease")
        self.assertIn("release=lease_lost", out3.getvalue())

    def test_date_matches_without_edition_and_new_statuses(self):
        # Real /date responses name the competition but not the edition.
        start = self.now
        self.api.routes["/leagues/" + LIGUE1["id"]] = dict(LIGUE1, seasons=["2024/2025", "2025/2026"])
        self.calendar(
            match("m_iiiiii", start + timedelta(hours=4), "not_started", season=None),
            dict(match("m_jjjjjj", start - timedelta(hours=1), "in_play", season=None, home=AWAY, away=HOME), status="abandoned"),
        )
        self.at(start)
        self.worker.lanes = ("score",)
        self.drain()
        label, current = self.db.execute(
            "SELECT cs.native_label, cs.is_current FROM core.matches m JOIN core.competition_seasons cs ON cs.id=m.competition_season_id WHERE m.id=%s",
            (self.mid("m_iiiiii"),),
        ).fetchone()
        self.assertEqual((label, current), ("2025/2026", True))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM core.competition_seasons WHERE is_current").fetchone()[0], 1
        )
        self.assertEqual(self.watch("m_iiiiii")[0], "scheduled")
        # An unknown status is reported as a path and leaves the rest of the day intact.
        self.assertIsNone(self.db.execute("SELECT status FROM core.matches WHERE id=%s", (self.mid("m_jjjjjj"),)).fetchone()[0])
        self.assertEqual(
            self.db.execute("SELECT field_path FROM ops.unknown_fields WHERE family='calendar'").fetchall(),
            [("match.status.abandoned",)],
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.parse_failures").fetchone()[0], 0)

    def test_summary_edition_wins_over_the_assumed_one(self):
        start = self.now
        self.api.routes["/leagues/" + LIGUE1["id"]] = dict(LIGUE1, seasons=["2024/2025", "2025/2026"])
        kick = start - timedelta(hours=3)
        self.calendar(match("m_llllll", kick, "finished", (1, 0), season=None))
        self.at(start)
        self.worker.lanes = ("score",)
        self.drain()
        # /matches/{id} says the match belongs to 2024/2025, not the current edition.
        self.api.routes["/matches/m_llllll"] = match("m_llllll", kick, "finished", (1, 0), season="2024/2025")
        self.at(start)
        self.drain()
        label = self.db.execute(
            "SELECT cs.native_label FROM core.matches m JOIN core.competition_seasons cs ON cs.id=m.competition_season_id WHERE m.id=%s",
            (self.mid("m_llllll"),),
        ).fetchone()[0]
        self.assertEqual((label, self.watch("m_llllll")[0]), ("2024/2025", "final"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.parse_failures").fetchone()[0], 0)

    def test_a_removed_league_is_neither_collected_nor_kept(self):
        # The user removed some leagues (18 Nov 2026, scope.REMOVED); PitchAPI's day calendar
        # and catalogue still list them. Nothing of them is written: no competition, edition,
        # match, watch or team seen only there, and neither their league nor their teams are read.
        removed = {"id": "l_2ApGa4", "name": "J. League", "country_code": "JPN"}
        far, near = {"id": "t_jjjjjj", "name": "Far FC"}, {"id": "t_kkkkkk", "name": "Near FC"}
        self.assertIn(removed["id"], scope.REMOVED)
        kick = self.now + timedelta(hours=5)
        gone = dict(match("m_jjjjjj", kick, "not_started"), league=removed, home_team=far, away_team=near)
        del gone["season"]  # as /date gives it: the edition is read from the league's profile
        self.calendar(match("m_aaaaaa", kick, "not_started"), gone)
        self.api.routes["/leagues"] = {"leagues": [dict(LIGUE1, seasons=["2025/2026"]), dict(removed, seasons=["2026"])]}
        self.api.routes["/leagues/" + removed["id"]] = dict(removed, season="2026")
        self.at(self.now)
        self.drain()
        self.at(self.now)
        self.drain()
        self.assertTrue(self.mid("m_aaaaaa"))
        keys = [r[0] for r in self.db.execute("SELECT provider_key FROM core.provider_ids WHERE provider='pitchapi'")]
        for key in ("l_2ApGa4", "m_jjjjjj", "t_jjjjjj", "t_kkkkkk"):
            self.assertNotIn(key, keys)
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.competitions WHERE name='J. League'").fetchone()[0], 0)
        self.assertNotIn("/leagues/" + removed["id"], self.api.calls)
        self.assertFalse([c for c in self.api.calls if c in ("/teams/t_jjjjjj", "/teams/t_kkkkkk")])

    def test_a_removed_league_already_in_the_base_is_purged(self):
        # Collected in full before its removal: two editions, a finished match with its 12
        # families, a match to come with its watch, rounds, calculations. The purge removes the
        # league and all of it; a kept league sharing a team keeps everything; a second purge
        # finds nothing; the calculations run again on what is left.
        gone = {"id": "l_2ApGa4", "name": "J. League", "country_code": "JPN"}
        far, near = {"id": "t_jjjjjj", "name": "Far FC"}, {"id": "t_kkkkkk", "name": "Near FC"}
        other = {"id": "p_jjjjjj", "name": "Player Seen There Only"}
        start = self.now
        before = scope.REMOVED
        scope.REMOVED = {}
        try:
            played, coming = start - timedelta(hours=3), start + timedelta(hours=30)
            self.calendar(
                match("m_aaaaaa", played, "finished", (2, 0)),
                dict(match("m_jjjjjj", played, "finished", (1, 1)), league=gone),
                dict(match("m_kkkkkk", coming, "not_started"), league=gone, home_team=far, away_team=near),
                dict(match("m_llllll", played - timedelta(days=200), "finished", (0, 1), season="2024/2025"), league=gone),
            )
            self.api.routes["/leagues"] = {"leagues": [dict(LIGUE1, seasons=["2025/2026"]), dict(gone, seasons=["2024/2025", "2025/2026"])]}
            self.api.routes["/leagues/" + gone["id"]] = dict(gone, season="2025/2026")
            for key, kick, score, league in (("m_aaaaaa", played, (2, 0), LIGUE1), ("m_jjjjjj", played, (1, 1), gone)):
                self.api.routes["/matches/" + key] = dict(match(key, kick, "finished", score), league=league)
                self.api.routes.update(details(key))
            # The removed league's match is played by a player seen nowhere else.
            players = json.loads(json.dumps(self.api.routes["/matches/m_jjjjjj/players"]).replace(PLAYER["id"], other["id"]))
            self.api.routes["/matches/m_jjjjjj/players"] = players
            self.api.routes["/matches/m_jjjjjj/lineups"]["home"]["starters"][0]["player_id"] = other["id"]
            self.api.routes.update({"/players/" + other["id"]: other, "/teams/" + far["id"]: far, "/teams/" + near["id"]: near})
            self.at(start)
            self.drain()
            self.at(start)
            self.drain()
            self.worker.calculate()
        finally:
            scope.REMOVED = before
        x = self.db.execute
        comp = x("SELECT entity_id FROM core.provider_ids WHERE entity_type='competition' AND provider_key='l_2ApGa4'").fetchone()[0]
        editions = [r[0] for r in x("SELECT id FROM core.competition_seasons WHERE competition_id=%s", (comp,))]
        matches = [r[0] for r in x("SELECT id FROM core.matches WHERE competition_season_id = ANY(%s)", (editions,))]
        self.assertEqual((len(editions), len(matches)), (2, 3))
        self.assertTrue(x("SELECT count(*) FROM ops.family_state WHERE match_id = ANY(%s)", (matches,)).fetchone()[0])
        kept = x("SELECT count(*) FROM core.matches").fetchone()[0] - 3
        kept_stats = x("SELECT count(*) FROM ops.family_state WHERE NOT match_id = ANY(%s)", (matches,)).fetchone()[0]
        # Published player rankings of both seasons (2024/25 has only removed matches) and of one
        # without them: the purge sends the first two back to be ranked again (power.stale_rankings),
        # since a past season's ranking is otherwise never computed again.
        from vega.power import METHOD_VERSION, stale_rankings

        seasons = dict(x("SELECT label, id FROM core.seasons").fetchall())
        untouched = Store(self.db).season("2019/2020")
        for season in (seasons["2024/2025"], seasons["2025/2026"], untouched):
            x("INSERT INTO agg.power_runs(kind,season_id,method_version,status) VALUES ('players',%s,%s,'published')", (season, METHOD_VERSION))
        self.assertEqual(stale_rankings(self.db), [])
        followed = """SELECT p.provider_key FROM ops.reference_state r JOIN core.provider_ids p
                      ON p.entity_type::text = r.entity_type::text AND p.entity_id = r.entity_id AND p.provider = 'pitchapi' ORDER BY 1"""
        self.assertEqual([r[0] for r in x(followed)], ["p_aaaaaa", "p_jjjjjj", "t_aaaaaa", "t_bbbbbb", "t_jjjjjj", "t_kkkkkk"])

        # The calculations wrote rows of their own for the removed editions (agg, no ON DELETE).
        self.assertTrue(x("SELECT count(*) FROM agg.team_season_stats WHERE competition_season_id = ANY(%s)", (editions,)).fetchone()[0])
        # As in production: the collection's role and the calculations' role, each on its own
        # connection (017_roles.sql); the first cannot even read agg, the second cannot write core.
        collect, calc = connect_local(DSN), connect_local(DSN)
        self.addCleanup(collect.close)
        self.addCleanup(calc.close)
        collect.execute("SET ROLE vega_collect")
        calc.execute("SET ROLE vega_calc")
        self.assertEqual(scope.purge(collect, calc), {"competitions": 1, "editions": 2, "matches": 3})
        self.assertEqual(x("SELECT count(*) FROM agg.team_season_stats WHERE competition_season_id = ANY(%s)", (editions,)).fetchone()[0], 0)
        # A team or player seen only there is no longer read every month (its profile stays);
        # one that also plays elsewhere still is.
        self.assertEqual([r[0] for r in x(followed)], ["p_aaaaaa", "t_aaaaaa", "t_bbbbbb"])
        self.assertEqual(x("SELECT count(*) FROM core.players WHERE name = 'Player Seen There Only'").fetchone()[0], 1)
        self.assertEqual(stale_rankings(self.db), [seasons["2025/2026"], seasons["2024/2025"]])
        self.assertEqual(x("SELECT count(*) FROM core.competitions WHERE id=%s", (comp,)).fetchone()[0], 0)
        self.assertEqual(x("SELECT count(*) FROM core.competition_seasons WHERE id = ANY(%s)", (editions,)).fetchone()[0], 0)
        self.assertEqual(x("SELECT count(*) FROM core.matches WHERE id = ANY(%s)", (matches,)).fetchone()[0], 0)
        self.assertEqual(x("SELECT count(*) FROM ops.match_watch WHERE match_id = ANY(%s)", (matches,)).fetchone()[0], 0)
        self.assertEqual(
            x("""SELECT count(*) FROM core.provider_ids WHERE (entity_type='match' AND entity_id = ANY(%s))
                 OR (entity_type='competition' AND entity_id=%s)""", (matches, comp)).fetchone()[0], 0)
        self.assertEqual(x("SELECT count(*) FROM ops.fetch_jobs WHERE (entity_type='match' AND entity_id = ANY(%s)) OR competition_season_id = ANY(%s)"
                           " OR (entity_type='competition' AND entity_id=%s)", (matches, editions, comp)).fetchone()[0], 0)
        # The kept league is whole, and the teams stay (they may play elsewhere).
        self.assertEqual(x("SELECT count(*) FROM core.matches").fetchone()[0], kept)
        self.assertEqual(x("SELECT count(*) FROM ops.family_state").fetchone()[0], kept_stats)
        self.assertTrue(self.mid("m_aaaaaa"))
        self.assertEqual(x("SELECT count(*) FROM core.teams WHERE id IN (SELECT entity_id FROM core.provider_ids WHERE provider_key IN ('t_aaaaaa','t_bbbbbb'))").fetchone()[0], 2)
        self.assertEqual(scope.purge(collect, calc), {})
        self.worker.calculate()
        self.at(start)
        self.drain()
        self.assertEqual(x("SELECT count(*) FROM core.provider_ids WHERE provider_key IN ('l_2ApGa4','m_jjjjjj','m_kkkkkk','m_llllll')").fetchone()[0], 0)

    def test_backfill_reads_its_leagues_before_any_catalogue(self):
        # A fresh base (first deploy, 2026-11-09): the weekly catalogue waits behind live
        # work, and a past edition is unknown until the league's profile lists it.
        # PitchAPI's league profile names only the current season; the catalogue lists them all.
        self.api.routes["/leagues/l_aaaaaa"] = dict(LIGUE1, season="2025/2026")
        self.api.routes["/leagues"] = {"leagues": [dict(LIGUE1, seasons=["2024/2025", "2025/2026"]), dict(LIGUE1, id="l_bbbbbb", seasons=["2024/2025"])]}
        backfill = Worker(self.worker.store, self.worker.client, lanes=("backfill",), clock=lambda: self.now, cohort_delay=0,
                          backfill={"first_season": 2024, "last_season": 2024, "competitions": ["l_aaaaaa"]})
        self.assertEqual(planner.plan_backfill(self.db, self.now, first_season=2024, last_season=2024, competitions=["l_aaaaaa"]), {})
        backfill.backfill_references()
        self.assertEqual(
            planner.plan_backfill(self.db, self.now, first_season=2024, last_season=2024, competitions=["l_aaaaaa"]), {"league_matches": 1}
        )
        # Only the named league is written from the catalogue.
        self.assertEqual(self.db.execute("SELECT count(*) FROM core.provider_ids WHERE provider_key = 'l_bbbbbb'").fetchone()[0], 0)

    def test_backfill_run_until_idle_collects_calendar_then_details(self):
        # The first import test (2026-11-09): the backfill stopped after the calendar, before
        # the planner's next round could plan the finished matches' families.
        start = self.now
        old = [match(f"m_hist0{i}", start - timedelta(days=300 + i), "finished", (i % 3, 1), season="2024/2025") for i in range(1, 3)]
        self.api.routes["/leagues"] = {"leagues": [dict(LIGUE1, seasons=["2024/2025"])]}
        self.api.routes["/leagues/l_aaaaaa/matches"] = {"league": {"id": "l_aaaaaa", "name": "Ligue 1"}, "matches": old}
        for item in old:
            self.api.routes["/matches/" + item["id"]] = item
            self.api.routes.update({path.replace("m_aaaaaa", item["id"]): body for path, body in details("m_aaaaaa").items()})
        backfill = Worker(self.worker.store, self.worker.client, lanes=("backfill",), clock=lambda: self.now, cohort_delay=0,
                          backfill={"first_season": 2024, "last_season": 2024, "competitions": ["l_aaaaaa"]})
        done = backfill.run(until_idle=True, idle_sleep=0)
        self.assertEqual(done, 1 + 2 * 13)  # the calendar, then 13 families of each finished match
        self.assertEqual(planner.plan_backfill(self.db, start, first_season=2024, last_season=2024, competitions=["l_aaaaaa"]), {})

    def test_backfill_collects_history_without_watches(self):
        start = self.now
        old = [match(f"m_hist0{i}", start - timedelta(days=300 + i), "finished", (i % 3, 1), season="2024/2025") for i in range(1, 4)]
        self.api.routes["/leagues"] = {"leagues": [dict(LIGUE1, seasons=["2024/2025"])]}
        self.api.routes["/leagues/l_aaaaaa/matches"] = {"league": {"id": "l_aaaaaa", "name": "Ligue 1"}, "matches": old}
        for item in old:
            self.api.routes["/matches/" + item["id"]] = item
            self.api.routes.update({path.replace("m_aaaaaa", item["id"]): body for path, body in details("m_aaaaaa").items()})
        # The catalogue first (reference lane), then the backfill task alone.
        self.worker.lanes = ("reference",)
        planner.plan(self.db, start)
        self.drain()
        backfill = Worker(self.worker.store, self.worker.client, lanes=("backfill",), clock=lambda: self.now, cohort_delay=0,
                          backfill={"first_season": 2024, "last_season": 2024})
        self.assertEqual(planner.plan_backfill(self.db, start, first_season=2024, last_season=2024), {"league_matches": 1})
        while backfill.step():
            pass
        counts = planner.plan_backfill(self.db, start, first_season=2024, last_season=2024)
        self.assertEqual(sum(counts.values()), 3 * 13)
        while backfill.step():
            pass
        self.assertEqual(planner.plan_backfill(self.db, start, first_season=2024, last_season=2024), {})
        # History is complete, and no watch, correction or live detail job was created.
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.match_watch").fetchone()[0], 0)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM ops.fetch_jobs WHERE lane <> 'backfill' AND entity_type = 'match'").fetchone()[0], 0
        )
        progress = self.db.execute(
            "SELECT family::text, expected, done + empty FROM ops.collection_progress WHERE family <> 'league_matches'"
        ).fetchall()
        self.assertEqual(len(progress), 13)
        self.assertTrue(all(expected == covered == 3 for _, expected, covered in progress), progress)

    def test_backfill_planner_adds_nothing_while_its_lane_is_full(self):
        # 10 November 2026: every round added 2,000 jobs whatever the lane already held,
        # 949,000 were queued at once, and each round then read all the matches for nothing.
        start = self.now
        old = [match(f"m_hist0{i}", start - timedelta(days=300 + i), "finished", (1, 0), season="2024/2025") for i in range(1, 4)]
        self.api.routes["/leagues"] = {"leagues": [dict(LIGUE1, seasons=["2024/2025"])]}
        self.api.routes["/leagues/l_aaaaaa/matches"] = {"league": {"id": "l_aaaaaa", "name": "Ligue 1"}, "matches": old}
        for item in old:
            self.api.routes["/matches/" + item["id"]] = item
            self.api.routes.update({path.replace("m_aaaaaa", item["id"]): body for path, body in details("m_aaaaaa").items()})
        scope = {"first_season": 2024, "last_season": 2024, "competitions": ["l_aaaaaa"]}
        backfill = Worker(self.worker.store, self.worker.client, lanes=("backfill",), clock=lambda: self.now, cohort_delay=0, backfill=scope)
        backfill.backfill_references()
        self.assertEqual(planner.plan_backfill(self.db, start, **scope, limit=13), {"league_matches": 1})
        self.assertEqual(backfill.step(), 1)  # the season calendar: 3 finished matches, 39 families to fetch
        pending = lambda: self.db.execute("SELECT count(*) FROM ops.fetch_jobs WHERE lane='backfill' AND state='pending'").fetchone()[0]
        self.assertEqual(sum(planner.plan_backfill(self.db, start, **scope, limit=13).values()), 13)
        self.assertEqual(planner.plan_backfill(self.db, start, **scope, limit=13), {})
        self.assertEqual(pending(), 13)
        # One job done: the lane is below a batch again and takes the next one.
        self.assertEqual(backfill.step(), 1)
        self.assertEqual(sum(planner.plan_backfill(self.db, start, **scope, limit=13).values()), 13)
        self.assertEqual(pending(), 25)
        # Nothing is lost: the whole history is collected in the end.
        self.assertEqual(backfill.run(until_idle=True, idle_sleep=0), 38)
        self.assertEqual(pending(), 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM ops.family_state WHERE status IN ('ok', 'unavailable')").fetchone()[0], 39)

    def test_queue_lookups_read_a_few_rows_of_a_long_queue(self):
        # 10 November 2026, 949,000 jobs waiting in the backfill lane: each claim read and
        # sorted them all (0.4 s), each "fetched recently?" lookup read the whole table (0.7 s).
        self.worker.lanes = ("reference",)
        planner.plan(self.db, self.now)
        self.drain()
        families = list(DETAIL_FAMILIES)
        self.db.execute(
            """INSERT INTO ops.fetch_jobs(lane, family, entity_type, entity_id, run_after, state)
               SELECT 'backfill', f::ops.fetch_family, 'match', 100000 + m, %s, 'pending'
               FROM generate_series(1, 2000) m, unnest(%s::text[]) AS f""",
            (self.now - timedelta(days=1), families),
        )
        self.db.execute("ANALYZE ops.fetch_jobs")
        queued = 2000 * len(families)
        day = self.now.date() + timedelta(days=30)
        since = self.now - timedelta(days=7)

        def rows_read(action):
            # Rows of ops.fetch_jobs read by `action`, as PostgreSQL counts them in a transaction.
            counted = "SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_xact_user_tables WHERE schemaname='ops' AND relname='fetch_jobs'"
            with self.db.transaction():
                before = (self.db.execute(counted).fetchone() or (0,))[0]
                result = action()
                return result, self.db.execute(counted).fetchone()[0] - before

        job, read = rows_read(lambda: claim(self.db, "backfill", now=self.now))
        self.assertEqual((job["lane"], job["entity_id"]), ("backfill", 100001))
        leased = job["family"]
        self.assertLess(read, 20, f"a claim read {read} of {queued} queued jobs")
        # A claim of another lane does not walk through the backfill's jobs either.
        score = enqueue(self.db, "score", "calendar", target_date=day, run_after=self.now, priority=10)
        job, read = rows_read(lambda: claim(self.db, "score", now=self.now))
        self.assertEqual(job["lane"], "score")
        self.assertLess(read, 20, f"a claim read {read} of {queued} queued jobs")

        # "Fetched recently?": an active job, or one done since `since`, on that target only.
        for expected, family, target in (
            (True, "calendar", {"target_date": day}),  # queued just above
            (False, "calendar", {"target_date": day + timedelta(days=1)}),
            (True, "league", {"global_key": "catalogue"}),  # done by the reference lane
            (True, leased, {"entity_type": "match", "entity_id": 100001}),  # leased by the claim above
            (True, "shots", {"entity_type": "match", "entity_id": 100002}),  # pending
            (False, "shots", {"entity_type": "match", "entity_id": 99}),
        ):
            got, read = rows_read(lambda: planner._recent(self.db, family, since, **target))
            self.assertEqual(got, expected, (family, target))
            self.assertLess(read, 20, f"{family} {target} read {read} of {queued} queued jobs")
        # A job done before `since` no longer counts.
        self.assertFalse(planner._recent(self.db, "league", self.now + timedelta(hours=1), global_key="catalogue"))

        # A failed job is given a new try on its own target, found the same way.
        self.db.execute("UPDATE ops.fetch_jobs SET state='failed', lease_until=NULL, lease_token=NULL WHERE id=%s", (score,))
        revived, read = rows_read(lambda: enqueue_or_revive(self.db, "score", "calendar", target_date=day, run_after=self.now))
        self.assertEqual(revived, score)
        self.assertLess(read, 20, f"a revive read {read} of {queued} queued jobs")
        self.assertEqual(self.db.execute("SELECT state::text FROM ops.fetch_jobs WHERE id=%s", (score,)).fetchone()[0], "pending")

    def test_bad_match_does_not_block_the_day_and_jobs_are_pruned(self):
        start = self.now
        kick = start + timedelta(hours=6)
        self.calendar(
            match("m_gggggg", kick, "not_started"),
            match("m_kkkkkk", kick, "not_started", home=AWAY, away=HOME),
        )
        self.at(start)
        self.drain()
        # G already has after-match facts, K only a forecast lineup.
        self.db.execute(
            "INSERT INTO ops.family_state(match_id, family, status) VALUES (%s, 'shots', 'ok'), (%s, 'lineups', 'ok')",
            (self.mid("m_gggggg"), self.mid("m_kkkkkk")),
        )
        # The provider moves G and K to another edition; H of that edition must still be
        # saved, K moves with it (its forecast is dropped), G is refused visibly.
        self.calendar(
            match("m_gggggg", kick, "not_started", season="2024/2025"),
            match("m_hhhhhh", kick, "not_started", season="2024/2025"),
            match("m_kkkkkk", kick, "not_started", season="2024/2025", home=AWAY, away=HOME),
        )
        self.at(start + timedelta(days=1))
        self.drain()
        self.assertEqual(self.watch("m_hhhhhh")[0], "scheduled")
        labels = dict(
            self.db.execute(
                "SELECT p.provider_key, cs.native_label FROM core.matches m JOIN core.competition_seasons cs ON cs.id = m.competition_season_id JOIN core.provider_ids p ON p.entity_type='match' AND p.entity_id=m.id"
            ).fetchall()
        )
        self.assertEqual(labels, {"m_gggggg": "2025/2026", "m_hhhhhh": "2024/2025", "m_kkkkkk": "2024/2025"})
        self.assertIsNone(
            self.db.execute("SELECT 1 FROM ops.family_state WHERE match_id=%s AND family='lineups'", (self.mid("m_kkkkkk"),)).fetchone()
        )
        self.assertEqual(
            self.db.execute("SELECT error_code FROM ops.parse_failures WHERE family='calendar'").fetchall(),
            [("MATCH_SEASON_CHANGED",)],
        )
        done = self.db.execute("SELECT count(*) FROM ops.fetch_jobs WHERE state='done'").fetchone()[0]
        self.assertGreater(done, 0)
        self.assertGreaterEqual(self.at(start + timedelta(days=16))["pruned"], done)

    def test_W11_daily_once_advisory_lock_skips_when_held_and_releases_after_pass(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        with connect_local(DSN) as holder:
            got = holder.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                (worker_mod.DAILY_LOCK_NAME,),
            ).fetchone()[0]
            self.assertTrue(got)
            daily_calls = []
            with patch.object(self.worker, "daily", side_effect=lambda **kw: daily_calls.append(True)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    outcome = worker_mod.run_daily_once(self.worker)
            self.assertEqual(outcome, "skipped_locked")
            self.assertEqual(daily_calls, [], "must not run daily() while advisory lock is held")
            self.assertIn("skipped=locked", out.getvalue())

        # Once holder disconnects, advisory lock is released and run_daily_once executes cleanly + unlocks.
        ran, published = [], []
        with patch.object(self.worker, "daily", side_effect=lambda **kw: ran.append(True)), \
             patch.object(self.worker, "publish", side_effect=lambda **kw: published.append(kw)):
            outcome = worker_mod.run_daily_once(self.worker)
        self.assertEqual(outcome, "ok")
        self.assertEqual(ran, [True])
        self.assertEqual(published, [{"force": True}])
        # Another session can immediately acquire the lock (proving unlock ran in finally).
        with connect_local(DSN) as check:
            self.assertTrue(
                check.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                    (worker_mod.DAILY_LOCK_NAME,),
                ).fetchone()[0]
            )

    def test_W11_daily_work_due_respects_daily_steps_backoff_and_ignores_probable_only(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        now = self.now.replace(hour=12, minute=0, second=0, microsecond=0)
        # Fresh DB: once-per-day steps have never run, so daily_work_due reports them.
        reasons = worker_mod.daily_work_due(self.db, self.db, now, check_sources=False)
        self.assertIn("scope", reasons)

        # Mark all once-per-day steps + award due as succeeded today; leave probable lineups untouched (stale).
        for step in (*worker_mod.DAILY_ONCE_STEPS, "award due"):
            self.db.execute(
                """INSERT INTO ops.daily_steps(step, last_success_on, last_success_at, retry_at)
                   VALUES (%s, %s, %s, NULL)
                   ON CONFLICT (step) DO UPDATE SET last_success_on=EXCLUDED.last_success_on,
                     last_success_at=EXCLUDED.last_success_at, retry_at=NULL""",
                (step, now.date(), now),
            )
        # With probable lineups never run, daily_work_due MUST still be empty (probable stays in WorkerTask).
        self.assertEqual(worker_mod.daily_work_due(self.db, self.db, now, check_sources=False), [])

        # A failing once-per-day step in retry_at backoff must NOT trigger a launch storm.
        self.db.execute(
            "UPDATE ops.daily_steps SET last_success_on=NULL, last_success_at=NULL, retry_at=%s WHERE step='analyze'",
            (now + timedelta(minutes=45),),
        )
        self.assertEqual(worker_mod.daily_work_due(self.db, self.db, now, check_sources=False), [])
        # Once retry_at has elapsed, analyze becomes due again.
        self.assertIn("analyze", worker_mod.daily_work_due(self.db, self.db, now + timedelta(minutes=50), check_sources=False))

        # Award due retry backoff: if every award.due() season is in retry backoff, do not spin-launch.
        self.db.execute("UPDATE ops.daily_steps SET last_success_on=%s, retry_at=NULL WHERE step='analyze'", (now.date(),))
        self.db.execute("UPDATE ops.daily_steps SET last_success_on=NULL, retry_at=NULL WHERE step='award due'")
        self.db.execute(
            """INSERT INTO ops.daily_steps(step, retry_at) VALUES ('award 2025', %s)
               ON CONFLICT (step) DO UPDATE SET retry_at=EXCLUDED.retry_at""",
            (now + timedelta(minutes=30),),
        )
        with patch("vega.award.due", return_value=[2025]):
            self.assertEqual(worker_mod.daily_work_due(self.db, self.db, now, check_sources=False), [])
            self.assertIn("award due", worker_mod.daily_work_due(self.db, self.db, now + timedelta(minutes=35), check_sources=False))

    def test_W11_daily_work_due_detects_time_driven_round_closure_and_respects_backoff(self):
        from vega import rounds, worker as worker_mod

        kickoff = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
        # Match end = 20:00 UTC; 6h grace expires at 2026-11-21 02:00 UTC.
        ranked_at = kickoff + timedelta(hours=3)
        before_grace = kickoff + timedelta(hours=5)   # 23:00 UTC: open
        after_grace = kickoff + timedelta(hours=8, minutes=1)  # 02:01 UTC next day: eligible to close!

        # Seed minimal league + season + round + finished match + published player ranking.
        self.db.execute("INSERT INTO core.seasons(id, label) VALUES (2026, '2026/2027') ON CONFLICT DO NOTHING")
        comp_id = self.db.execute(
            "INSERT INTO core.competitions(name, kind) VALUES ('W11 Test League', 'league') RETURNING id"
        ).fetchone()[0]
        ed_id = self.db.execute(
            "INSERT INTO core.competition_seasons(competition_id, season_id, native_label) VALUES (%s, 2026, '2026/2027') RETURNING id",
            (comp_id,),
        ).fetchone()[0]
        t1 = self.db.execute("INSERT INTO core.teams(name) VALUES ('W11 Home') RETURNING id").fetchone()[0]
        t2 = self.db.execute("INSERT INTO core.teams(name) VALUES ('W11 Away') RETURNING id").fetchone()[0]
        round_id = self.db.execute(
            "INSERT INTO core.rounds(competition_season_id, name, stage) VALUES (%s, 'J1', 'regular') RETURNING id",
            (ed_id,),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO core.matches(competition_season_id, season_id, round_id, home_team_id, away_team_id,
                                        match_date, kickoff_at, status, home_score, away_score, source)
               VALUES (%s, 2026, %s, %s, %s, %s, %s, 'finished', 2, 1, 'pitchapi')""",
            (ed_id, round_id, t1, t2, kickoff.date(), kickoff),
        )
        run_id = self.db.execute(
            """INSERT INTO agg.power_runs(kind, season_id, method_version, status, started_at, finished_at)
               VALUES ('players', 2026, 'v9.1', 'published', %s, %s) RETURNING id""",
            (ranked_at, ranked_at),
        ).fetchone()[0]
        self.db.execute(
            """INSERT INTO agg.league_levels(competition_id, entry_level, level, teams, links, linked, run_id)
               VALUES (%s, 1500, 1500, 2, 1, true, %s)""",
            (comp_id, run_id),
        )

        # Open the round at before_grace (before 6h grace period expires).
        closed_early = rounds.refresh(self.db, 2026, before_grace)
        self.assertEqual(closed_early, set())

        # Mark all once-per-day steps + award due succeeded on BOTH days so ONLY rounds can be due;
        # patch out unrelated due_seasons/elo/actions/usuals/stale_rankings so we isolate time-driven rounds.
        from unittest.mock import patch

        def mark_daily_done(at):
            for step in (*worker_mod.DAILY_ONCE_STEPS, "award due"):
                self.db.execute(
                    """INSERT INTO ops.daily_steps(step, last_success_on, last_success_at, retry_at)
                       VALUES (%s, %s, %s, NULL)
                       ON CONFLICT (step) DO UPDATE SET last_success_on=EXCLUDED.last_success_on,
                         last_success_at=EXCLUDED.last_success_at, retry_at=NULL""",
                    (step, at.date(), at),
                )

        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.stale_rankings", return_value=[]):
            # 1. Before grace period: round is open & unchanged -> NOT due (no false launch).
            mark_daily_done(before_grace)
            self.assertEqual(worker_mod.daily_work_due(self.db, self.db, before_grace, check_sources=False), [])

            # 2. Purely elapsed time past 6h grace (zero DB mutations!) -> rounds becomes due!
            mark_daily_done(after_grace)
            self.assertEqual(worker_mod.daily_work_due(self.db, self.db, after_grace, check_sources=False), ["rounds"])

            # 3. Persisted retry_at backoff on "rounds 2026" suppresses spin-launches until expiry.
            self.db.execute(
                """INSERT INTO ops.daily_steps(step, retry_at) VALUES ('rounds 2026', %s)
                   ON CONFLICT (step) DO UPDATE SET retry_at=EXCLUDED.retry_at""",
                (after_grace + timedelta(minutes=30),),
            )
            self.assertEqual(worker_mod.daily_work_due(self.db, self.db, after_grace, check_sources=False), [])
            self.assertEqual(
                worker_mod.daily_work_due(self.db, self.db, after_grace + timedelta(minutes=35), check_sources=False),
                ["rounds"],
            )

            # 4. Once rounds.refresh() closes the round, daily_work_due returns [] again (no spin).
            self.db.execute("DELETE FROM ops.daily_steps WHERE step = 'rounds 2026'")
            closed_after = rounds.refresh(self.db, 2026, after_grace)
            self.assertEqual(closed_after, {ed_id})
            self.assertEqual(
                worker_mod.daily_work_due(self.db, self.db, after_grace + timedelta(minutes=5), check_sources=False),
                [],
            )


class W11WorkerDispatchTest(unittest.TestCase):
    """Unit tests for W11 (#167 / VI-107): --side-work once/ecs/media/off, EcsDailyDispatcher, GC & CLI."""

    def test_W11_daily_work_due_matches_stale_rankings_slice_window(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        backed_off = [2000 + i for i in range(worker_mod.STALE_RANKINGS)]
        extra_unblocked = 2000 + worker_mod.STALE_RANKINGS
        rows = [(step, now.date(), now, None) for step in (*worker_mod.DAILY_ONCE_STEPS, "award due")]
        rows += [(f"ranking {s}", None, None, now + timedelta(minutes=30)) for s in backed_off]

        class FakeConn:
            def execute(self, sql, params=None):
                if "ops.daily_steps" in str(sql):
                    return types.SimpleNamespace(fetchall=lambda: list(rows))
                return types.SimpleNamespace(fetchall=lambda: [])

        conn = FakeConn()
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.stale_rankings", return_value=[*backed_off, extra_unblocked]):
            # First STALE_RANKINGS seasons are all in backoff; season #21 outside Worker.daily()'s slice must NOT spin-launch.
            self.assertEqual(worker_mod.daily_work_due(conn, conn, now, check_sources=False), [])
            # Once the first STALE_RANKINGS window's backoff expires, stale_rankings becomes due.
            self.assertIn(
                "stale_rankings",
                worker_mod.daily_work_due(conn, conn, now + timedelta(minutes=35), check_sources=False),
            )

    def test_W11_cli_modes_and_env_validation(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        # Invalid combinations fail fast with parser error (SystemExit 2).
        for argv in (
            ["--side-work", "once", "--calc-work", "process"],
            ["--side-work", "once", "--calc-work", "only"],
            ["--side-work", "once", "--transfermarkt", "process"],
            ["--side-work", "once", "--lanes", "backfill"],
            ["--side-work", "once", "--until-idle"],
            ["--side-work", "ecs", "--lanes", "backfill"],
            ["--side-work", "ecs", "--until-idle"],
            ["--side-work", "ecs", "--calc-work", "only"],
            ["--side-work", "media", "--lanes", "backfill"],
            ["--side-work", "media", "--until-idle"],
            ["--side-work", "media", "--calc-work", "process"],
            ["--side-work", "media", "--calc-work", "only"],
            ["--side-work", "media", "--transfermarkt", "process"],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                worker_mod.main(argv)

        # --side-work ecs fails fast with exit 2 when required VEGA_DAILY_* env vars are absent.
        env = {"V2_DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/vega_v2", "PITCHAPI_API_KEY": "pk_test_synthetic"}
        err = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
            rc = worker_mod.main(["--side-work", "ecs"])
        self.assertEqual(rc, 2)
        self.assertIn("VEGA_DAILY_CLUSTER", err.getvalue())

    def test_W11_side_work_once_needs_no_pitchapi_key_and_skips_calc_conn_when_locked(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        opened = []

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                class Cur:
                    def fetchone(self_inner):
                        if "pg_try_advisory_lock" in str(sql):
                            return (False,)
                        return (None,)

                    def fetchall(self_inner):
                        return []

                    def __iter__(self_inner):
                        return iter(())

                return Cur()

            def close(self):
                self.closed = True

        env = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
        }
        with patch.dict(os.environ, env, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: (opened.append(d), FakeConn())[1]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = worker_mod.main(["--side-work", "once", "--calc-work", "off"])
        self.assertEqual(rc, 0)
        self.assertEqual(opened, [env["V2_DATABASE_URL"]], "locked --side-work once must not open calc_conn")
        self.assertIn("skipped=locked", out.getvalue())

    def test_W11_ecs_dispatcher_dedup_launch_backoff_and_metrics(self):
        from vega import worker as worker_mod

        now_mono = [1000.0]
        now_utc = [datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)]
        version = [10]
        due = [["due_seasons"]]

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                return types.SimpleNamespace(fetchone=lambda: (version[0],))

        fake_worker = types.SimpleNamespace(
            conn=FakeConn(),
            calc_conn=FakeConn(),
            clock=lambda: now_utc[0],
            source_get=object(),
        )

        class FakeEcs:
            def __init__(self):
                self.list_calls = []
                self.run_calls = []
                self.active_by_status = {"RUNNING": [], "PENDING": []}
                self.run_response = {"tasks": [{"taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/abc"}], "failures": []}
                self.raise_on_run = None

            def list_tasks(self, **kw):
                self.list_calls.append(kw)
                return {"taskArns": list(self.active_by_status.get(kw["desiredStatus"], []))}

            def run_task(self, **kw):
                self.run_calls.append(kw)
                if self.raise_on_run:
                    raise self.raise_on_run
                return self.run_response

        ecs = FakeEcs()
        disp = worker_mod.EcsDailyDispatcher(
            cluster="vega-v2",
            task_definition="arn:aws:ecs:us-east-2:361769570630:task-definition/vega-v2-daily:7",
            subnets=("subnet-1", "subnet-2"),
            security_groups=("sg-1",),
            daily_every=300,
            idle_max=600,
            backoff=(60, 240),
            clock=lambda: now_mono[0],
            ecs_client=ecs,
            due_check=lambda c, cc, t, check_sources=True: list(due[0]),
        )
        self.assertEqual(disp.family, "vega-v2-daily")

        # 1. Active task (desiredStatus="RUNNING" covers PROVISIONING/PENDING/ACTIVATING/RUNNING in ECS) deduplicates in 1 call.
        ecs.active_by_status["RUNNING"] = ["arn:aws:ecs:us-east-2:123:task/vega-v2/existing"]
        self.assertEqual(disp.tick(fake_worker), "already_running")
        self.assertEqual(ecs.run_calls, [])
        self.assertEqual(ecs.list_calls, [{"cluster": "vega-v2", "family": "vega-v2-daily", "desiredStatus": "RUNNING"}])

        # 2. Idle when nothing is due -> never calls ECS.
        now_mono[0] += 300
        version[0] += 1
        due[0] = []
        ecs.list_calls.clear()
        self.assertEqual(disp.tick(fake_worker), "idle")
        self.assertEqual(ecs.list_calls, [])

        # 3. Idle throttling (#165): unchanged version & day skips check at 300s, runs at 600s with single RUNNING list_tasks call.
        due[0] = ["due_seasons"]
        ecs.active_by_status["RUNNING"] = []
        now_mono[0] += 300
        self.assertEqual(disp.tick(fake_worker), "throttled")
        now_mono[0] += 300
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(disp.tick(fake_worker), "launched")
        self.assertEqual(ecs.list_calls, [{"cluster": "vega-v2", "family": "vega-v2-daily", "desiredStatus": "RUNNING"}])
        self.assertEqual(len(ecs.run_calls), 1)
        req = ecs.run_calls[0]
        self.assertEqual(req["cluster"], "vega-v2")
        self.assertEqual(req["taskDefinition"], "arn:aws:ecs:us-east-2:361769570630:task-definition/vega-v2-daily:7")
        self.assertEqual(req["launchType"], "FARGATE")
        self.assertEqual(req["count"], 1)
        self.assertEqual(req["startedBy"], "vega-daily")
        self.assertEqual(
            req["networkConfiguration"]["awsvpcConfiguration"],
            {"subnets": ["subnet-1", "subnet-2"], "securityGroups": ["sg-1"], "assignPublicIp": "ENABLED"},
        )
        self.assertIn("outcome=launched", out.getvalue())

        # 5. ECS failures list triggers exact exponential backoff (60s -> 120s -> 240s) without raising.
        ecs.run_response = {"tasks": [], "failures": [{"reason": "CAPACITY"}]}
        now_mono[0] += 300
        version[0] += 1
        self.assertEqual(disp.tick(fake_worker), "error")
        now_mono[0] += 59
        self.assertEqual(disp.tick(fake_worker), "backoff")
        now_mono[0] += 1  # exactly 60s elapsed -> retries on schedule (does not wait 300s)
        ecs.raise_on_run = RuntimeError("transient boto error")
        self.assertEqual(disp.tick(fake_worker), "error")
        now_mono[0] += 119
        self.assertEqual(disp.tick(fake_worker), "backoff")
        now_mono[0] += 1  # exactly 120s elapsed -> retries and resets backoff once healthy
        ecs.raise_on_run = None
        ecs.run_response = {"tasks": [{"taskArn": "arn:aws:ecs:us-east-2:123:task/vega-v2/recovered"}], "failures": []}
        self.assertEqual(disp.tick(fake_worker), "launched")

    def test_W11_daily_calls_gc_collect_between_seasons(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        class DummyCur:
            def fetchall(self):
                return []

            def fetchone(self):
                return (0,)

            def __iter__(self):
                return iter(())

        class DummyConn:
            closed = False

            def execute(self, sql, params=None):
                return DummyCur()

        client = PitchClient("pk_test_synthetic", interval=0, retries=0, transport=lambda *a: (200, {}, b"{}"), sleep=lambda _: None)
        w = Worker(Store(DummyConn()), client, clock=lambda: datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc), source_get=None)
        w._scoped = w._archive_twins = w._analyzed = w._fetch_log_purged = w._archives = w._lineups = w._award = datetime(2026, 12, 1).date()
        w._probable = datetime(2026, 12, 1, 11, 59, tzinfo=timezone.utc)
        gc_calls = []
        with patch.object(worker_mod, "due_seasons", return_value=[2025, 2024]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.refresh_elo"), \
             patch("vega.power.stale_rankings", return_value=[2023]), \
             patch("vega.power.refresh_players", return_value=10), \
             patch("vega.models.refresh_daily"), \
             patch("vega.inplay.refresh"), \
             patch("vega.returns.refresh"), \
             patch.object(worker_mod.gc, "collect", side_effect=lambda: gc_calls.append(True)):
            w.daily()
        self.assertGreaterEqual(len(gc_calls), 3, "gc.collect must run after each due and stale season")

    def test_W11_worker_run_ecs_mode_runs_probable_and_dispatcher_and_off_mode_skips_daily(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        class DummyCur:
            def fetchall(self):
                return []

            def fetchone(self):
                return (0,)

            def __iter__(self):
                return iter(())

        class DummyConn:
            closed = False

            def execute(self, sql, params=None):
                return DummyCur()

        client = PitchClient("pk_test_synthetic", interval=0, retries=0, transport=lambda *a: (200, {}, b"{}"), sleep=lambda _: None)

        # Case 1: daily_dispatcher set (--side-work ecs) -> ticks media_process + probable_lineups + dispatcher.tick,
        # NEVER runs daily() or synchronous mirror() on the collector thread (W11-11).
        events = []
        w = Worker(Store(DummyConn()), client, clock=lambda: datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc), source_get=None)
        w.daily_dispatcher = types.SimpleNamespace(tick=lambda wk: events.append("dispatch"))
        w.media_process = types.SimpleNamespace(tick=lambda: events.append("media_proc"))
        loops = [0]

        def stop_after_one():
            loops[0] += 1
            return loops[0] > 1

        with patch.object(worker_mod.planner, "plan"), \
             patch.object(w, "lineup_forecasts"), \
             patch.object(w, "match_grades"), \
             patch.object(w, "probable_lineups", side_effect=lambda: events.append("probable")), \
             patch.object(w, "daily", side_effect=lambda **kw: events.append("daily")), \
             patch.object(w, "mirror", side_effect=lambda: events.append("mirror")), \
             patch.object(w, "publish"), \
             patch.object(w, "step", return_value=0), \
             patch.object(w, "calculate"):
            w.run(stop=stop_after_one, idle_sleep=0)
        self.assertEqual(events, ["media_proc", "probable", "dispatch"])
        self.assertNotIn("mirror", events, "collector thread must never run synchronous mirror() in --side-work ecs mode")

        # Case 2: side_enabled=False (--side-work off) -> never calls daily().
        events.clear()
        w2 = Worker(Store(DummyConn()), client, clock=lambda: datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc), source_get=None)
        w2.side_enabled = False
        loops2 = [0]

        def stop_after_one_2():
            loops2[0] += 1
            return loops2[0] > 1

        with patch.object(worker_mod.planner, "plan"), \
             patch.object(w2, "lineup_forecasts"), \
             patch.object(w2, "match_grades"), \
             patch.object(w2, "daily", side_effect=lambda **kw: events.append("daily")), \
             patch.object(w2, "mirror"), \
             patch.object(w2, "publish"), \
             patch.object(w2, "step", return_value=0), \
             patch.object(w2, "calculate"):
            w2.run(stop=stop_after_one_2, idle_sleep=0)
        self.assertEqual(events, [])

    def test_W11_side_work_ecs_offloads_media_to_child_process_and_media_mode_loop(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        class FakeCur:
            def fetchone(self):
                return (0,)

            def fetchall(self):
                return []

            def __iter__(self):
                return iter(())

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                return FakeCur()

            def close(self):
                self.closed = True

        # 1. --side-work ecs with V2_MEDIA_BUCKET spawns a dedicated SideProcess running --side-work media
        #    and does NOT attach worker.media_io on the collector process.
        spawned = []
        captured_workers = []

        class FakeSideProcess:
            def __init__(self, command, **kw):
                self.command = list(command)
                self.kw = kw
                self.process = None
                spawned.append((self.command, self.kw))

            def tick(self):
                pass

        env_ecs = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
            "PITCHAPI_API_KEY": "pk_test_synthetic",
            "V2_MEDIA_BUCKET": "vega-v2-media-test",
            "VEGA_DAILY_CLUSTER": "vega-v2",
            "VEGA_DAILY_TASK_DEFINITION": "arn:aws:ecs:us-east-2:123:task-definition/vega-v2-daily:1",
            "VEGA_DAILY_SUBNETS": "subnet-1",
            "VEGA_DAILY_SECURITY_GROUPS": "sg-1",
        }

        def fake_run(self_w, **kw):
            captured_workers.append(self_w)
            return 0

        with patch.dict(os.environ, env_ecs, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: FakeConn()), \
             patch.object(worker_mod, "SideProcess", FakeSideProcess), \
             patch.object(worker_mod.Worker, "run", fake_run):
            rc = worker_mod.main(["--side-work", "ecs"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(spawned), 1)
        cmd, kw = spawned[0]
        self.assertEqual(kw.get("name"), "media")
        self.assertIn("--side-work", cmd)
        self.assertEqual(cmd[cmd.index("--side-work") + 1], "media")
        self.assertEqual(len(captured_workers), 1)
        self.assertIsNone(captured_workers[0].media_io, "collector must not hold media_io in --side-work ecs mode")
        self.assertIsNotNone(captured_workers[0].media_process, "collector must supervise media SideProcess")

        # 2. --side-work media requires NO PITCHAPI_API_KEY, opens ONLY collect conn (0 calc conns),
        #    sets prefer_as_oom_victim(), attaches media_io, and runs media_loop().
        opened = []
        loop_workers = []
        oom_called = []
        env_media = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
            "V2_MEDIA_BUCKET": "vega-v2-media-test",
        }
        with patch.dict(os.environ, env_media, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: (opened.append(d), FakeConn())[1]), \
             patch.object(worker_mod, "prefer_as_oom_victim", side_effect=lambda: (oom_called.append(True), True)[1]), \
             patch.object(worker_mod.media, "downloader", return_value="dl"), \
             patch.object(worker_mod.media, "s3_writer", return_value="s3"), \
             patch.object(worker_mod, "media_loop", side_effect=lambda w, **kw: loop_workers.append(w)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = worker_mod.main(["--side-work", "media"])
        self.assertEqual(rc, 0)
        self.assertEqual(opened, [env_media["V2_DATABASE_URL"]], "--side-work media must NOT open calc_conn")
        self.assertEqual(oom_called, [True])
        self.assertEqual(len(loop_workers), 1)
        self.assertEqual(loop_workers[0].media_io, ("dl", "s3"))

        # 3. media_loop schedules mirror() every media_every seconds and raises OperationalError if DB drops.
        now = [100.0]
        mirrors = []
        ticks = [0]

        def fake_stop():
            ticks[0] += 1
            return ticks[0] > 4

        fake_conn = FakeConn()
        fake_w = types.SimpleNamespace(
            conn=fake_conn,
            mirror=lambda: mirrors.append(now[0]),
        )
        worker_mod.media_loop(
            fake_w,
            stop=fake_stop,
            media_every=300,
            sleep=lambda s: now.__setitem__(0, now[0] + 150.0),
            clock=lambda: now[0],
        )
        self.assertEqual(mirrors, [100.0, 400.0])

        fake_conn.closed = True
        with self.assertRaises(psycopg.OperationalError):
            worker_mod.media_loop(fake_w, stop=lambda: False, media_every=300, sleep=lambda _: None, clock=lambda: 0.0)

    def test_TrackA_OP01_daily_once_reports_partial_error_when_any_step_fails(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        class DummyCur:
            def fetchall(self):
                return []

            def fetchone(self):
                return (True,)

            def __iter__(self):
                return iter(())

        class DummyConn:
            closed = False

            def execute(self, sql, params=None):
                return DummyCur()

        client = PitchClient("pk_test_synthetic", interval=0, retries=0, transport=lambda *a: (200, {}, b"{}"), sleep=lambda _: None)
        clock_now = [datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)]
        w = Worker(Store(DummyConn()), client, clock=lambda: clock_now[0], source_get=None)
        w._scoped = w._archive_twins = w._analyzed = w._fetch_log_purged = w._archives = w._lineups = w._award = datetime(2026, 12, 2).date()
        w._probable = datetime(2026, 12, 2, 11, 59, tzinfo=timezone.utc)

        # 1. When an individual step inside daily() fails (e.g. elo raises), run_daily_once MUST NOT emit daily_once outcome=ok!
        out = io.StringIO()
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=True), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.refresh_elo", side_effect=RuntimeError("elo boom")), \
             patch("vega.power.stale_rankings", return_value=[]), \
             patch.object(w, "publish"), \
             contextlib.redirect_stdout(out):
            outcome = worker_mod.run_daily_once(w, lock_held=True)
        logs = out.getvalue()
        self.assertEqual(outcome, "partial_error", f"step failure must not report ok; logs:\n{logs}")
        self.assertFalse(any("step=daily_once" in ln and "outcome=ok" in ln for ln in logs.splitlines()), f"must never emit daily_once outcome=ok on step failure:\n{logs}")
        self.assertTrue(any("step=daily_once" in ln and "outcome=partial_error" in ln for ln in logs.splitlines()), logs)
        self.assertIn("failed_steps=elo", logs)

        # 2. Track A #216 P2-3: Run 2 five minutes later while `elo` is still in 1h retry_at backoff ->
        #    _daily_step skips `elo` so _last_daily_errors==[], yet run_daily_once MUST still report partial_error!
        clock_now[0] = datetime(2026, 12, 2, 12, 5, tzinfo=timezone.utc)
        out2 = io.StringIO()
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=True), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.refresh_elo", side_effect=AssertionError("elo must stay skipped during backoff")), \
             patch("vega.power.stale_rankings", return_value=[]), \
             patch.object(w, "publish"), \
             contextlib.redirect_stdout(out2):
            outcome2 = worker_mod.run_daily_once(w, lock_held=True)
        logs2 = out2.getvalue()
        self.assertEqual(outcome2, "partial_error", f"active in-memory backoff must not emit ok; logs:\n{logs2}")
        self.assertFalse(any("step=daily_once" in ln and "outcome=ok" in ln for ln in logs2.splitlines()), logs2)
        self.assertIn("failed_steps=elo", logs2)

        # 3. Fresh DailyTask container hydrated from persisted ops.daily_steps retry_at (e.g. season 2026) ->
        #    MUST ALSO emit partial_error (never ok) until backoff expires and succeeds!
        class PersistedBackoffConn(DummyConn):
            def execute(self, sql, params=None):
                if "FROM ops.daily_steps" in str(sql):
                    class RowsCur(DummyCur):
                        def fetchall(self_inner):
                            return [("season 2026", None, None, datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc))]
                    return RowsCur()
                return DummyCur()

        w_fresh = Worker(Store(PersistedBackoffConn()), client, clock=lambda: clock_now[0], source_get=None)
        w_fresh._scoped = w_fresh._archive_twins = w_fresh._analyzed = w_fresh._fetch_log_purged = w_fresh._archives = w_fresh._lineups = w_fresh._award = datetime(2026, 12, 2).date()
        w_fresh._probable = datetime(2026, 12, 2, 12, 4, tzinfo=timezone.utc)
        out3 = io.StringIO()
        with patch.object(worker_mod, "due_seasons", return_value=[2026]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.stale_rankings", return_value=[]), \
             patch.object(w_fresh, "publish"), \
             contextlib.redirect_stdout(out3):
            outcome3 = worker_mod.run_daily_once(w_fresh, lock_held=True)
        logs3 = out3.getvalue()
        self.assertEqual(outcome3, "partial_error", f"persisted retry_at backoff must not emit ok; logs:\n{logs3}")
        self.assertFalse(any("step=daily_once" in ln and "outcome=ok" in ln for ln in logs3.splitlines()), logs3)
        self.assertIn("season 2026", logs3)

        # 4. Once retry_at expires (13:00) and `elo` succeeds, run_daily_once clears backoff and emits outcome=ok!
        clock_now[0] = datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)
        w._probable = datetime(2026, 12, 2, 12, 59, tzinfo=timezone.utc)
        out4 = io.StringIO()
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=True), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.refresh_elo", return_value={"matches": 1}), \
             patch("vega.power.stale_rankings", return_value=[]), \
             patch.object(w, "publish"), \
             contextlib.redirect_stdout(out4):
            outcome4 = worker_mod.run_daily_once(w, lock_held=True)
        logs4 = out4.getvalue()
        self.assertEqual(outcome4, "ok", f"clean retry recovery must emit ok; logs:\n{logs4}")
        self.assertTrue(any("step=daily_once" in ln and "outcome=ok" in ln for ln in logs4.splitlines()), logs4)

        # 5. Clockless stub worker falls back to _now() cleanly without NameError (#224).
        stub_w = types.SimpleNamespace(conn=DummyConn(), daily=lambda stop=None: None, publish=lambda force=False: None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(worker_mod.run_daily_once(stub_w, lock_held=True), "ok")

    def test_TrackA_F11_calc_work_off_never_opens_calc_conn_on_backfill_or_side_off(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        class FakeConn:
            closed = False

            def execute(self, sql, params=None):
                class Cur:
                    def fetchone(self_inner):
                        return (True,) if "pg_try_advisory_lock" in str(sql) else (None,)

                    def fetchall(self_inner):
                        return []

                    def __iter__(self_inner):
                        return iter(())

                return Cur()

            def close(self):
                self.closed = True

        env = {
            "V2_DATABASE_URL": "postgresql://vega_v2_collect:x@127.0.0.1:5432/vega_v2",
            "V2_CALC_DATABASE_URL": "postgresql://vega_v2_calc:y@127.0.0.1:5432/vega_v2",
            "PITCHAPI_API_KEY": "pk_test_synthetic",
        }
        # 1. Backfill (--lanes backfill --calc-work off): MUST open ONLY collect conn, NEVER V2_CALC_DATABASE_URL.
        opened_bf = []
        with patch.dict(os.environ, env, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: (opened_bf.append(d), FakeConn())[1]), \
             patch.object(worker_mod.Worker, "run", return_value=0):
            rc = worker_mod.main(["--lanes", "backfill", "--calc-work", "off"])
        self.assertEqual(rc, 0)
        self.assertEqual(opened_bf, [env["V2_DATABASE_URL"]], "F11: backfill --calc-work off must NOT open calc_conn")

        # 2. Collector with --side-work off --calc-work off: MUST open ONLY collect conn, NEVER V2_CALC_DATABASE_URL.
        opened_off = []
        with patch.dict(os.environ, env, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: (opened_off.append(d), FakeConn())[1]), \
             patch.object(worker_mod.Worker, "run", return_value=0):
            rc = worker_mod.main(["--lanes", "score", "--side-work", "off", "--calc-work", "off"])
        self.assertEqual(rc, 0)
        self.assertEqual(opened_off, [env["V2_DATABASE_URL"]], "F11: --side-work off --calc-work off must NOT open calc_conn")

        # 3. DailyTask (--side-work once --calc-work off --transfermarkt off) when advisory lock IS acquired:
        #    MUST still open calc_conn because daily() writes agg.* as vega_v2_calc!
        opened_daily = []
        with patch.dict(os.environ, env, clear=True), \
             patch.object(worker_mod, "connect", side_effect=lambda d: (opened_daily.append(d), FakeConn())[1]), \
             patch.object(worker_mod, "run_daily_once", return_value="ok"):
            rc = worker_mod.main(["--lanes", "score,details,reference", "--side-work", "once", "--calc-work", "off", "--transfermarkt", "off"])
        self.assertEqual(rc, 0)
        self.assertEqual(opened_daily, [env["V2_DATABASE_URL"], env["V2_CALC_DATABASE_URL"]], "unlocked DailyTask still needs calc_conn for daily() agg writes")

    def test_rounds_due_holds_open_for_unlabelled_peers_and_projections_due_catches_stale_amended_rounds(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        sat = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
        sat_late = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)
        sun_late = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)
        sun_morning = sat_late + timedelta(hours=8, minutes=1)  # 04:01 UTC Sun

        # 1. rounds_due mirrors rounds.refresh: Saturday round already open with 7 matches + 3 unlabelled Sunday peers -> NOT due!
        match_rows = [
            (42, 100 + i, 675804, "14", "finished", sat if i < 6 else sat_late, 2 * i + 1, 2 * i + 2)
            for i in range(7)
        ] + [
            (42, 201, None, None, "not_started", sun_late - timedelta(hours=2, minutes=30), 15, 16),
            (42, 202, None, None, "not_started", sun_late - timedelta(hours=2, minutes=30), 17, 18),
            (42, 203, None, None, "not_started", sun_late, 19, 20),
        ]
        known_rows = [(42, "r675804", "open", 7, 7, 0, sat_late, "14", sat, sat_late)]
        known_matches = [(42, "r675804", [100 + i for i in range(7)])]
        stale_proj_seasons = []
        daily_steps = [(step, sun_morning.date(), sun_morning, None) for step in (*worker_mod.DAILY_ONCE_STEPS, "award due")]

        class FakeConn:
            def execute(self, sql, params=None):
                s = str(sql)
                if "ops.daily_steps" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(daily_steps))
                if "SELECT DISTINCT season_id FROM core.matches" in s:
                    return types.SimpleNamespace(fetchall=lambda: [(2026,)])
                if "FROM core.matches m" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(match_rows))
                if "FROM agg.power_runs" in s:
                    return types.SimpleNamespace(fetchall=lambda: [(2026, sat_late + timedelta(hours=3))])
                if "FROM agg.league_rounds WHERE season_id" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(known_rows))
                if "FROM agg.league_round_matches" in s:
                    return types.SimpleNamespace(fetchall=lambda: list(known_matches))
                if "FROM agg.season_projections" in s:
                    return types.SimpleNamespace(fetchall=lambda: [(x,) for x in stale_proj_seasons])
                return types.SimpleNamespace(fetchall=lambda: [])

        conn = FakeConn()
        self.assertEqual(worker_mod.rounds_due(conn, sun_morning), [])

        # 2. projections_due + daily_work_due detect stale season_projections after an amended/closed round,
        #    and honor persisted retry_at backoff on `projections 2026`.
        stale_proj_seasons[:] = [2026]
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.power.stale_rankings", return_value=[]):
            self.assertEqual(worker_mod.daily_work_due(conn, conn, sun_morning, check_sources=False), ["projections"])
            daily_steps.append(("projections 2026", None, None, sun_morning + timedelta(minutes=30)))
            self.assertEqual(worker_mod.daily_work_due(conn, conn, sun_morning, check_sources=False), [])
            self.assertEqual(
                worker_mod.daily_work_due(conn, conn, sun_morning + timedelta(minutes=35), check_sources=False),
                ["projections"],
            )

    def test_daily_refreshes_stale_projections_without_duplicate_pass(self):
        from unittest.mock import patch
        from vega import worker as worker_mod

        now = datetime(2026, 12, 6, 23, 50, tzinfo=timezone.utc)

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
                return DummyCur()

            @contextlib.contextmanager
            def transaction(self):
                yield

        client = types.SimpleNamespace(wait_seconds=lambda: 0.0, cooldown_seconds=lambda: 0.0)
        w = Worker(Store(DummyConn()), client, clock=lambda: now, source_get=None)
        w._scoped = w._archive_twins = w._analyzed = w._fetch_log_purged = w._archives = w._lineups = w._award = now.date()
        w._probable = now

        # Case A: rounds.refresh returns empty (e.g. PL R14 already amended before deploy), projections_due catches 2026.
        calls_a = []
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch.object(worker_mod, "projections_due", return_value=[2026]), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.rounds.refresh", return_value=set()), \
             patch("vega.forecast.refresh", side_effect=lambda _c, s: calls_a.append(s) or (10, 5)), \
             patch("vega.power.stale_rankings", return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()):
            w.daily()
        self.assertEqual(calls_a, [2026])

        # Case B: rounds.refresh returns {42} (newly closed or amended) AND projections_due also lists 2026 -> refresh ONCE!
        calls_b = []
        with patch.object(worker_mod, "due_seasons", return_value=[]), \
             patch.object(worker_mod, "elo_due", return_value=False), \
             patch.object(worker_mod, "projections_due", return_value=[2026]), \
             patch("vega.actions.pending", return_value=[]), \
             patch("vega.lineup.usuals_due", return_value=[]), \
             patch("vega.rounds.refresh", return_value={42}), \
             patch("vega.forecast.refresh", side_effect=lambda _c, s: calls_b.append(s) or (10, 5)), \
             patch("vega.power.stale_rankings", return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()):
            w.daily()
        self.assertEqual(calls_b, [2026])


if __name__ == "__main__":
    unittest.main()
