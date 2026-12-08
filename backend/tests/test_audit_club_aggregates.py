"""Calculation audit of 16 Nov 2026 (VI-23), batches B6 (SQL law) and B10, on a real local
PostgreSQL. Written before the corrections (docs/calculs/09-audit-2026-11/FAILURE_MODES.md
§7.4 and §11). B7's proposed tests are an owner handoff, kept out of the runnable suites
(FAILURE_MODES.md §8).

Each class migrates the dedicated local agg DB, writes its own league, runs the real calculator
(and the club cohort's percentiles for B10) and reads what the API and the cohorts read. The
schemas are dropped at the end, so test_calculator.py still finds the DB empty.
"""

import json
import math
import os
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse
from template_base import fresh

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    import psycopg
except ImportError:
    psycopg = None
DSN = os.environ.get("VEGA_V2_AGG_TEST_DSN")
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _connect():
    target = urlparse(DSN)
    if target.hostname not in ("localhost", "127.0.0.1", "::1") or target.path != "/vega_v2_agg_test":
        raise RuntimeError("dedicated local agg DB required")
    from vega.store import Store

    db = fresh(DSN)
    with db.transaction():
        Store(db).season("2025/2026")
    db.execute("INSERT INTO core.countries(code) VALUES ('FRA') ON CONFLICT DO NOTHING")
    db.execute("INSERT INTO core.competitions(id,name,kind,country_code) VALUES(1,'League','league','FRA')")
    db.execute("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES(1,1,2025,'2025/2026')")
    return db


def _drop(db):
    db.execute("DROP SCHEMA IF EXISTS api,ops,agg,core CASCADE")
    db.close()


def law(a, b, n=200):
    """Independent reference of the expected-points law (FAILURE_MODES §7.4): floor 0.01,
    log-space Poisson probabilities, 200 goals a side, every outcome summed."""
    a, b = max(a, 0.01), max(b, 0.01)
    pmf = lambda l: [math.exp(-l + k * math.log(l) - math.lgamma(k + 1)) for k in range(n)]
    pa, pb = pmf(a), pmf(b)
    win = math.fsum(pa[i] * pb[j] for i in range(n) for j in range(i))
    draw = math.fsum(pa[i] * pb[i] for i in range(n))
    loss = math.fsum(pa[i] * pb[j] for i in range(n) for j in range(i + 1, n))
    return win, draw, loss, 3 * win + draw


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class ExpectedPointsLawTest(unittest.TestCase):
    """FM-B6 xPts (audit 10): the SQL law behind api.match_xpts and the calculator's xPts."""

    # (home xG, away xG): one match each, between two clubs of their own.
    PAIRS = [(6.0, 6.0), (0.0, 0.0), (1.0, 1.0), (6.0, 1.0), (8.0, 1.0), (1.8, 0.9), (-0.5, 1.0), (float("nan"), 1.0)]

    @classmethod
    def setUpClass(cls):
        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)
        x = cls.db.execute
        for i, (home, away) in enumerate(cls.PAIRS, 1):
            x("INSERT INTO core.teams(id,name) VALUES(%s,%s),(%s,%s)", (100 + 2 * i, f"H{i}", 101 + 2 * i, f"A{i}"))
            x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
                 VALUES(%s,1,2025,'pitchapi','finished',%s,%s,1,1,%s)""", (i, 100 + 2 * i, 101 + 2 * i, date(2025, 9, 1) + timedelta(days=i)))
            for team, xg in ((100 + 2 * i, home), (101 + 2 * i, away)):
                x("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg) VALUES(2025,%s,%s,'all',%s)", (i, team, xg))
        from vega.calculator import refresh_competition_season

        refresh_competition_season(cls.db, 1)

    def law_of(self, match, team):
        return self.db.execute("SELECT p_win, p_draw, p_loss, xpts FROM api.match_xpts WHERE match_id=%s AND team_id=%s", (match, team)).fetchone()

    def test_1_the_law_is_symmetric_and_complete(self):
        # 6 v 6: the baseline's ten-goal truncation gives 40.04 % against 48.38 % (audit 10).
        win, draw, loss, xpts = self.law_of(1, 102)
        self.assertAlmostEqual(win, loss, delta=1e-6)
        self.assertAlmostEqual(win + draw + loss, 1, delta=1e-6)
        self.assertAlmostEqual(xpts, 1.441786889393, delta=2e-6)
        self.assertAlmostEqual(self.law_of(1, 103)[3], xpts, delta=1e-6)

    def test_2_the_law_matches_the_reference_and_its_floor(self):
        for i, (home, away) in enumerate(self.PAIRS[:6], 1):
            # api.match_xpts uses agg.match_xpts_v3 / agg.xpts_v3 (no artificial 0.01 floor on 0.0 v 0.0).
            reference = (0.0, 1.0, 0.0, 1.0) if (home == 0.0 and away == 0.0) else law(home, away)
            got = self.law_of(i, 100 + 2 * i)
            for name, value, want in zip(("win", "draw", "loss", "xpts"), got, reference):
                self.assertAlmostEqual(value, want, delta=2e-6, msg=f"{home} v {away} {name}")
        # Monotonic in the club's own xG at 1 xG against (audit: 2.793 then 2.428).
        self.assertGreater(self.law_of(5, 110)[3], self.law_of(4, 108)[3])

    def test_3_an_impossible_xg_has_no_law(self):
        # A negative or not-a-number xG is rejected before the floor (FAILURE_MODES §7.4).
        for i in (7, 8):
            self.assertEqual(self.law_of(i, 100 + 2 * i), (None, None, None, None), self.PAIRS[i - 1])

    def test_4_the_calculator_reads_the_same_law(self):
        xpts, matches = self.db.execute("SELECT xpts, xpts_matches FROM agg.team_season_stats WHERE team_id=102").fetchone()
        self.assertEqual(matches, 1)
        self.assertAlmostEqual(xpts, 1.441786889393, delta=2e-6)
        # xpts_v3 removes the artificial 0.01 floor on (0, 0) xG so a zero-shot draw yields exactly 1.0 xPts.
        self.assertAlmostEqual(self.db.execute("SELECT xpts FROM agg.team_season_stats WHERE team_id=104").fetchone()[0], 1.0, delta=2e-6)

    def test_6_the_view_calls_the_law_once_per_row(self):
        # FAILURE_MODES §14.6 (stage 5): `(SELECT (agg.match_xpts_v3(...)).*)` must call the law once per
        # row, not once per output column. Counted in this transaction (track_functions), with the view's columns.
        with self.db.transaction():
            self.db.execute("SET LOCAL track_functions = 'pl'")
            rows = self.db.execute("SELECT * FROM api.match_xpts").fetchall()
            calls = self.db.execute(
                "SELECT pg_stat_get_xact_function_calls('agg.match_xpts_v3(smallint, integer, integer, integer, double precision, double precision)'::regprocedure)").fetchone()[0]
        self.assertEqual(len(rows), 2 * len(self.PAIRS))
        self.assertEqual(calls, len(rows), "calls of agg.match_xpts_v3 for the view's rows")
        columns = self.db.execute("""SELECT column_name, data_type FROM information_schema.columns
                                     WHERE table_schema='api' AND table_name='match_xpts' ORDER BY ordinal_position""").fetchall()
        self.assertEqual(columns, [("season_id", "smallint"), ("match_id", "integer"), ("team_id", "integer"), ("opponent_id", "integer"),
                                   ("xg", "real"), ("xg_against", "real"), ("p_win", "real"), ("p_draw", "real"), ("p_loss", "real"),
                                   ("xpts", "real")])

    def test_5_the_domain_ends_at_100_xg_a_side(self):
        # Astra/xhigh interim review (P2): 100 is computed; beyond it there is no law, without an
        # error (exp(-750) underflows, SQLSTATE 22003) and without a silent clamp.
        got = self.db.execute("SELECT (agg.xpts_v2(100, 1)).*").fetchone()
        for name, value, want in zip(("win", "draw", "loss", "xpts"), got, law(100.0, 1.0)):
            self.assertAlmostEqual(value, want, delta=2e-6, msg=f"100 v 1 {name}")
        wrong = []
        for a, b in ((100.5, 1.0), (750.0, 1.0), (1.0, 750.0), (1e300, 1.0), (1.0, 1.7976931348623157e308)):
            try:
                row = self.db.execute("SELECT (agg.xpts_v2(%s, %s)).*", (a, b)).fetchone()
            except psycopg.Error as error:
                wrong.append(f"{a} v {b}: {type(error).__name__}")
                continue
            if row != (None, None, None, None):
                wrong.append(f"{a} v {b}: {row}")
        self.assertEqual(wrong, [])

    def test_7_api_match_xpts_readable_under_vega_read_with_shots(self):
        # Migration 222: agg.match_xpts_v3 must be SECURITY DEFINER so api.match_xpts succeeds
        # under vega_read (which has no SELECT on core.shots) without SQLSTATE 42501.
        with self.db.transaction(force_rollback=True):
            self.db.execute(
                """INSERT INTO core.shots(season_id, match_id, shot_no, team_id, outcome, situation, xg, minute, minute_added)
                   VALUES (2025, 1, 1, 102, 'goal', 'regular_play', 0.40, 12, 0),
                          (2025, 1, 2, 103, 'saved', 'regular_play', 0.20, 44, 0)
                   ON CONFLICT DO NOTHING"""
            )
            self.db.execute("SET LOCAL ROLE vega_read")
            row = self.db.execute(
                "SELECT p_win, p_draw, p_loss, xpts FROM api.match_xpts WHERE season_id=2025 AND match_id=1 AND team_id=102"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertIsNotNone(row[3])
        # Shot-by-shot (0.40 vs 0.20): win=0.32, draw=0.56, loss=0.12 -> xPts=1.52
        self.assertAlmostEqual(row[0], 0.32, delta=1e-4)
        self.assertAlmostEqual(row[1], 0.56, delta=1e-4)
        self.assertAlmostEqual(row[2], 0.12, delta=1e-4)
        self.assertAlmostEqual(row[3], 1.52, delta=1e-4)


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class ServerIndicatorSupportTest(unittest.TestCase):
    """FM-B10.1 to FM-B10.4: the server's club indicators (models._team_values_sql, the
    cohort percentiles VI-22's similarity reads, and api.team_season) on their own supports."""

    TEAMS = (1, 2, 3, 4, 5)

    @classmethod
    def setUpClass(cls):
        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)
        x = cls.db.execute
        x("INSERT INTO core.teams(id,name) SELECT t, 'Club ' || t FROM generate_series(1, 5) t")
        cls.rows = {}  # (match, team) -> the statistics written, for the expected values
        cls.games = []  # (match, home, away, gf, ga)
        matches = [(h, a) for h in cls.TEAMS for a in cls.TEAMS if h != a]
        team_index = {t: 0 for t in cls.TEAMS}
        for idx, (home, away) in enumerate(matches, 1):
            hs, as_ = (home + away + idx) % 3, (home * away + idx) % 2
            if (home, away) == (4, 5):
                hs, as_ = 2, 0  # team 4 scores twice, once by an opponent's own goal
            cls.games.append((idx, home, away, hs, as_))
            day = date(2025, 8, 1) + timedelta(days=idx)
            x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
                 VALUES(%s,1,2025,'pitchapi','finished',%s,%s,%s,%s,%s)""", (idx, home, away, hs, as_, day))
            events = "unavailable" if (home, away) == (4, 2) else "ok"  # one match of team 4 without events
            # Two of team 3's matches have their complete shot sets (one of them with a penalty);
            # the others have none, whatever their xG and non-penalty xG.
            shots = "ok" if (home, away) in ((3, 1), (3, 4)) else "pending"
            x("INSERT INTO core.match_coverage(season_id,match_id,events,shots) VALUES(2025,%s,%s,%s)", (idx, events, shots))
            possession = 50 + 2 * (home - away)
            for team, own_possession in ((home, possession), (away, 100 - possession)):
                n = team_index[team]
                team_index[team] += 1
                xg = round(0.5 + 0.1 * ((team + idx) % 7), 2)
                stat = {"xg": xg, "npxg": xg, "total_shots": 8 + (team + idx) % 6, "possession_pct": own_possession,
                        "opposition_half_passes": 150 + 10 * ((team * 3 + idx) % 5)}
                if team == 1 and n < 5:
                    stat["possession_pct"] = None  # team 1: possession on three matches of eight
                if team == 3 and (home, away) == (3, 1):
                    stat.update(xg=1.79, npxg=1.0, total_shots=11)  # one penalty among eleven shots
                if team == 3 and (home, away) == (3, 2):
                    stat.update(xg=1.5, npxg=0.8)  # a penalty, but no shot set to count it
                if team == 4 and (home, away) == (4, 5):
                    stat.update(xg=1.0)
                cls.rows[(idx, team)] = stat
            # Team 2's opponents' passes in the opposition half are unknown in two of its matches.
            if 2 in (home, away) and sum(1 for g in cls.games if 2 in g[1:3]) <= 2:
                cls.rows[(idx, away if home == 2 else home)]["opposition_half_passes"] = None
            for team in (home, away):
                stat = cls.rows[(idx, team)]
                x("""INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,total_shots,possession_pct,opposition_half_passes)
                     VALUES(2025,%s,%s,'all',%s,%s,%s,%s,%s)""",
                  (idx, team, stat["xg"], stat["npxg"], stat["total_shots"], stat["possession_pct"], stat["opposition_half_passes"]))
            if events == "ok":
                cls.goal_events(idx, home, away, hs, as_)
            if shots == "ok":
                # The complete set, reconciled with the team statistics (its shot count) and the
                # score (its goals); team 3's penalty in 3–1 is a miss.
                for team, goals in ((home, hs), (away, as_)):
                    for no in range(cls.rows[(idx, team)]["total_shots"]):
                        penalty = team == 3 and (home, away) == (3, 1) and no == goals
                        x("""INSERT INTO core.shots(season_id,match_id,team_id,shot_no,period,minute,outcome,situation,is_own_goal)
                             VALUES(2025,%s,%s,%s,'first_half',%s,%s,%s,false)""",
                          (idx, team, (0 if team == home else 100) + no, 5 + no, "goal" if no < goals else "miss",
                           "penalty" if penalty else "regular_play"))
        from vega import models
        from vega.calculator import refresh_competition_season

        refresh_competition_season(cls.db, 1)
        with cls.db.transaction():
            cohorts = models.ensure_cohorts(cls.db, 1)
        cls.cohort = cls.db.execute("SELECT id FROM agg.cohorts WHERE key='team:2025:cs:1'").fetchone()[0]
        assert cls.cohort in cohorts
        models.refresh_cohort(cls.db, cls.cohort)

    @classmethod
    def goal_events(cls, match, home, away, hs, as_):
        """Goal events reproducing the score; 4–5's second goal is team 5's own goal. The event's
        team is the side credited, own goals included, as production stores it (FAILURE_MODES §17.1)."""
        goals = [(10 * (i + 1), "home") for i in range(hs)] + [(10 * (i + 1) + 5, "away") for i in range(as_)]
        score = [0, 0]
        for seq, (minute, side) in enumerate(sorted(goals), 1):
            score[0 if side == "home" else 1] += 1
            own = (home, away) == (4, 5) and seq == 2
            cls.db.execute(
                """INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,period,minute,score_home,score_away,is_own_goal)
                   VALUES(2025,%s,%s,%s,'goal','first_half',%s,%s,%s,%s)""",
                (match, home if side == "home" else away, seq, minute, score[0], score[1], own))

    def percentile_row(self, team, key):
        return self.db.execute(
            "SELECT value, covered_matches FROM agg.team_percentiles WHERE cohort_id=%s AND team_id=%s AND metric_key=%s",
            (self.cohort, team, key),
        ).fetchone()

    def matches_of(self, team):
        return [(m, h, a, gf, ga) for m, h, a, gf, ga in self.games if team in (h, a)]

    def test_1_an_indicator_counts_the_matches_it_stands_on(self):
        # FM-B10.1: possession on 3 of team 1's 8 matches (under VI-22's 5-match gate), xG on 8.
        self.assertEqual(self.percentile_row(1, "possession_pct")[1], 3)
        self.assertEqual(self.percentile_row(1, "xg_pm")[1], 8)

    def test_2_a_ratio_of_two_sides_reads_the_matches_both_know(self):
        # FM-B10.2: field tilt of team 2 over the six matches where both sides' passes are known.
        own = opp = 0
        for m, h, a, _, _ in self.matches_of(2):
            mine, theirs = self.rows[(m, 2)]["opposition_half_passes"], self.rows[(m, a if h == 2 else h)]["opposition_half_passes"]
            if mine is not None and theirs is not None:
                own += mine
                opp += theirs
        value, covered = self.percentile_row(2, "field_tilt_pct")
        # agg.team_percentiles.value is a real (009): the paired ratio to a real's precision, as
        # in test_5 (the baseline's mixed sums give 56.61 for 49.76).
        want = 100 * own / (own + opp)
        self.assertTrue(math.isclose(value, want, rel_tol=1e-6), f"{value} != {want}")
        self.assertEqual(covered, 6)

    def test_3_shot_quality_leaves_penalties_out_of_both_terms(self):
        # FM-B10.3: penalty attempts are counted on complete shot sets only (Astra amendment §1):
        # team 3's 3–1 counts 1.0 npxG on 10 shots, its 3–4 all its shots; its six other matches,
        # without a shot set, are left out even where xG equals npxG.
        npxg = shots = 0
        for m, h, a, _, _ in self.matches_of(3):
            if (h, a) not in ((3, 1), (3, 4)):
                continue
            stat = self.rows[(m, 3)]
            npxg += stat["npxg"]
            shots += stat["total_shots"] - (1 if (h, a) == (3, 1) else 0)
        value, covered = self.percentile_row(3, "xg_per_shot")
        self.assertAlmostEqual(value, npxg / shots, places=6)
        self.assertEqual(covered, 2)

    def test_4_finishing_does_not_credit_an_opponents_own_goal(self):
        # FM-B10.4: team 4's 2–0 over team 5 counts one goal of its own for 1.0 xG; the match
        # whose events are unavailable cannot be classified and is left out.
        residuals = []
        for m, h, a, gf, ga in self.matches_of(4):
            if (h, a) == (4, 2):
                continue
            goals = (gf if h == 4 else ga) - (1 if (h, a) == (4, 5) else 0)
            residuals.append(goals - self.rows[(m, 4)]["xg"])
        value, covered = self.percentile_row(4, "finishing_pm")
        self.assertAlmostEqual(value, sum(residuals) / len(residuals), places=6)
        self.assertEqual(covered, 7)

    def test_5_the_published_season_row_agrees_with_the_cohort(self):
        # BC: api.team_season and the cohort's values are one definition (every indicator, every
        # club). The view divides real sums where the cohort sums in double precision: they agree
        # to the precision of a real.
        from vega.models import TEAM_INDICATORS

        keys = list(TEAM_INDICATORS)
        published = {r[0]: r[1:] for r in self.db.execute(
            f"SELECT team_id, {', '.join(keys)} FROM api.team_season WHERE competition_season_id=1").fetchall()}
        wrong = []
        for team in self.TEAMS:
            for key, value in zip(keys, published[team]):
                row = self.percentile_row(team, key)
                cohort = row[0] if row else None
                if (value is None) != (cohort is None) or (value is not None and not math.isclose(value, cohort, rel_tol=1e-6, abs_tol=1e-9)):
                    wrong.append(f"{team} {key}: {value} != {cohort}")
        self.assertEqual(wrong, [])

    def test_6_the_published_season_row_keeps_its_columns(self):
        # BC: a replacement of api.team_season keeps the baseline's columns, order and types first.
        expected = [tuple(c) for c in json.loads((FIXTURES / "api_team_season_columns.json").read_text())["columns"]]
        columns = self.db.execute(
            """SELECT column_name, data_type FROM information_schema.columns
               WHERE table_schema='api' AND table_name='team_season' ORDER BY ordinal_position"""
        ).fetchall()
        self.assertEqual(columns[: len(expected)], expected)


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class OwnGoalFlagSupportTest(unittest.TestCase):
    """FAILURE_MODES §7.2 and §11 (Astra/xhigh interim own-goal review, 17 Nov 2026), as §17
    (stage 8) amends them: a goal event must carry its own-goal flag; a goal shot need not, the
    events classify the scoring (production never stores FALSE on a shot). A non-goal row may have
    no flag."""

    @classmethod
    def setUpClass(cls):
        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)
        x = cls.db.execute
        x("INSERT INTO core.teams(id,name) VALUES (11,'Club'),(12,'Adversaire')")
        # (match, score, events, shots): the club at home against the same opponent.
        games = [(1, (1, 0), "ok", "pending"), (2, (1, 0), "ok", "pending"), (3, (1, 0), "ok", "pending"), (4, (0, 0), "ok", "pending"),
                 (5, (1, 0), "ok", "ok"), (6, (1, 0), "ok", "ok")]
        for mid, (hs, as_), events, shots in games:
            x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
                 VALUES(%s,1,2025,'pitchapi','finished',11,12,%s,%s,%s)""", (mid, hs, as_, date(2025, 8, 1) + timedelta(days=mid)))
            x("INSERT INTO core.match_coverage(season_id,match_id,events,shots) VALUES(2025,%s,%s,%s)", (mid, events, shots))
            club_shots, their_shots = (3, 2) if shots == "ok" else (5, 4)
            for team, xg, total, xgot in ((11, 1.2, club_shots, 1.0), (12, 0.6, their_shots, 0.5)):
                x("""INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,total_shots,xgot)
                     VALUES(2025,%s,%s,'all',%s,%s,%s,%s)""", (mid, team, xg, xg, total, xgot))
        goal = """INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,period,minute,score_home,score_away,is_own_goal)
                  VALUES(2025,%s,%s,1,'goal','first_half',20,1,0,%s)"""
        x(goal, (1, 11, None))  # 1: the goal's flag unknown
        x(goal, (2, 11, False))  # 2: an ordinary goal
        x(goal, (3, 11, True))  # 3: the opponent's own goal, credited to the club (§17.1)
        x(goal, (5, 11, False))  # 5 and 6: ordinary goals, their shot sets below
        x(goal, (6, 11, False))
        # 4: no goal; a card whose flag is unknown changes nothing.
        x("""INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,period,minute,is_own_goal)
             VALUES(2025,4,12,1,'yellow_card','first_half',30,NULL)""")
        # 5 and 6: complete shot sets, every attempt classified; the misses carry no own-goal flag
        # (as the real fixture's); the goal shot's flag is unknown in 5 (as production stores an
        # ordinary goal), false in 6.
        for mid, flag in ((5, None), (6, False)):
            rows = [(11, 0, "goal", flag), (11, 1, "miss", None), (11, 2, "miss", None), (12, 100, "miss", None), (12, 101, "miss", None)]
            for team, no, outcome, own in rows:
                x("""INSERT INTO core.shots(season_id,match_id,team_id,shot_no,period,minute,outcome,situation,is_own_goal)
                     VALUES(2025,%s,%s,%s,'first_half',%s,%s,'regular_play',%s)""", (mid, team, no, 10 + no, outcome, own))
        from vega.calculator import refresh_competition_season

        refresh_competition_season(cls.db, 1)

    def club(self, *columns):
        return self.db.execute(f"SELECT {', '.join(columns)} FROM agg.team_season_stats WHERE team_id=11").fetchone()

    def test_1_a_goal_event_without_its_flag_is_not_classified(self):
        # Classified: 2, 5, 6 (false), 3 (true), 4 (no goal; the card's flag is not read). 1 is not.
        # A classified 0–0 beside 1–0s: the measured matches are not the goalless ones alone (§16.6's probe).
        self.assertEqual(self.club("pair_finishing_n", "pair_conversion_n", "pair_keeper_n"), (5, 5, 5))
        finishing = (1 - 1.2) + (1 - 1 - 1.2) + (0 - 1.2) + 2 * (1 - 1.2)
        self.assertAlmostEqual(self.club("pair_finishing_sum")[0], finishing, places=5)

    def test_2_the_other_statistics_keep_every_match(self):
        self.assertEqual(self.club("matches", "for_xg_n", "for_total_shots_n"), (6, 6, 6))

    def test_3_a_goal_shot_without_its_flag_still_reconciles_its_shot_set(self):
        # 5 and 6: the events say both goals are ordinary; 5's shot without a flag no longer
        # leaves its set out (§17.2). Before stage 8: 6 only.
        self.assertEqual(self.club("pair_xg_per_shot_n")[0], 2)
        num, den = self.club("pair_xg_per_shot_num", "pair_xg_per_shot_den")
        self.assertAlmostEqual(num / den, 2.4 / 6, places=6)

    def test_4_the_calculator_reads_the_match_scoring(self):
        # One definition (§17.2): the calculator's statement joins agg.match_scoring and keeps no
        # scoring or shot-set rule of its own.
        import inspect
        from vega import calculator

        source = inspect.getsource(calculator)
        self.assertIn("agg.match_scoring", source)
        for gone in ("shot_sets AS", "scoring AS (", "lag(e.score_home"):
            self.assertNotIn(gone, source)


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class PlacementSupportTest(unittest.TestCase):
    """FAILURE_MODES §14.3 (stage 5, Astra F2): placement (own xGOT − own xG) stands on the club's
    own two inputs, not on the opponent's xG: in the aggregate, api.team_season and the cohort."""

    # (match, own xG, own xGOT, opponent xG): placement 0.5 and 0.2; the last two lack an own input.
    CASES = [(1, 1.0, 1.5, None), (2, 0.8, 1.0, 0.6), (3, None, 0.9, 0.5), (4, 0.7, None, 0.4)]

    @classmethod
    def setUpClass(cls):
        from vega import models
        from vega.calculator import refresh_competition_season

        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)
        x = cls.db.execute
        x("INSERT INTO core.teams(id,name) VALUES (1,'Club'),(2,'Rival')")
        for mid, xg, xgot, opponent in cls.CASES:
            x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
                 VALUES(%s,1,2025,'pitchapi','finished',1,2,1,0,%s)""", (mid, date(2025, 9, 1) + timedelta(days=mid)))
            x("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,xgot) VALUES(2025,%s,1,'all',%s,%s)", (mid, xg, xgot))
            x("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,xgot) VALUES(2025,%s,2,'all',%s,NULL)", (mid, opponent))
        refresh_competition_season(cls.db, 1)
        with cls.db.transaction():
            models.ensure_cohorts(cls.db, 1)
        cls.cohort = cls.db.execute("SELECT id FROM agg.cohorts WHERE key='team:2025:cs:1'").fetchone()[0]
        models.refresh_cohort(cls.db, cls.cohort)

    def test_1_the_aggregate_reads_the_two_own_inputs(self):
        total, matches = self.db.execute("SELECT placement_sum, placement_matches FROM agg.team_season_stats WHERE team_id=1").fetchone()
        self.assertEqual(matches, 2)
        self.assertTrue(math.isclose(total, 0.7, rel_tol=1e-6), total)

    def test_2_the_published_row_and_the_cohort_follow(self):
        published = self.db.execute("SELECT placement_pm FROM api.team_season WHERE team_id=1").fetchone()[0]
        self.assertTrue(math.isclose(published, 0.35, rel_tol=1e-6), published)
        value, covered = self.db.execute(
            "SELECT value, covered_matches FROM agg.team_percentiles WHERE cohort_id=%s AND team_id=1 AND metric_key='placement_pm'",
            (self.cohort,)).fetchone()
        self.assertEqual(covered, 2)
        self.assertTrue(math.isclose(value, 0.35, rel_tol=1e-6), value)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class MatchScoringTest(unittest.TestCase):
    """FAILURE_MODES §17 (stage 8, written before agg.match_scoring): one scoring per match, the
    own goals from the goal events' teams (the side credited), the penalty attempts from a shot
    set reconciled with them. Cases a–n of §17.3; home 21, away 22, a third team 23."""

    H, A, X = 21, 22, 23

    @classmethod
    def setUpClass(cls):
        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)
        cls.db.execute("INSERT INTO core.teams(id,name) VALUES (21,'Domicile'),(22,'Extérieur'),(23,'Tiers')")
        cls.case = {}
        cls.cases()

    @classmethod
    def match(cls, name, score, *, events="ok", shots="ok", status="finished", totals=None):
        """A match of the case `name`: its coverage and both sides' total shots (default: the shot
        list's own counts, filled in by `shot`)."""
        mid = len(cls.case) + 1
        cls.case[name] = mid
        hs, as_ = score
        cls.db.execute(
            """INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
               VALUES(%s,1,2025,'pitchapi',%s,%s,%s,%s,%s,%s)""",
            (mid, status, cls.H, cls.A, hs, as_, date(2025, 8, 1) + timedelta(days=mid)))
        cls.db.execute("INSERT INTO core.match_coverage(season_id,match_id,events,shots) VALUES(2025,%s,%s,%s)", (mid, events, shots))
        cls.totals = dict(totals or {})
        cls.shots, cls.seq = [], 0
        return mid

    @classmethod
    def goal(cls, mid, team, own=False, score=None, period="first_half"):
        """A goal event credited to `team` (own: the opponent's own goal); `score` its running
        score as the source stored it (either convention), unread by the rule."""
        cls.seq += 1
        sh, sa = score or (None, None)
        cls.db.execute(
            """INSERT INTO core.match_events(season_id,match_id,team_id,seq,event_type,period,minute,score_home,score_away,is_own_goal)
               VALUES(2025,%s,%s,%s,'goal',%s,%s,%s,%s,%s)""",
            (mid, team, cls.seq, period, 10 * cls.seq, sh, sa, own))

    @classmethod
    def shot(cls, mid, team, outcome="miss", situation="regular_play", own=None, period="first_half"):
        """A shot of `team` (an own goal carries the scorer's team, as the source gives it)."""
        no = len(cls.shots)
        cls.shots.append((team, own, period))
        cls.db.execute(
            """INSERT INTO core.shots(season_id,match_id,team_id,shot_no,period,minute,outcome,situation,is_own_goal)
               VALUES(2025,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (mid, team, no, period, 5 + no, outcome, situation, own))

    @classmethod
    def stats(cls, mid):
        """Both sides' total shots: the list's non-own-goal shots of the shoot-out-free periods
        unless the case says otherwise."""
        for team in (cls.H, cls.A):
            total = cls.totals.get(team, sum(1 for t, own, period in cls.shots if t == team and own is not True and period != "penalties"))
            cls.db.execute("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,npxg,total_shots) VALUES(2025,%s,%s,'all',1,1,%s)",
                           (mid, team, total))

    @classmethod
    def cases(cls):
        H, A, X = cls.H, cls.A, cls.X
        # a: 1–0, the goal event says ordinary; its shot's flag NULL, as production stores it.
        m = cls.match("a", (1, 0)); cls.goal(m, H, score=(1, 0)); cls.shot(m, H, "goal"); cls.shot(m, H); cls.shot(m, A); cls.stats(m)
        # b: 1–0 by A's own goal: the event credited to H and TRUE; A's shot TRUE (scorer's team).
        m = cls.match("b", (1, 0)); cls.goal(m, H, own=True, score=(1, 0)); cls.shot(m, A, "goal", own=True); cls.shot(m, H); cls.shot(m, A); cls.stats(m)
        # c: as b, the shot list holding an ordinary goal of H instead of A's own goal.
        m = cls.match("c", (1, 0)); cls.goal(m, H, own=True, score=(1, 0)); cls.shot(m, H, "goal"); cls.shot(m, A); cls.stats(m)
        # d: 2–0, the shots hold one goal only.
        m = cls.match("d", (2, 0)); cls.goal(m, H, score=(1, 0)); cls.goal(m, H, score=(2, 0)); cls.shot(m, H, "goal"); cls.shot(m, H); cls.stats(m)
        # e: an event whose flag is unknown, a perfect shot set.
        m = cls.match("e", (1, 0)); cls.goal(m, H, own=None, score=(1, 0)); cls.shot(m, H, "goal"); cls.shot(m, A); cls.stats(m)
        # f: a 1–0 whose events count two goals for H (a disallowed goal kept).
        m = cls.match("f", (1, 0)); cls.goal(m, H, score=(1, 0)); cls.goal(m, H, score=(2, 0)); cls.shot(m, H, "goal"); cls.stats(m)
        # g: 0–0 with its events read (and a complete shot set), and 0–0 without events.
        m = cls.match("g_read", (0, 0)); cls.shot(m, H); cls.shot(m, A); cls.stats(m)
        m = cls.match("g_unread", (0, 0), events="unavailable"); cls.shot(m, H); cls.stats(m)
        # h: 1–1 after extra time, won on penalties: the shoot-out's events and kicks are ignored;
        # H's goal was an in-match penalty.
        m = cls.match("h", (1, 1)); cls.goal(m, H, score=(1, 0)); cls.goal(m, A, score=(1, 1), period="second_half")
        cls.goal(m, H, score=(2, 1), period="penalties"); cls.goal(m, A, score=(2, 2), period="penalties")
        cls.shot(m, H, "goal", "penalty"); cls.shot(m, A, "goal", period="second_half"); cls.shot(m, A)
        cls.shot(m, H, "goal", "penalty", period="penalties"); cls.shot(m, A, "goal", "penalty", period="penalties"); cls.stats(m)
        # i: H's statistics count one shot more than the list.
        m = cls.match("i", (1, 0), totals={H: 3}); cls.goal(m, H, score=(1, 0)); cls.shot(m, H, "goal"); cls.shot(m, A); cls.stats(m)
        # j: one of H's attempts without its situation; A's all classified (one penalty missed).
        m = cls.match("j", (1, 0)); cls.goal(m, H, score=(1, 0)); cls.shot(m, H, "goal"); cls.shot(m, H, situation=None)
        cls.shot(m, A, situation="penalty"); cls.stats(m)
        # k: a shot of a third team in the list.
        m = cls.match("k", (1, 0)); cls.goal(m, H, score=(1, 0)); cls.shot(m, H, "goal"); cls.shot(m, X); cls.stats(m)
        # l: b and c mirrored, the own goal credited to A (H's own goal, H's shot TRUE).
        m = cls.match("l_b", (0, 1)); cls.goal(m, A, own=True, score=(0, 1)); cls.shot(m, H, "goal", own=True); cls.shot(m, A); cls.stats(m)
        m = cls.match("l_c", (0, 1)); cls.goal(m, A, own=True, score=(0, 1)); cls.shot(m, A, "goal"); cls.stats(m)
        # m: the same 2–1 (A's own goal for H, then H, then A), its events in the « before »
        # convention (first goal 0–0) and in the « after » one.
        for name, scores in (("m_before", [(0, 0), (1, 0), (2, 0)]), ("m_after", [(1, 0), (2, 0), (2, 1)])):
            m = cls.match(name, (2, 1)); cls.goal(m, H, own=True, score=scores[0]); cls.goal(m, H, score=scores[1]); cls.goal(m, A, score=scores[2])
            cls.shot(m, A, "goal", own=True); cls.shot(m, H, "goal"); cls.shot(m, A, "goal"); cls.shot(m, H, situation="penalty"); cls.stats(m)
        # n: a match still in play.
        m = cls.match("n", (1, 0), status="in_play"); cls.goal(m, H, score=(1, 0)); cls.shot(m, H, "goal"); cls.stats(m)

    @classmethod
    def row(cls, name):
        return cls.db.execute(
            """SELECT own_goals_for_home, own_goals_for_away, penalties_home, penalties_away
               FROM agg.match_scoring WHERE season_id=2025 AND match_id=%s""", (cls.case[name],)).fetchone()

    def test_a_an_ordinary_goal_is_the_events_not_the_shots_flag(self):
        self.assertEqual(self.row("a"), (0, 0, 0, 0))

    def test_b_an_own_goal_counts_for_the_side_credited(self):
        self.assertEqual(self.row("b"), (1, 0, 0, 0))

    def test_c_shots_disagreeing_with_the_events_leave_the_penalties_unknown(self):
        self.assertEqual(self.row("c"), (1, 0, None, None))

    def test_d_a_goal_missing_from_the_shots(self):
        self.assertEqual(self.row("d"), (0, 0, None, None))

    def test_e_an_event_without_its_flag_classifies_nothing(self):
        self.assertEqual(self.row("e"), (None, None, None, None))

    def test_f_events_that_do_not_count_the_score(self):
        self.assertEqual(self.row("f"), (None, None, None, None))

    def test_g_a_goalless_match_needs_its_events(self):
        self.assertEqual(self.row("g_read"), (0, 0, 0, 0))
        self.assertEqual(self.row("g_unread"), (None, None, None, None))

    def test_h_the_shoot_out_is_ignored(self):
        self.assertEqual(self.row("h"), (0, 0, 1, 0))

    def test_i_a_shot_count_that_does_not_match(self):
        self.assertEqual(self.row("i"), (0, 0, None, None))

    def test_j_an_unknown_situation_leaves_its_side_unknown(self):
        self.assertEqual(self.row("j"), (0, 0, None, 1))

    def test_k_a_third_teams_shot(self):
        self.assertEqual(self.row("k"), (0, 0, None, None))

    def test_l_mirrored(self):
        self.assertEqual(self.row("l_b"), (0, 1, 0, 0))
        self.assertEqual(self.row("l_c"), (0, 1, None, None))

    def test_m_both_running_score_conventions(self):
        self.assertEqual(self.row("m_before"), (1, 0, 1, 0))
        self.assertEqual(self.row("m_after"), (1, 0, 1, 0))

    def test_n_an_unfinished_match_has_no_row(self):
        self.assertIsNone(self.row("n"))

    def test_o_the_read_api_sees_the_same_rows(self):
        api = self.db.execute(
            "SELECT match_id, own_goals_for_home, own_goals_for_away, penalties_home, penalties_away FROM api.match_scoring WHERE season_id=2025 ORDER BY match_id").fetchall()
        agg = self.db.execute(
            "SELECT match_id, own_goals_for_home, own_goals_for_away, penalties_home, penalties_away FROM agg.match_scoring WHERE season_id=2025 ORDER BY match_id").fetchall()
        self.assertEqual(api, agg)
        self.assertEqual(len(agg), len(self.case) - 1)


def _walk_plan(node, out):
    out.append(node)
    for child in node.get("Plans", ()):
        _walk_plan(child, out)


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class TeamSqlScopedPerformanceAndParityTest(unittest.TestCase):
    """Verify TEAM_SQL 209 parity, bounded core.match_actions EXPLAIN scans, keeper_shot_totals
    season pruning, and preview_insights no-op + incremental stale cleanup."""

    @classmethod
    def setUpClass(cls):
        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)
        from vega.store import Store

        x = cls.db.execute
        with cls.db.transaction():
            Store(cls.db).season("2024/2025")
        # Second competition in same season (2025) + another season (2024) packed with unrelated match_actions.
        x("INSERT INTO core.competitions(id,name,kind,country_code) VALUES(2,'OtherLeague','league','FRA')")
        x("INSERT INTO core.competition_seasons(id,competition_id,season_id,native_label) VALUES(2,2,2025,'2025/2026'),(3,1,2024,'2024/2025')")
        for tid in (10, 11, 12, 13, 20, 21, 30, 31):
            x("INSERT INTO core.teams(id,name) VALUES(%s,%s)", (tid, f"Team {tid}"))
        for pid in (501, 502):
            x("INSERT INTO core.players(id,name) VALUES(%s,%s)", (pid, f"Player {pid}"))

        # Target edition cs=1 (season 2025):
        # m1: Opta match with actions (passes + def actions + boundary x=60/x=40 + 3rd team + NULL team) and NULL native enriched cols
        x("""INSERT INTO core.matches(id,competition_season_id,season_id,source,status,home_team_id,away_team_id,home_score,away_score,match_date)
             VALUES (1,1,2025,'opta','finished',10,11,2,1,'2025-10-01'),
                    (2,1,2025,'pitchapi','finished',10,12,1,0,'2025-10-08'),
                    (3,1,2025,'pitchapi','finished',11,12,0,0,'2025-10-15'),
                    (4,1,2025,'pitchapi','finished',12,13,3,2,'2025-10-22'),
                    (5,1,2025,'opta','finished',13,13,1,1,'2025-10-29'),
                    (6,2,2025,'opta','finished',20,21,2,0,'2025-10-05'),
                    (7,3,2024,'opta','finished',30,31,1,0,'2024-10-05')""")
        # m1 stats: NULL possession_pct/big_chances/xg_open_play/xg_set_play -> must enrich from actions + shots
        x("""INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,own_half_passes,tackles,interceptions,fouls,total_shots)
             VALUES (2025,1,10,'all',1.4,100,10,5,5,10),
                    (2025,1,11,'all',0.8,120,8,4,6,8)""")
        # m2 stats: PitchAPI native values + NO actions
        x("""INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg,possession_pct,big_chances,xg_open_play,xg_set_play,own_half_passes,tackles,interceptions,fouls)
             VALUES (2025,2,10,'all',1.1,58.0,2,0.9,0.2,90,12,6,4),
                    (2025,2,12,'all',0.4,42.0,0,0.3,0.1,110,9,5,7)""")
        # m3 stats: existing 'all' row with NULL big_chances and ZERO shots -> big_chances must fall back to 0, xg_* to NULL
        x("""INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg)
             VALUES (2025,3,11,'all',0.0), (2025,3,12,'all',0.0)""")
        # m4: NO core.team_match_stats rows at all (scored match only) -> enriched cols NULL, goals/points counted
        # m5: degenerate home=away team (13 vs 13) with actions
        x("INSERT INTO core.team_match_stats(season_id,match_id,team_id,period,xg) VALUES (2025,5,13,'all',0.5)")
        # Shots on m1 (open play, set piece, big chance, penalty shootout excluded, own goal excluded from big_chances)
        x("""INSERT INTO core.shots(season_id,match_id,shot_no,team_id,keeper_id,outcome,situation,xg,xgot,is_on_target,is_own_goal,period,minute)
             VALUES (2025,1,1,10,501,'goal','regular_play',0.42,0.55,true,false,'first_half',10),
                    (2025,1,2,10,501,'saved','from_corner',0.18,0.20,true,false,'first_half',25),
                    (2025,1,3,10,501,'goal','regular_play',0.50,0.50,true,true,'second_half',60),
                    (2025,1,4,10,501,'goal','penalty',0.79,0.80,true,false,'penalties',120),
                    (2025,1,5,11,502,'saved',NULL,0.35,0.40,true,false,'second_half',70),
                    (2024,7,1,30,501,'saved','regular_play',0.25,0.30,true,false,'first_half',15)""")
        # Actions on m1 (team 10, team 11, 3rd team 99, NULL team_id) and m5 (team 13)
        x("""INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,type_code,outcome_code,x,y)
             VALUES (2025,1,1,10,1,1,55,75),
                    (2025,1,2,10,1,1,70,50),
                    (2025,1,3,10,4,1,40,20),
                    (2025,1,4,10,7,1,80,80),
                    (2025,1,5,11,1,1,60,30),
                    (2025,1,6,11,1,1,30,40),
                    (2025,1,7,11,8,1,39,50),
                    (2025,1,8,99,1,1,50,50),
                    (2025,1,9,NULL,1,1,50,50),
                    (2025,5,1,13,1,1,50,50),
                    (2025,5,2,13,7,1,55,50)""")
        # Unrelated noise actions in same-season cs=2 (m6: 400 rows) and other season 2024 (m7: 200 rows)
        x("""INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,type_code,outcome_code,x,y)
             SELECT 2025, 6, g, CASE WHEN g % 2 = 0 THEN 20 ELSE 21 END, 1, 1, 50, 50 FROM generate_series(1, 400) g""")
        x("""INSERT INTO core.match_actions(season_id,match_id,ordinal,team_id,type_code,outcome_code,x,y)
             SELECT 2024, 7, g, CASE WHEN g % 2 = 0 THEN 30 ELSE 31 END, 1, 1, 50, 50 FROM generate_series(1, 200) g""")
        # Opta keeper xMetrics for keeper 502 (no shots faced in m2, Opta fallback in m1? 502 faces shot 5 -> give 503 pure Opta)
        x("INSERT INTO core.players(id,name) VALUES(503,'Opta GK')")
        x("INSERT INTO core.player_match_stats(season_id,match_id,team_id,player_id,minutes_played,saves,goals_conceded) VALUES(2025,2,12,503,90,4,1)")
        x("INSERT INTO core.opta_player_xmetrics(season_id,match_id,team_id,player_id,xgot_faced,gsaa) VALUES(2025,2,12,503,1.8,0.8)")
        x("ANALYZE core.matches, core.team_match_stats, core.shots, core.match_actions, core.opta_player_xmetrics, core.player_match_stats")

    def _legacy_team_select(self):
        from vega import calculator

        # Replace new scoped CTE + joins in TEAM_SQL with the exact pre-fix 209 view-join SQL for parity verification.
        new_sql = calculator.TEAM_SQL
        insert_idx = new_sql.index("INSERT INTO agg.team_season_stats")
        select_idx = new_sql.index("SELECT side.team_id,")
        conflict_idx = new_sql.index("ON CONFLICT (team_id, competition_season_id)")
        new_select = new_sql[:insert_idx] + new_sql[select_idx:conflict_idx]
        old_select = (
            """WITH side AS (
  SELECT m.id AS match_id, m.season_id, x.team_id, x.opp_id, x.gf, x.ga, x.home
  FROM core.matches m
  CROSS JOIN LATERAL (VALUES (m.home_team_id, m.away_team_id, m.home_score, m.away_score, true),
                             (m.away_team_id, m.home_team_id, m.away_score, m.home_score, false)) AS x(team_id, opp_id, gf, ga, home)
  WHERE m.competition_season_id = %(cs)s AND m.season_id = %(sid)s AND m.status = 'finished'
    AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL AND x.team_id IS NOT NULL
    AND (%(all)s OR x.team_id = ANY(%(teams)s::integer[]))
)
"""
            + new_sql[select_idx:conflict_idx]
            .replace("LEFT JOIN team_match_stats_enriched oe", "LEFT JOIN agg.team_match_stats_enriched oe")
            .replace("LEFT JOIN team_match_stats_enriched pe", "LEFT JOIN agg.team_match_stats_enriched pe")
            .replace("LEFT JOIN match_zonal_ppda zp", "LEFT JOIN agg.match_zonal_ppda zp")
            .replace(
                "LEFT JOIN match_scoring_scoped sc ON sc.season_id = side.season_id AND sc.match_id = side.match_id",
                "LEFT JOIN LATERAL (SELECT ms.* FROM agg.match_scoring ms WHERE ms.season_id = side.season_id AND ms.match_id = side.match_id) sc ON true",
            )
        )
        return new_select, old_select

    def test_1_team_sql_exact_bidirectional_parity_with_209_views(self):
        new_select, old_select = self._legacy_team_select()
        for label, args in (
            ("full", {"cs": 1, "sid": 2025, "all": True, "teams": []}),
            ("one_team_opta", {"cs": 1, "sid": 2025, "all": False, "teams": [10]}),
            ("one_team_null_stats", {"cs": 1, "sid": 2025, "all": False, "teams": [12]}),
            ("degenerate_same_team", {"cs": 1, "sid": 2025, "all": False, "teams": [13]}),
            ("empty_selection", {"cs": 1, "sid": 2025, "all": False, "teams": [9999]}),
        ):
            with self.subTest(scope=label):
                diff_new_minus_old = self.db.execute(f"({new_select}) EXCEPT ALL ({old_select})", args).fetchall()
                diff_old_minus_new = self.db.execute(f"({old_select}) EXCEPT ALL ({new_select})", args).fetchall()
                self.assertEqual(diff_new_minus_old, [], f"new minus old mismatch for {label}")
                self.assertEqual(diff_old_minus_new, [], f"old minus new mismatch for {label}")

    def test_2_team_sql_explain_bounds_match_actions_to_target_edition_and_season(self):
        new_select, _ = self._legacy_team_select()
        for label, args, max_action_rows in (
            ("one_team_pitchapi_only_m2_m3_m4", {"cs": 1, "sid": 2025, "all": False, "teams": [12]}, 0),
            ("one_team_opta_m1", {"cs": 1, "sid": 2025, "all": False, "teams": [10]}, 15),
            ("full_edition_cs1", {"cs": 1, "sid": 2025, "all": True, "teams": []}, 20),
        ):
            with self.subTest(scope=label):
                plan = self.db.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + new_select, args).fetchone()[0][0]["Plan"]
                nodes = []
                _walk_plan(plan, nodes)
                action_nodes = [n for n in nodes if "match_actions" in str(n.get("Relation Name") or n.get("Index Name") or "")]
                # Must never scan season 2024 partition!
                for n in action_nodes:
                    self.assertNotIn("2024", str(n.get("Relation Name") or ""), f"scanned wrong season partition: {n}")
                # Must never scan cs=2's 400 unrelated actions in season 2025!
                total_action_rows = sum(n.get("Actual Rows", 0) * n.get("Actual Loops", 1) for n in action_nodes)
                self.assertLessEqual(
                    total_action_rows,
                    max_action_rows,
                    f"TEAM_SQL read {total_action_rows} match_actions rows for {label} (expected <= {max_action_rows})",
                )

    def test_3_team_sql_noop_preserves_xmin_and_updated_at(self):
        from vega.calculator import refresh_competition_season

        refresh_competition_season(self.db, 1)
        before = self.db.execute(
            "SELECT team_id, xmin::text, updated_at FROM agg.team_season_stats WHERE competition_season_id=1 ORDER BY team_id"
        ).fetchall()
        self.assertGreaterEqual(len(before), 4)
        refresh_competition_season(self.db, 1)
        after = self.db.execute(
            "SELECT team_id, xmin::text, updated_at FROM agg.team_season_stats WHERE competition_season_id=1 ORDER BY team_id"
        ).fetchall()
        self.assertEqual(before, after, "no-op TEAM_SQL refresh must preserve xmin and updated_at")

    def test_4_keeper_shot_totals_prunes_season_and_keeps_opta_fallback(self):
        rows = self.db.execute(
            "SELECT keeper_key, shots, goals, round(xgot::numeric, 2)::float8 FROM api.keeper_shot_totals WHERE season_id=2025 ORDER BY keeper_key"
        ).fetchall()
        # 501: 2 valid shots on m1 (shootout + own goal excluded); 502: 1 shot on m1; 503: Opta saves(4)+gc(1)=5
        self.assertEqual(rows, [(501, 2, 1, 0.75), (502, 1, 0, 0.40), (503, 5, 1, 1.80)])
        plan = self.db.execute(
            "EXPLAIN (FORMAT JSON) SELECT shots, goals, xgot FROM api.keeper_shot_totals WHERE season_id=2025"
        ).fetchone()[0][0]["Plan"]
        nodes = []
        _walk_plan(plan, nodes)
        self.assertFalse(any(n.get("Node Type") == "CTE Scan" for n in nodes), "keeper_shot_totals must not materialize a shared CTE")
        self.assertFalse(any("2024" in str(n.get("Relation Name") or "") for n in nodes), "keeper_shot_totals must prune 2024 partition")

    def test_5_preview_insights_noop_preserves_updated_at_and_prunes_stale_incrementally(self):
        from vega import preview_insights

        # Seed team_attacking_zones from m1 actions (team 10 has x>=66.7 actions)
        with self.db.transaction():
            preview_insights.refresh_competition_season(self.db, 1, 2025)
        before = self.db.execute(
            "SELECT team_id, xmin::text, updated_at FROM agg.team_attacking_zones WHERE competition_season_id=1 ORDER BY team_id"
        ).fetchall()
        self.assertTrue(any(r[0] == 10 for r in before))
        with self.db.transaction():
            preview_insights.refresh_competition_season(self.db, 1, 2025, teams={10})
        after = self.db.execute(
            "SELECT team_id, xmin::text, updated_at FROM agg.team_attacking_zones WHERE competition_season_id=1 ORDER BY team_id"
        ).fetchall()
        self.assertEqual(before, after, "no-op preview_insights refresh must preserve xmin and updated_at")
        # Remove team 10's final-third actions while keeping finished match m1 -> incremental refresh must prune stale row!
        with self.db.transaction(force_rollback=True):
            self.db.execute("DELETE FROM core.match_actions WHERE season_id=2025 AND match_id=1 AND team_id=10")
            preview_insights.refresh_competition_season(self.db, 1, 2025, teams={10})
            remaining = self.db.execute(
                "SELECT team_id FROM agg.team_attacking_zones WHERE competition_season_id=1 AND team_id=10"
            ).fetchall()
            self.assertEqual(remaining, [], "incremental preview_insights refresh must delete stale team row when evidence disappears")


@unittest.skipUnless(DSN and psycopg, "requires disposable local agg DB and psycopg")
class Lot3PerfAndParityTest(unittest.TestCase):
    """DB-backed PG 18 parity and performance contracts for Lot 3 (A1, A2, A4, A5):
    - A1: refresh_player_index tie-only percentile lookup + IS DISTINCT FROM no-op + stale delete
    - A2: preview_insights single-pass ATTACKING_ZONES_SQL & CONCEDED_BY_POSITION_SQL parity + Opta gating
    - A4: Store.save_matches dirty_scopes gating preserving resource_versions & ops.dirty_editions
    - A5: probable._refresh_watermarks sensitivity & zero-spill streaming scalar aggregate
    """

    @classmethod
    def setUpClass(cls):
        cls.db = _connect()
        cls.addClassCleanup(_drop, cls.db)

    def test_1_player_index_tie_only_parity_noop_and_stale_delete(self):
        from vega import models

        x = self.db.execute
        with self.db.transaction(force_rollback=True):
            for pid in range(601, 607):
                x("INSERT INTO core.players(id, name) VALUES (%s, %s)", (pid, f"Idx Player {pid}"))
            run_id = x(
                "INSERT INTO agg.calc_runs(kind, model_version, status) VALUES ('roles', 'lot3-test', 'published') RETURNING id"
            ).fetchone()[0]
            c_eu_1 = x(
                """INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, stat_scope, position_group, min_minutes, calc_run_id)
                   VALUES ('player:2025:europe:M', 'player', 'EU M', 2025, 'europe', 'league', 'M', 450, %s) RETURNING id""",
                (run_id,),
            ).fetchone()[0]
            c_eu_2 = x(
                """INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, stat_scope, position_group, min_minutes, calc_run_id)
                   VALUES ('player:2025:europe:O', 'player', 'EU O', 2025, 'europe', 'league', 'O', 450, %s) RETURNING id""",
                (run_id,),
            ).fetchone()[0]
            c_lg_1 = x(
                """INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, stat_scope, position_group, min_minutes, calc_run_id)
                   VALUES ('player:2025:cs:1:M', 'player', 'LG1 M', 2025, 'league', 'league', 'M', 450, %s) RETURNING id""",
                (run_id,),
            ).fetchone()[0]
            c_lg_2 = x(
                """INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, stat_scope, position_group, min_minutes, calc_run_id)
                   VALUES ('player:2025:cs:2:M', 'player', 'LG2 M', 2025, 'league', 'league', 'M', 450, %s) RETURNING id""",
                (run_id,),
            ).fetchone()[0]
            c_cup = x(
                """INSERT INTO agg.cohorts(key, entity_type, label, season_id, universe, stat_scope, position_group, min_minutes, calc_run_id)
                   VALUES ('player:2025:cup:M', 'player', 'Cup M', 2025, 'competition', 'league', 'M', 450, %s) RETURNING id""",
                (run_id,),
            ).fetchone()[0]

            # p601: Europe beats league regardless of higher league minutes/score
            # p602: Two Europe cohorts -> higher covered_minutes wins (c_eu_2)
            # p603: Two League cohorts -> higher covered_minutes wins (c_lg_2)
            # p604: Two League cohorts with NULL minutes -> smallest cohort_id wins (c_lg_1)
            # p605: Single League cohort with zero player_percentiles rows -> still selected
            # p606: Only competition cohort (ineligible) + stale row in agg.player_index -> deleted
            role_rows = [
                (601, 2025, c_eu_1, "creation", 88, 1, 10, True, run_id),
                (601, 2025, c_lg_1, "creation", 95, 1, 10, True, run_id),
                (602, 2025, c_eu_1, "creation", 81, 2, 10, True, run_id),
                (602, 2025, c_eu_2, "creation", 74, 3, 10, True, run_id),
                (603, 2025, c_lg_1, "creation", 62, 4, 10, True, run_id),
                (603, 2025, c_lg_2, "creation", 79, 2, 10, True, run_id),
                (604, 2025, c_lg_1, "creation", 55, 5, 10, True, run_id),
                (604, 2025, c_lg_2, "creation", 71, 3, 10, True, run_id),
                (605, 2025, c_lg_1, "creation", 67, 4, 10, True, run_id),
                (606, 2025, c_cup, "creation", 90, 1, 10, True, run_id),
            ]
            for row in role_rows:
                x(
                    """INSERT INTO agg.player_role_scores(player_id, season_id, cohort_id, role_code, score, rank, cohort_size, is_primary, calc_run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    row,
                )
            pct_rows = [
                (c_lg_1, 601, "xg", 2000),
                (c_eu_1, 601, "xg", 500),
                (c_eu_1, 602, "xg", 900),
                (c_eu_2, 602, "xg", 1400),
                (c_lg_1, 603, "xg", 600),
                (c_lg_2, 603, "xg", 1200),
            ]
            for cid, pid, mk, mins in pct_rows:
                x(
                    """INSERT INTO agg.player_percentiles(cohort_id, player_id, metric_key, value_p90, covered_minutes, percentile, rank)
                       VALUES (%s,%s,%s,0.5,%s,50,1)""",
                    (cid, pid, mk, mins),
                )
            # Pre-seed stale row for p606 and non-null potential for p605 to test stale delete + potential reset.
            x(
                "INSERT INTO agg.player_index(player_id, season_id, vega_index, potential, calc_run_id) VALUES (606, 2025, 50, NULL, %s), (605, 2025, 67, 80, %s)",
                (run_id, run_id),
            )

            models.refresh_player_index(self.db, 2025)

            legacy_sql = """
                WITH minutes AS (
                  SELECT p.cohort_id, p.player_id, max(p.covered_minutes) AS minutes
                  FROM agg.player_percentiles p
                  JOIN agg.cohorts c ON c.id = p.cohort_id
                  WHERE c.season_id = %(season)s
                  GROUP BY p.cohort_id, p.player_id
                )
                SELECT DISTINCT ON (r.player_id) r.player_id, r.season_id, r.score AS vega_index,
                  NULL::smallint AS potential, NULL::text AS career_stage
                FROM agg.player_role_scores r
                JOIN agg.cohorts c ON c.id = r.cohort_id
                LEFT JOIN minutes m ON m.cohort_id = r.cohort_id AND m.player_id = r.player_id
                WHERE r.season_id = %(season)s AND r.is_primary AND c.universe IN ('europe', 'league')
                ORDER BY r.player_id, (c.universe = 'europe') DESC, m.minutes DESC NULLS LAST, r.cohort_id
            """
            actual_sql = "SELECT player_id, season_id, vega_index, potential, career_stage FROM agg.player_index WHERE season_id = %(season)s"
            self.assertEqual(x(f"({actual_sql}) EXCEPT ALL ({legacy_sql})", {"season": 2025}).fetchall(), [])
            self.assertEqual(x(f"({legacy_sql}) EXCEPT ALL ({actual_sql})", {"season": 2025}).fetchall(), [])
            got = x("SELECT player_id, vega_index, potential FROM agg.player_index WHERE season_id=2025 ORDER BY player_id").fetchall()
            self.assertEqual(got, [(601, 88, None), (602, 74, None), (603, 79, None), (604, 55, None), (605, 67, None)])

            # No-op refresh must preserve xmin and calc_run_id on every unchanged row.
            before = x("SELECT player_id, xmin::text, calc_run_id FROM agg.player_index WHERE season_id=2025 ORDER BY player_id").fetchall()
            models.refresh_player_index(self.db, 2025)
            after = x("SELECT player_id, xmin::text, calc_run_id FROM agg.player_index WHERE season_id=2025 ORDER BY player_id").fetchall()
            self.assertEqual(before, after, "no-op refresh_player_index must not rewrite unchanged rows")

            # Mutating one player updates only that row.
            x("UPDATE agg.player_role_scores SET score=72 WHERE player_id=605 AND cohort_id=%s", (c_lg_1,))
            models.refresh_player_index(self.db, 2025)
            after_mut = x("SELECT player_id, vega_index, xmin::text FROM agg.player_index WHERE season_id=2025 ORDER BY player_id").fetchall()
            self.assertEqual([r[2] for r in after_mut[:4]], [r[1] for r in before[:4]])
            self.assertEqual(after_mut[4][1], 72)
            self.assertNotEqual(after_mut[4][2], before[4][1])

    def test_2_preview_insights_bidirectional_parity_noop_and_opta_gating(self):
        from vega import preview_insights

        x = self.db.execute
        with self.db.transaction(force_rollback=True):
            x("INSERT INTO core.competitions(id, name, kind, country_code) VALUES (20, 'PitchOnly', 'league', 'FRA')")
            x("INSERT INTO core.competition_seasons(id, competition_id, season_id, native_label) VALUES (20, 20, 2025, '2025/2026')")
            for tid in (701, 702, 703, 704, 710, 711):
                x("INSERT INTO core.teams(id, name) VALUES (%s, %s)", (tid, f"PI Team {tid}"))
            for pid in range(7001, 7012):
                x("INSERT INTO core.players(id, name) VALUES (%s, %s)", (pid, f"PI Player {pid}"))

            # cs=1 mixed edition:
            # 1001: Opta finished (701 vs 702) -> actions fallback + opta_lineup_details + missing lp player + xT
            # 1002: PitchAPI finished (701 vs 703) -> heatmap for 701 (makes 701 'mixed'), zero-final-third heatmap for 703
            #       PLUS actions for 703 (heatmap must suppress actions!), and BOTH lp.position_id=0 and lp.position_id IS NULL
            #       with identical (formation, top_pos, ps.position_id) to prove slot_map never duplicates!
            # 1003: Opta finished degenerate home=away (704 vs 704)
            # 1004: PitchAPI finished with NULL away_team_id (702 vs NULL)
            # 1005: PitchAPI finished scoreless 0-0 (702 vs 703)
            # cs=20 PitchAPI-only edition:
            # 1006: PitchAPI finished (710 vs 711) -> EXPLAIN must read 0 rows from core.opta_lineup_details
            x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date)
                 VALUES (1001, 1, 2025, 'opta', 'finished', 701, 702, 2, 1, '2025-11-01'),
                        (1002, 1, 2025, 'pitchapi', 'finished', 701, 703, 1, 1, '2025-11-08'),
                        (1003, 1, 2025, 'opta', 'finished', 704, 704, 1, 1, '2025-11-15'),
                        (1004, 1, 2025, 'pitchapi', 'finished', 702, NULL, 2, 0, '2025-11-22'),
                        (1005, 1, 2025, 'pitchapi', 'finished', 702, 703, 0, 0, '2025-11-29'),
                        (1006, 20, 2025, 'pitchapi', 'finished', 710, 711, 2, 0, '2025-11-10')""")

            # Heatmaps: 192 cells (12 rows x 16 cols). Row 0..3=right, 4..7=centre, 8..11=left; col 10 split 1/3, col>=11 full.
            cells_attack = [0] * 192
            cells_attack[9 * 16 + 12] = 6   # left full
            cells_attack[5 * 16 + 10] = 3   # centre split /3 -> 1.0
            cells_attack[1 * 16 + 14] = 4   # right full
            cells_own_half_only = [0] * 192
            cells_own_half_only[2 * 16 + 2] = 15  # actions > 0, zero final-third cells!
            x(
                "INSERT INTO core.team_heatmaps(season_id, match_id, team_id, actions, cells) VALUES (2025, 1002, 701, 13, %s), (2025, 1002, 703, 15, %s)",
                (cells_attack, cells_own_half_only),
            )

            # Match actions: m1001 (701 & 702, incl. type_code 17 & 43 excluded, NULL included, x<200/3 excluded),
            # m1002 (703 actions MUST be ignored because 703 has a heatmap row with actions>0!), m1003 (704 degenerate).
            x("""INSERT INTO core.match_actions(season_id, match_id, ordinal, team_id, type_code, x, y)
                 VALUES (2025, 1001, 1, 701, 1, 75.0, 80.0),
                        (2025, 1001, 2, 701, NULL, 80.0, 50.0),
                        (2025, 1001, 3, 701, 17, 85.0, 10.0),
                        (2025, 1001, 4, 701, 43, 85.0, 10.0),
                        (2025, 1001, 5, 701, 1, 50.0, 50.0),
                        (2025, 1001, 6, 702, 1, 70.0, 20.0),
                        (2025, 1002, 1, 703, 1, 80.0, 80.0),
                        (2025, 1003, 1, 704, 1, 75.0, 50.0)""")

            # Lineups + lineup_players + opta_lineup_details + player_match_stats + player_match_advanced
            x("""INSERT INTO core.lineups(season_id, match_id, team_id, side, formation, confirmed)
                 VALUES (2025, 1001, 701, 'home', '4-3-3', true),
                        (2025, 1001, 702, 'away', '4-2-3-1', true),
                        (2025, 1002, 701, 'home', '4-3-3', true),
                        (2025, 1002, 703, 'away', '4-4-2', true),
                        (2025, 1003, 704, 'home', '4-3-3', true),
                        (2025, 1006, 710, 'home', '4-3-3', true),
                        (2025, 1006, 711, 'away', '4-4-2', true)""")
            # m1001 away=702: p7001 has opta_lineup_details (Striker/Centre), p7002 has NO lineup_players row (sub) + ps.position_id=83,
            # p7003 has lp.position_id=105 (sets top_pos=105 for team 702!).
            # m1002 away=703: p7004 has lp.position_id=0 AND p7005 has lp.position_id IS NULL, BOTH with ps.position_id=35 (CB, slot_map dedup test!),
            # p7006 has lp.position_id=105 (sets top_pos=105 for team 703!).
            x("""INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter, position_id)
                 VALUES (2025, 1001, 701, 7007, true, 105),
                        (2025, 1001, 702, 7001, true, 105),
                        (2025, 1001, 702, 7003, true, 75),
                        (2025, 1002, 703, 7004, true, 0),
                        (2025, 1002, 703, 7006, true, 105),
                        (2025, 1003, 704, 7008, true, 105),
                        (2025, 1006, 711, 7009, true, 105),
                        (2025, 1006, 710, 7010, true, 105)""")
            # Seed opta_lineup_details on m1001 (opta) AND stray rows on m1006 (pitchapi) to verify Opta gating!
            x("""INSERT INTO core.opta_lineup_details(season_id, match_id, team_id, player_id, position, position_side, sub_position)
                 VALUES (2025, 1001, 702, 7001, 'Striker', 'Centre', NULL),
                        (2025, 1001, 702, 7003, 'Midfielder', 'Left', 'Attacking Midfielder'),
                        (2025, 1006, 711, 7009, 'Defender', 'Left', NULL)""")
            x("""INSERT INTO core.player_match_stats(season_id, match_id, team_id, player_id, position_id, minutes_played, goals, assists, xg, xa)
                 VALUES (2025, 1001, 701, 7007, 105, 90, 2, 0, 1.25, 0.10),
                        (2025, 1001, 702, 7001, 105, 90, 1, 0, 0.70, 0.05),
                        (2025, 1001, 702, 7002, 83, 30, 0, 1, 0.15, 0.35),
                        (2025, 1001, 702, 7003, 75, 90, 0, 0, 0.10, 0.20),
                        (2025, 1002, 703, 7004, 35, 90, 0, 0, 0.05, 0.02),
                        (2025, 1002, 703, 7005, 35, 45, 1, 0, 0.40, 0.08),
                        (2025, 1002, 703, 7006, 105, 90, 0, 1, 0.20, 0.25),
                        (2025, 1003, 704, 7008, 105, 90, 1, 0, 0.50, 0.00),
                        (2025, 1006, 711, 7009, 105, 90, 0, 0, 0.30, 0.10),
                        (2025, 1006, 710, 7010, 105, 90, 2, 0, 1.10, 0.20)""")
            x("""INSERT INTO core.player_match_advanced(season_id, match_id, team_id, player_id, xt_total)
                 VALUES (2025, 1001, 702, 7001, 0.42),
                        (2025, 1001, 702, 7002, 0.18),
                        (2025, 1002, 703, 7005, 0.25)""")
            x("ANALYZE core.matches, core.team_heatmaps, core.match_actions, core.lineups, core.lineup_players, core.opta_lineup_details, core.player_match_stats, core.player_match_advanced")

            legacy_az = """
                WITH scoped_teams AS MATERIALIZED (
                  SELECT DISTINCT team_id FROM (
                    SELECT m.home_team_id AS team_id FROM core.matches m
                    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.home_team_id IS NOT NULL
                    UNION
                    SELECT m.away_team_id AS team_id FROM core.matches m
                    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.away_team_id IS NOT NULL
                  ) t WHERE %(all)s OR t.team_id = ANY(%(teams)s)
                ),
                team_matches AS MATERIALIZED (
                  SELECT st.team_id, m.id AS match_id FROM scoped_teams st
                  JOIN core.matches m ON m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished'
                   AND (m.home_team_id = st.team_id OR m.away_team_id = st.team_id)
                ),
                hm AS MATERIALIZED (
                  SELECT tm.team_id, tm.match_id,
                    coalesce(sum(CASE WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) %% 16 >= 11 THEN u.v::double precision
                                      WHEN (u.i - 1) / 16 >= 8 AND (u.i - 1) %% 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS left_a,
                    coalesce(sum(CASE WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) %% 16 >= 11 THEN u.v::double precision
                                      WHEN (u.i - 1) / 16 BETWEEN 4 AND 7 AND (u.i - 1) %% 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS centre_a,
                    coalesce(sum(CASE WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) %% 16 >= 11 THEN u.v::double precision
                                      WHEN (u.i - 1) / 16 <= 3 AND (u.i - 1) %% 16 = 10 THEN u.v::double precision / 3.0 ELSE 0 END), 0) AS right_a,
                    'heatmaps'::text AS src
                  FROM team_matches tm
                  JOIN core.team_heatmaps h ON h.season_id = %(sid)s AND h.match_id = tm.match_id AND h.team_id = tm.team_id AND h.actions > 0 AND h.cells IS NOT NULL
                  CROSS JOIN LATERAL unnest(h.cells) WITH ORDINALITY u(v, i)
                  GROUP BY tm.team_id, tm.match_id
                ),
                act AS (
                  SELECT tm.team_id, tm.match_id,
                    count(*) FILTER (WHERE a.y >= 200.0 / 3.0)::double precision AS left_a,
                    count(*) FILTER (WHERE a.y >= 100.0 / 3.0 AND a.y < 200.0 / 3.0)::double precision AS centre_a,
                    count(*) FILTER (WHERE a.y < 100.0 / 3.0)::double precision AS right_a,
                    'actions'::text AS src
                  FROM team_matches tm
                  JOIN core.match_actions a ON a.season_id = %(sid)s AND a.match_id = tm.match_id AND a.team_id = tm.team_id
                   AND a.x >= 200.0 / 3.0 AND a.y IS NOT NULL AND (a.type_code IS NULL OR a.type_code NOT IN (17, 43))
                  WHERE NOT EXISTS (SELECT 1 FROM hm WHERE hm.match_id = tm.match_id AND hm.team_id = tm.team_id)
                  GROUP BY tm.team_id, tm.match_id
                ),
                combined AS (SELECT * FROM hm UNION ALL SELECT * FROM act)
                SELECT %(cs)s::integer AS competition_season_id, %(sid)s::smallint AS season_id, team_id,
                  count(DISTINCT match_id)::integer AS matches, sum(left_a) AS left_actions,
                  sum(centre_a) AS centre_actions, sum(right_a) AS right_actions,
                  sum(left_a + centre_a + right_a) AS total_actions,
                  CASE WHEN count(DISTINCT src) > 1 THEN 'mixed' ELSE min(src) END AS source
                FROM combined GROUP BY team_id HAVING sum(left_a + centre_a + right_a) > 0
            """
            legacy_cbp = """
                WITH scoped_teams AS MATERIALIZED (
                  SELECT DISTINCT team_id FROM (
                    SELECT m.home_team_id AS team_id FROM core.matches m
                    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.home_team_id IS NOT NULL
                    UNION
                    SELECT m.away_team_id AS team_id FROM core.matches m
                    WHERE m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished' AND m.away_team_id IS NOT NULL
                  ) t WHERE %(all)s OR t.team_id = ANY(%(teams)s)
                ),
                team_matches AS MATERIALIZED (
                  SELECT st.team_id, m.id AS match_id, m.source::text AS match_source,
                    CASE WHEN m.home_team_id = st.team_id THEN m.away_team_id ELSE m.home_team_id END AS opp_team_id
                  FROM scoped_teams st
                  JOIN core.matches m ON m.season_id = %(sid)s AND m.competition_season_id = %(cs)s AND m.status = 'finished'
                   AND (m.home_team_id = st.team_id OR m.away_team_id = st.team_id)
                ),
                opp_top AS MATERIALIZED (
                  SELECT lp.match_id, lp.team_id AS opp_team_id, max(lp.position_id)::smallint AS top_pos
                  FROM core.lineup_players lp
                  WHERE lp.season_id = %(sid)s AND lp.position_id > 11
                    AND EXISTS (SELECT 1 FROM team_matches tm WHERE tm.match_id = lp.match_id AND tm.opp_team_id = lp.team_id)
                  GROUP BY lp.match_id, lp.team_id
                ),
                opp_players AS MATERIALIZED (
                  SELECT tm.team_id, tm.match_id,
                    core.tactical_slot(
                      coalesce(
                        CASE WHEN tm.match_source = 'opta' THEN core.opta_position_id(od.position, od.position_side, od.sub_position, l.formation) END,
                        nullif(lp.position_id, 0::smallint),
                        nullif(ps.position_id, 0::smallint)
                      ),
                      l.formation, ot.top_pos
                    ) AS slot,
                    coalesce(ps.goals, 0)::integer AS goals,
                    coalesce(ps.assists, 0)::integer AS assists,
                    (ps.xg IS NOT NULL) AS has_xg,
                    coalesce(ps.xg, 0)::double precision AS xg,
                    coalesce(ps.xa, 0)::double precision AS xa,
                    (pa.xt_total IS NOT NULL) AS has_xt,
                    pa.xt_total::double precision AS xt_total
                  FROM team_matches tm
                  JOIN core.player_match_stats ps ON ps.season_id = %(sid)s AND ps.match_id = tm.match_id AND ps.team_id = tm.opp_team_id AND ps.minutes_played > 0
                  LEFT JOIN core.lineups l ON l.season_id = %(sid)s AND l.match_id = tm.match_id AND l.team_id = tm.opp_team_id
                  LEFT JOIN core.lineup_players lp ON lp.season_id = %(sid)s AND lp.match_id = tm.match_id AND lp.player_id = ps.player_id
                  LEFT JOIN core.opta_lineup_details od ON od.season_id = %(sid)s AND od.match_id = tm.match_id AND od.player_id = ps.player_id
                  LEFT JOIN opp_top ot ON ot.match_id = tm.match_id AND ot.opp_team_id = tm.opp_team_id
                  LEFT JOIN core.player_match_advanced pa ON pa.season_id = %(sid)s AND pa.match_id = tm.match_id AND pa.player_id = ps.player_id
                ),
                team_counts AS MATERIALIZED (
                  SELECT p.team_id, count(DISTINCT p.match_id)::integer AS matches,
                    count(DISTINCT p.match_id) FILTER (WHERE p.has_xg)::integer AS xg_matches,
                    count(DISTINCT p.match_id) FILTER (WHERE p.has_xt)::integer AS xt_matches
                  FROM opp_players p WHERE p.slot IS NOT NULL GROUP BY p.team_id
                )
                SELECT %(cs)s::integer AS competition_season_id, %(sid)s::smallint AS season_id, tc.team_id, s.slot,
                  tc.matches, coalesce(sum(p.goals), 0)::integer AS goals, coalesce(sum(p.assists), 0)::integer AS assists,
                  coalesce(sum(p.goals + p.assists), 0)::integer AS gi,
                  round(coalesce(sum(p.xg) FILTER (WHERE p.has_xg), 0)::numeric, 6) AS xg,
                  round(coalesce(sum(p.xa) FILTER (WHERE p.has_xg), 0)::numeric, 6) AS xa,
                  tc.xg_matches,
                  CASE WHEN tc.xt_matches > 0 THEN round(coalesce(sum(p.xt_total) FILTER (WHERE p.has_xt), 0)::numeric, 6) END AS xt,
                  tc.xt_matches
                FROM team_counts tc
                CROSS JOIN (VALUES ('LW'), ('CF'), ('RW'), ('CAM'), ('CDM'), ('CM'), ('LB'), ('CB'), ('RB')) AS s(slot)
                LEFT JOIN opp_players p ON p.team_id = tc.team_id AND p.slot = s.slot
                WHERE tc.matches > 0
                GROUP BY tc.team_id, s.slot, tc.matches, tc.xg_matches, tc.xt_matches
            """

            new_az_select = preview_insights.ATTACKING_ZONES_SQL.split(",\nupserted AS (")[0] + "\nSELECT * FROM agg_rows"
            new_cbp_select = (
                preview_insights.CONCEDED_BY_POSITION_SQL.split(",\nupserted AS (")[0]
                + """\nSELECT competition_season_id, season_id, team_id, slot, matches, goals, assists, gi,
                  round(xg::numeric, 6) AS xg, round(xa::numeric, 6) AS xa, xg_matches,
                  CASE WHEN xt IS NOT NULL THEN round(xt::numeric, 6) END AS xt, xt_matches
                FROM agg_rows"""
            )

            for label, args in (
                ("full_cs1", {"cs": 1, "sid": 2025, "all": True, "teams": []}),
                ("mixed_team_701", {"cs": 1, "sid": 2025, "all": False, "teams": [701]}),
                ("heatmap_suppresses_actions_703", {"cs": 1, "sid": 2025, "all": False, "teams": [703]}),
                ("degenerate_704", {"cs": 1, "sid": 2025, "all": False, "teams": [704]}),
                ("empty_scope", {"cs": 1, "sid": 2025, "all": False, "teams": [9999]}),
                ("pitchapi_only_cs20", {"cs": 20, "sid": 2025, "all": True, "teams": []}),
            ):
                with self.subTest(scope=label):
                    self.assertEqual(x(f"({new_az_select}) EXCEPT ALL ({legacy_az})", args).fetchall(), [])
                    self.assertEqual(x(f"({legacy_az}) EXCEPT ALL ({new_az_select})", args).fetchall(), [])
                    self.assertEqual(x(f"({new_cbp_select}) EXCEPT ALL ({legacy_cbp})", args).fetchall(), [])
                    self.assertEqual(x(f"({legacy_cbp}) EXCEPT ALL ({new_cbp_select})", args).fetchall(), [])

            # Verify team 701 is 'mixed', team 703 has NO row (zero-final-third heatmap suppressed actions!), and CB goals on 701 == 1 (no slot_map double-count!).
            preview_insights.refresh_competition_season(self.db, 1, 2025)
            az_rows = dict(x("SELECT team_id, source FROM agg.team_attacking_zones WHERE competition_season_id=1").fetchall())
            self.assertEqual(az_rows.get(701), "mixed")
            self.assertNotIn(703, az_rows)
            cb_701 = x("SELECT goals, matches FROM agg.team_conceded_by_position WHERE competition_season_id=1 AND team_id=701 AND slot='CB'").fetchone()
            self.assertEqual(cb_701, (1, 2))

            # No-op second refresh preserves xmin and updated_at on BOTH tables.
            az_before = x("SELECT team_id, xmin::text, updated_at FROM agg.team_attacking_zones WHERE competition_season_id=1 ORDER BY team_id").fetchall()
            cbp_before = x("SELECT team_id, slot, xmin::text, updated_at FROM agg.team_conceded_by_position WHERE competition_season_id=1 ORDER BY team_id, slot").fetchall()
            preview_insights.refresh_competition_season(self.db, 1, 2025)
            self.assertEqual(
                x("SELECT team_id, xmin::text, updated_at FROM agg.team_attacking_zones WHERE competition_season_id=1 ORDER BY team_id").fetchall(),
                az_before,
            )
            self.assertEqual(
                x("SELECT team_id, slot, xmin::text, updated_at FROM agg.team_conceded_by_position WHERE competition_season_id=1 ORDER BY team_id, slot").fetchall(),
                cbp_before,
            )

            # PitchAPI-only edition cs=20 must scan ZERO rows from core.opta_lineup_details.
            plan = x(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + new_cbp_select,
                {"cs": 20, "sid": 2025, "all": True, "teams": []},
            ).fetchone()[0][0]["Plan"]
            nodes = []
            _walk_plan(plan, nodes)
            opta_nodes = [n for n in nodes if "opta_lineup_details" in str(n.get("Relation Name") or n.get("Index Name") or "")]
            opta_rows = sum(n.get("Actual Rows", 0) * n.get("Actual Loops", 1) for n in opta_nodes)
            self.assertEqual(opta_rows, 0, f"PitchAPI-only CONCEDED_BY_POSITION_SQL read {opta_rows} opta_lineup_details rows")

            # Upstream negative assists/goals/xg/xa or heatmap cell must clamp per-row to >= 0 instead of
            # crashing with CheckViolation (23514) or subtracting from valid sibling players in the same slot.
            x("""UPDATE core.player_match_stats
                 SET assists = -1, goals = -1, xg = -0.25, xa = -0.10
                 WHERE season_id = 2025 AND match_id = 1002 AND player_id = 7004""")
            neg_cells = [0] * 192
            neg_cells[11 * 16 + 15] = 4
            neg_cells[0 * 16 + 15] = -5
            x("""UPDATE core.team_heatmaps
                 SET cells = %s
                 WHERE season_id = 2025 AND match_id = 1001 AND team_id = 701""", (neg_cells,))
            preview_insights.refresh_competition_season(self.db, 1, 2025)
            cb_701_clamped = x(
                """SELECT goals, assists, xg, xa
                   FROM agg.team_conceded_by_position
                   WHERE competition_season_id = 1 AND team_id = 701 AND slot = 'CB'"""
            ).fetchone()
            self.assertEqual(cb_701_clamped[0], 1, "negative sibling goals must not subtract from valid CB goal")
            self.assertEqual(cb_701_clamped[1], 0, "negative assists must clamp to 0 without CheckViolation")
            self.assertGreaterEqual(cb_701_clamped[2], 0.0)
            self.assertGreaterEqual(cb_701_clamped[3], 0.0)
            az_701_clamped = x(
                """SELECT left_actions, centre_actions, right_actions
                   FROM agg.team_attacking_zones
                   WHERE competition_season_id = 1 AND team_id = 701"""
            ).fetchone()
            self.assertIsNotNone(az_701_clamped)
            self.assertTrue(all(v >= 0 for v in az_701_clamped))

    def test_3_save_matches_gates_dirty_scopes_without_dropping_versions_or_dirty_editions(self):
        from datetime import datetime, timezone
        from vega.normalize import NormalizedFamily
        from vega.store import Store

        x = self.db.execute
        # Sync identity sequences past explicit seed IDs from _connect() before Store inserts.
        for tbl in ("core.competitions", "core.competition_seasons", "core.teams", "core.players", "core.matches"):
            x(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), GREATEST(coalesce((SELECT max(id) FROM {tbl}), 0) + 1, 100), false)")
        store = Store(self.db)
        with self.db.transaction():
            comp = store.entity("competition", "l_lot3_gate", {"name": "Lot3 Gate League", "country_code": "FRA"})
            cs, _ = store.edition(comp, "2025/2026")
            th = store.entity("team", "t_l3_home", {"name": "L3 Home"})
            ta = store.entity("team", "t_l3_away", {"name": "L3 Away"})
        x("DELETE FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,))
        x("DELETE FROM ops.dirty_editions WHERE competition_season_id=%s", (cs,))

        def versions(mid=None):
            rows = dict(
                x(
                    """SELECT resource_kind::text || ':' || resource_id::text, version
                       FROM ops.resource_versions
                       WHERE (resource_kind='home' AND resource_id=1)
                          OR (resource_kind='competition_season' AND resource_id=%s)
                          OR (resource_kind='team' AND resource_id=ANY(%s))
                          OR (%s::integer IS NOT NULL AND resource_kind='match' AND resource_id=%s::integer)""",
                    (cs, [th, ta], mid, mid),
                ).fetchall()
            )
            return rows

        def save(mid_key, **fields):
            row = {"id": mid_key, "home_team_id": "t_l3_home", "away_team_id": "t_l3_away", "match_date": date(2025, 12, 10), **fields}
            return store.save_matches(NormalizedFamily(rows={"core.matches": [row]}), cs, family="summary")[0]

        def dirty_kinds():
            return sorted(
                r[0] for r in x("SELECT scope_kind::text FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,)).fetchall()
            )

        k1 = datetime(2025, 12, 10, 18, 0, tzinfo=timezone.utc)
        k2 = datetime(2025, 12, 10, 20, 0, tzinfo=timezone.utc)
        k3 = datetime(2026, 4, 12, 18, 0, tzinfo=timezone.utc)

        # 1. Insert not_started match -> 0 dirty_scopes, versions bumped, dirty_editions populated
        v0 = versions()
        mid = save("m_l3_1", status="not_started", kickoff_at=k1)
        self.assertEqual(dirty_kinds(), [])
        v1 = versions(mid)
        self.assertGreater(v1[f"competition_season:{cs}"], v0.get(f"competition_season:{cs}", 0))
        self.assertGreater(v1["home:1"], v0.get("home:1", 0))
        self.assertIn(f"match:{mid}", v1)
        self.assertIsNotNone(x("SELECT 1 FROM ops.dirty_editions WHERE competition_season_id=%s", (cs,)).fetchone())

        # 2. Reschedule kickoff_at -> 0 dirty_scopes, versions bumped
        x("DELETE FROM ops.dirty_editions WHERE competition_season_id=%s", (cs,))
        save("m_l3_1", status="not_started", kickoff_at=k2)
        self.assertEqual(dirty_kinds(), [])
        v2 = versions(mid)
        self.assertGreater(v2[f"match:{mid}"], v1[f"match:{mid}"])
        self.assertIsNotNone(x("SELECT 1 FROM ops.dirty_editions WHERE competition_season_id=%s", (cs,)).fetchone())

        # 3. Postpone -> 0 dirty_scopes, versions bumped
        save("m_l3_1", status="postponed", kickoff_at=k2)
        self.assertEqual(dirty_kinds(), [])
        v3 = versions(mid)
        self.assertGreater(v3[f"match:{mid}"], v2[f"match:{mid}"])

        # 4. Live in_play transitions & live score tick -> 0 dirty_scopes, versions bumped + dirty_editions populated
        x("DELETE FROM ops.dirty_editions WHERE competition_season_id=%s", (cs,))
        save("m_l3_1", status="in_play", home_score=1, away_score=0, kickoff_at=k2)
        save("m_l3_1", status="in_play", home_score=2, away_score=0, kickoff_at=k2)
        self.assertEqual(dirty_kinds(), [])
        v4 = versions(mid)
        self.assertGreater(v4[f"match:{mid}"], v3[f"match:{mid}"])
        self.assertIsNotNone(x("SELECT 1 FROM ops.dirty_editions WHERE competition_season_id=%s", (cs,)).fetchone())

        # 5. Finish match -> MUST enqueue competition_season + both team_season dirty_scopes!
        save("m_l3_1", status="finished", home_score=2, away_score=1, kickoff_at=k2)
        self.assertEqual(dirty_kinds(), ["competition_season", "team_season", "team_season"])

        # 6. Post-match score correction on finished match -> MUST enqueue dirty_scopes!
        x("DELETE FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,))
        save("m_l3_1", status="finished", home_score=3, away_score=1, kickoff_at=k2)
        self.assertEqual(dirty_kinds(), ["competition_season", "team_season", "team_season"])

        # 7. Transition finished -> canceled -> MUST enqueue dirty_scopes (live_status was finished)!
        x("DELETE FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,))
        save("m_l3_1", status="canceled", home_score=None, away_score=None, kickoff_at=k2)
        self.assertEqual(dirty_kinds(), ["competition_season", "team_season", "team_season"])

        # 8. Direct not_started -> awarded on a distinct return fixture -> MUST enqueue dirty_scopes!
        x("DELETE FROM ops.dirty_scopes WHERE competition_season_id=%s", (cs,))
        mid2 = save("m_l3_2", home_team_id="t_l3_away", away_team_id="t_l3_home", status="not_started", match_date=date(2026, 4, 12), kickoff_at=k3)
        self.assertNotEqual(mid2, mid)
        self.assertEqual(dirty_kinds(), [])
        save("m_l3_2", home_team_id="t_l3_away", away_team_id="t_l3_home", status="awarded", home_score=3, away_score=0, match_date=date(2026, 4, 12), kickoff_at=k3)
        self.assertEqual(dirty_kinds(), ["competition_season", "team_season", "team_season"])

    def test_4_probable_watermarks_sensitivity_and_zero_spill(self):
        from vega import probable

        x = self.db.execute
        with self.db.transaction(force_rollback=True):
            for tid in (801, 802):
                x("INSERT INTO core.teams(id, name) VALUES (%s, %s)", (tid, f"Prob Team {tid}"))
            for pid in range(8001, 8014):
                x("INSERT INTO core.players(id, name) VALUES (%s, %s)", (pid, f"Prob Player {pid}"))
            x("""INSERT INTO core.matches(id, competition_season_id, season_id, source, status, home_team_id, away_team_id, home_score, away_score, match_date)
                 VALUES (2001, 1, 2025, 'pitchapi', 'finished', 801, 802, 1, 0, '2025-11-20')""")
            x("""INSERT INTO core.lineups(season_id, match_id, team_id, side, formation, confirmed)
                 VALUES (2025, 2001, 801, 'home', '4-3-3', true),
                        (2025, 2001, 802, 'away', '4-4-2', false)""")
            for i in range(10):
                x(
                    "INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, 2001, 801, %s, true)",
                    (8001 + i,),
                )
            x("INSERT INTO core.lineup_players(season_id, match_id, team_id, player_id, is_starter) VALUES (2025, 2001, 801, 8011, false), (2025, 2001, 801, 8012, false), (2025, 2001, 802, 8013, true)")

            wm0 = probable._refresh_watermarks(self.db, 2025)

            # 1. Starter toggle 10 -> 11 changes watermark[2]
            x("UPDATE core.lineup_players SET is_starter=true WHERE season_id=2025 AND match_id=2001 AND player_id=8011")
            wm1 = probable._refresh_watermarks(self.db, 2025)
            self.assertNotEqual(wm1[2], wm0[2], "is_starter 10->11 toggle must invalidate watermark")

            # 2. Player swap keeping exact same starter count (11) still changes watermark[2] via bit_xor
            x("UPDATE core.lineup_players SET is_starter=false WHERE season_id=2025 AND match_id=2001 AND player_id=8011")
            x("UPDATE core.lineup_players SET is_starter=true WHERE season_id=2025 AND match_id=2001 AND player_id=8012")
            wm2 = probable._refresh_watermarks(self.db, 2025)
            self.assertNotEqual(wm2[2], wm1[2], "starter swap at constant count must invalidate watermark")

            # 3. Lineup confirmed false -> true changes watermark[2]
            x("UPDATE core.lineups SET confirmed=true WHERE season_id=2025 AND match_id=2001 AND team_id=802")
            wm3 = probable._refresh_watermarks(self.db, 2025)
            self.assertNotEqual(wm3[2], wm2[2], "confirmed=true toggle must invalidate watermark")

            # 4. EXPLAIN of Subquery 3 must use streaming scalar Aggregate with zero HashAggregate and zero temp spill.
            plan = x(
                """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
                   SELECT json_build_array(
                     count(*),
                     count(*) FILTER (WHERE lp.is_starter),
                     coalesce(bit_xor(hashtext(lp.season_id::text || ':' || lp.match_id::text || ':'
                       || lp.team_id::text || ':' || lp.player_id::text || ':' || coalesce(lp.is_starter::text, ''))), 0))
                   FROM core.lineup_players lp
                   JOIN core.lineups l
                     ON l.season_id = lp.season_id AND l.match_id = lp.match_id AND l.team_id = lp.team_id
                   WHERE lp.season_id >= %(first)s AND l.season_id >= %(first)s AND l.confirmed IS TRUE""",
                {"first": 2025},
            ).fetchone()[0][0]["Plan"]
            nodes = []
            _walk_plan(plan, nodes)
            self.assertFalse(
                any(n.get("Strategy") == "Hashed" or n.get("Node Type") == "HashAggregate" for n in nodes),
                f"Subquery 3 must not use HashAggregate: {nodes}",
            )
            self.assertEqual(
                sum(n.get("Temp Written Blocks", 0) for n in nodes),
                0,
                "Subquery 3 must not spill temp blocks to disk",
            )
